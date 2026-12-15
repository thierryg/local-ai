"""Memory estimator: formulas checked against the worked examples of models.md §5."""

from __future__ import annotations

from typing import Any

import pytest

from local_ai_infra.models import estimate_memory
from local_ai_infra.models.estimator import (
    BITS_PER_WEIGHT,
    GIB,
    check_fit,
    human_bytes,
    kv_cache_bytes,
    kv_shape,
    quant_from_filename,
)
from local_ai_infra.models.schema import Architecture, CatalogEntry


def make_entry(**fields: Any) -> CatalogEntry:
    data: dict[str, Any] = {
        "id": "m",
        "name": "m",
        "organization": "o",
        "category": "llm",
        "source": {"hf_repo": "o/m"},
        "retrieved_at": "2026-12-15T00:00:00Z",
    }
    data.update(fields)
    data["provenance"] = {
        k: "official-api"
        for k in (
            "parameters",
            "context_length",
            "architecture",
            "files",
            "quantizations",
            "formats",
            "active_parameters",
            "modalities",
        )
        if k in fields
    }
    return CatalogEntry.model_validate(data)


LLAMA_31_8B = Architecture(
    num_hidden_layers=32,
    num_attention_heads=32,
    num_key_value_heads=8,
    head_dim=128,
    hidden_size=4096,
)


def test_llama31_8b_kv_matches_hf_blog() -> None:
    # models.md §5.3: 2 x 32 x 8 x 128 x 2 B = 128 KiB per token; 16 GiB at 128k.
    shape = kv_shape(LLAMA_31_8B)
    assert kv_cache_bytes(shape, 1) == 131_072
    assert kv_cache_bytes(shape, 1024) / GIB == pytest.approx(0.125)
    assert kv_cache_bytes(shape, 131_072) == 16 * GIB


def test_llama31_8b_weights_match_fp16_rule() -> None:
    # models.md §5.2: 8.03B x 2 bytes = 16.06 GB (measured safetensors total).
    entry = make_entry(parameters=8_030_000_000, architecture=LLAMA_31_8B, context_length=131_072)
    est = estimate_memory(entry, context=131_072)
    assert est.weights == (16_060_000_000, 16_060_000_000)
    assert est.kv_cache == 16 * GIB
    assert est.is_estimate
    assert est.to_json()["disclaimer"] == "estimate, not a guarantee"
    assert est.low < est.high
    assert est.low == est.weights[0] + est.kv_cache + est.overhead[0]


def test_head_dim_derived_from_hidden_size() -> None:
    arch = Architecture(
        num_hidden_layers=32, num_attention_heads=32, num_key_value_heads=8, hidden_size=4096
    )
    assert kv_cache_bytes(kv_shape(arch), 1) == 131_072


def test_hybrid_linear_attention_qwen35_9b() -> None:
    # models.md §5.5: 8 full-attention layers of 32, 4 KV heads, head_dim 256 -> 32 KiB/token.
    layer_types = (["linear_attention"] * 3 + ["full_attention"]) * 8
    arch = Architecture(
        num_hidden_layers=32,
        num_attention_heads=16,
        num_key_value_heads=4,
        head_dim=256,
        layer_types=layer_types,
    )
    shape = kv_shape(arch)
    assert kv_cache_bytes(shape, 1) == 32 * 1024
    assert kv_cache_bytes(shape, 262_144) == 8 * GIB
    assert any("linear" in n for n in shape.notes)


def test_mla_deepseek_v32() -> None:
    # models.md §5.4: 61 x (512 + 64) x 2 B = 70,272 B per token, about 11 GiB at 163,840.
    arch = Architecture(
        num_hidden_layers=61, num_attention_heads=128, kv_lora_rank=512, qk_rope_head_dim=64
    )
    shape = kv_shape(arch)
    assert kv_cache_bytes(shape, 1) == 70_272
    assert kv_cache_bytes(shape, 163_840) / GIB == pytest.approx(10.72, abs=0.01)


def test_sliding_window_gpt_oss_20b() -> None:
    # models.md §5.5: 12 full + 12 sliding (W=128), 8 KV heads, head_dim 64.
    arch = Architecture(
        num_hidden_layers=24,
        num_attention_heads=64,
        num_key_value_heads=8,
        head_dim=64,
        sliding_window=128,
        layer_types=["sliding_attention", "full_attention"] * 12,
    )
    shape = kv_shape(arch)
    full = 2 * 12 * 8 * 64 * 2 * 131_072
    sliding = 2 * 12 * 8 * 64 * 2 * 128
    assert kv_cache_bytes(shape, 131_072) == full + sliding
    assert full == 3 * GIB


def test_hybrid_pattern_nemotron_nano() -> None:
    # models.md §5.5: 6 attention layers, 2 KV heads, head_dim 128 -> 6 KiB per token.
    pattern = "M-M-M-*-" * 6
    arch = Architecture(
        num_hidden_layers=len(pattern),
        num_attention_heads=32,
        num_key_value_heads=2,
        head_dim=128,
        hybrid_override_pattern=pattern,
    )
    assert kv_cache_bytes(kv_shape(arch), 1) == 6 * 1024


def test_batch_and_kv_type_scale_linearly() -> None:
    shape = kv_shape(LLAMA_31_8B)
    assert kv_cache_bytes(shape, 1000, batch=4) == 4 * kv_cache_bytes(shape, 1000)
    assert kv_cache_bytes(shape, 1000, kv_bytes=1) * 2 == kv_cache_bytes(shape, 1000)


def test_unknown_architecture_is_reported() -> None:
    est = estimate_memory(make_entry(parameters=1_000_000_000))
    assert est.kv_cache == 0
    assert any("architecture unknown" in n for n in est.notes)
    assert any("context length unknown" in n for n in est.notes)


def test_bits_per_weight_table() -> None:
    assert BITS_PER_WEIGHT["Q8_0"] == (8.5, 8.5)
    assert BITS_PER_WEIGHT["Q4_K"] == (4.5, 4.5)
    assert BITS_PER_WEIGHT["MXFP4"] == (4.25, 4.25)
    est = estimate_memory(make_entry(parameters=8_000_000_000), quantization="q4_k_m")
    assert est.weights == (4_800_000_000, 5_000_000_000)


def test_file_sizes_win_over_parameter_counts() -> None:
    files = [
        {"path": "m-Q4_K_M.gguf", "size": 5_000, "sha256": "1" * 64},
        {"path": "m-Q8_0.gguf", "size": 9_000, "sha256": "2" * 64},
        {"path": "mmproj-F16.gguf", "size": 100, "sha256": "3" * 64},
    ]
    entry = make_entry(parameters=8_000_000_000, files=files)
    assert estimate_memory(entry).weights == (5_000, 5_000)  # Q4_K_M default
    assert estimate_memory(entry, quantization="Q8_0").weights_source == "files"
    tensors = [
        {"path": "model-00001-of-00002.safetensors", "size": 10, "sha256": "4" * 64},
        {"path": "model-00002-of-00002.safetensors", "size": 20, "sha256": "5" * 64},
        {"path": "consolidated.safetensors", "size": 30, "sha256": "6" * 64},
        {"path": "original/x.safetensors", "size": 99, "sha256": "7" * 64},
    ]
    assert estimate_memory(make_entry(files=tensors)).weights == (30, 30)  # no duplicates


@pytest.mark.parametrize(
    ("name", "quant"),
    [
        ("Qwen3-8B-Q4_K_M.gguf", "Q4_K_M"),
        ("dir/model.q8_0.gguf", "Q8_0"),
        ("gpt-oss-20b-MXFP4.gguf", "MXFP4"),
        ("model-BF16-00001-of-00002.gguf", "BF16"),
        ("model-IQ4_XS.gguf", "IQ4_XS"),
        ("model.gguf", None),
    ],
)
def test_quant_from_filename(name: str, quant: str | None) -> None:
    assert quant_from_filename(name) == quant


def test_fit_check_recommends_lower_quantization() -> None:
    files = [
        {"path": "m-Q8_0.gguf", "size": 9 * GIB, "sha256": "1" * 64},
        {"path": "m-Q4_K_M.gguf", "size": 5 * GIB, "sha256": "2" * 64},
    ]
    entry = make_entry(
        files=files,
        formats=["gguf"],
        context_length=8192,
        quantizations=["Q8_0", "Q4_K_M"],
        architecture=LLAMA_31_8B,
    )
    fit = check_fit(
        entry, vram_bytes=8 * GIB, ram_bytes=32 * GIB, safety_margin=0.10, quantization="Q8_0"
    )
    assert fit.verdict == "fits-vram+ram"
    assert fit.suggested_quantization == "Q4_K_M"
    assert fit.usable_vram == int(8 * GIB * 0.9)


def test_fit_check_offload_and_does_not_fit() -> None:
    entry = make_entry(parameters=70_000_000_000, architecture=LLAMA_31_8B, context_length=8192)
    offload = check_fit(entry, vram_bytes=24 * GIB, ram_bytes=256 * GIB, safety_margin=0.1)
    assert offload.verdict == "fits-vram+ram"
    assert offload.gpu_layers_fraction is not None
    assert 0 < offload.gpu_layers_fraction < 1
    nope = check_fit(entry, vram_bytes=0, ram_bytes=16 * GIB, safety_margin=0.1)
    assert nope.verdict == "does-not-fit"
    fits = check_fit(
        make_entry(parameters=1_000_000), vram_bytes=24 * GIB, ram_bytes=0, safety_margin=0.1
    )
    assert fits.verdict == "fits-vram"
    assert fits.recommendation is None


def test_fit_check_shorter_context() -> None:
    entry = make_entry(parameters=8_030_000_000, architecture=LLAMA_31_8B, context_length=131_072)
    fit = check_fit(entry, vram_bytes=24 * GIB, ram_bytes=64 * GIB, safety_margin=0.1)
    assert fit.verdict == "fits-vram+ram"
    assert fit.suggested_context is not None
    assert fit.suggested_context < 131_072


def test_human_bytes() -> None:
    assert human_bytes(512) == "512 B"
    assert human_bytes(GIB) == "1.0 GiB"
    assert human_bytes(None) == "-"
