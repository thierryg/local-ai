"""Runtime profile math on fixtures (expected values computed by hand, see comments)."""

from __future__ import annotations

import pytest

from local_ai_infra.runtimes.base import check_profile
from local_ai_infra.settings import Settings
from local_ai_infra.tuning import ModelSpec, recommend_runtime_profile
from local_ai_infra.tuning.facts import GIB
from local_ai_infra.tuning.profile import (
    compute_budget,
    tensor_parallel_size,
    vllm_quantization,
)
from tests.unit.tuning.fixtures import facts

# Llama 3.1 geometry (models.md §5.3: L=32, n_kv=8, d_head=128 -> 128 KiB/token at BF16).
LLAMA_8B = ModelSpec(
    id="llama-3.1-8b",
    parameters=8_030_000_000,
    layers=32,
    attention_heads=32,
    kv_heads=8,
    head_dim=128,
    full_layers=32,
    max_context=131072,
)
LLAMA_70B = ModelSpec(
    id="llama-3.1-70b",
    parameters=70_600_000_000,
    layers=80,
    attention_heads=64,
    kv_heads=8,
    head_dim=128,
    full_layers=80,
    max_context=131072,
)
QWEN_1_5B = ModelSpec(
    id="qwen2.5-1.5b",
    parameters=1_540_000_000,
    layers=28,
    attention_heads=12,
    kv_heads=2,
    head_dim=128,
    full_layers=28,
    max_context=32768,
)


def test_kv_formula_matches_models_md() -> None:
    assert LLAMA_8B.kv_bytes(1) == 131072  # 128 KiB per token
    assert LLAMA_8B.kv_bytes(131072) == 16 * GIB


def test_budget_rtx() -> None:
    budget = compute_budget(facts("rtx_24gb"), Settings())
    # 24 GiB x 0.9 - 1.5 GiB overhead
    assert budget.vram == 21_582_210_662
    assert budget.device == "gpu"


def test_llamacpp_rtx_8b_full_offload() -> None:
    profile = recommend_runtime_profile(facts("rtx_24gb"), Settings(), [LLAMA_8B])["llama.cpp"]
    # Q8_0 weights 8.53e9 + f16 KV 3 slots x 32768 tok x 128 KiB = 21.42e9 <= 21.58e9
    plan = profile.models[0]
    assert (plan.fit, plan.quantization, plan.kv_cache_type, plan.slots, plan.context_per_slot) == (
        "gpu",
        "Q8_0",
        "f16",
        3,
        32768,
    )
    assert profile.per_model["llama-3.1-8b"] == {
        "ctx-size": "98304",
        "parallel": "3",
        "n-gpu-layers": "all",
    }
    assert profile.args == [
        "--threads",
        "16",
        "--threads-batch",
        "16",
        "--models-memory-margin",
        "2457",
    ]
    assert profile.settings_overrides == {"runtimes.llama_cpp.models_max": 1}
    check_profile("llama.cpp", profile.args, profile.env)  # accepted by the runtimes module


def test_llamacpp_rtx_70b_partial_offload() -> None:
    plan = recommend_runtime_profile(facts("rtx_24gb"), Settings(), [LLAMA_70B])[
        "llama.cpp"
    ].models[0]
    # Q4_K_M 44.1e9 + q8_0 KV 5.7e9 > VRAM 21.6e9 but <= VRAM + RAM (57.6e9)
    assert plan.fit == "gpu+cpu"
    assert plan.quantization == "Q4_K_M"
    assert plan.gpu_layers == "28 (estimate; --fit adjusts)"
    assert plan.alternatives


def test_llamacpp_cpu_numa() -> None:
    host = facts("cpu_avx512_numa2")
    profile = recommend_runtime_profile(host, Settings(), [LLAMA_8B])["llama.cpp"]
    assert profile.args[:4] == ["--threads", "112", "--threads-batch", "112"]
    assert profile.args[4:6] == ["--numa", "distribute"]
    plan = profile.models[0]
    assert (plan.fit, plan.quantization, plan.slots) == ("cpu", "Q8_0", 1)
    assert "n-gpu-layers" not in profile.per_model["llama-3.1-8b"]
    pinned = facts("cpu_avx512_numa2", numa_pinned_node=0, memlock_unlimited=True)
    profile = recommend_runtime_profile(pinned, Settings(), [LLAMA_8B])["llama.cpp"]
    assert profile.args == [
        "--threads",
        "56",
        "--threads-batch",
        "56",
        "--numa",
        "numactl",
        "--load-mode",
        "mmap+mlock",
    ]


def test_low_ram_laptop_quant_and_kv() -> None:
    profiles = recommend_runtime_profile(facts("laptop_low_ram"), Settings(), [LLAMA_8B, QWEN_1_5B])
    assert "vllm" not in profiles
    big, small = profiles["llama.cpp"].models
    assert big.fit == "no-fit"
    assert any("won't fit" in w for w in big.warnings)
    assert big.alternatives
    # 1.5B: Q8_0 (1.64e9) + f16 KV (0.94e9) > 2.36e9 budget; q8_0 KV (0.50e9) fits
    assert (small.fit, small.quantization, small.kv_cache_type) == ("cpu", "Q8_0", "q8_0")
    assert profiles["llama.cpp"].per_model["qwen2.5-1.5b"]["flash-attn"] == "on"
    ollama = profiles["ollama"].env
    assert ollama["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
    assert ollama["OLLAMA_FLASH_ATTENTION"] == "1"
    assert ollama["OLLAMA_NUM_PARALLEL"] == "1"
    assert ollama["OLLAMA_CONTEXT_LENGTH"] == "32768"
    assert ollama["OLLAMA_KEEP_ALIVE"] == "5m"


def test_vllm_4x_h100_tensor_parallel() -> None:
    profile = recommend_runtime_profile(facts("dc_4x_h100"), Settings(), [LLAMA_70B])["vllm"]
    # pool = 4 x (80 GiB x 0.9 - 1.5 GiB); BF16 141.2e9; KV 320 KiB/token -> 493149 tokens
    assert profile.args == [
        "--gpu-memory-utilization",
        "0.90",
        "--tensor-parallel-size",
        "4",
        "--enable-prefix-caching",
        "--max-model-len",
        "32768",
        "--max-num-seqs",
        "60",
    ]
    assert profile.env == {"CUDA_DEVICE_ORDER": "PCI_BUS_ID"}
    assert profile.per_model["llama-3.1-70b"]["--tensor-parallel-size"] == "4"
    check_profile("vllm", profile.args, profile.env)


def test_vllm_rtx() -> None:
    profiles = recommend_runtime_profile(facts("rtx_24gb"), Settings(), [LLAMA_8B, LLAMA_70B])
    small, big = profiles["vllm"].models
    assert (small.fit, small.context_per_slot, small.quantization) == ("gpu", 32768, "bf16")
    assert big.fit == "no-fit"
    assert big.quantization == "fp8"  # Ada (8.9): FP8 W8A8 per vLLM hardware table


def test_vllm_amd_and_none_for_intel() -> None:
    amd = recommend_runtime_profile(facts("amd_radeon"), Settings(), [])
    assert "CUDA_DEVICE_ORDER" not in amd["vllm"].env
    assert "vllm" not in recommend_runtime_profile(facts("intel_arc_npu"), Settings(), [])


@pytest.mark.parametrize(
    ("gpus", "heads", "expected"),
    [(4, 64, 4), (4, 40, 4), (8, 12, 4), (3, None, 2), (1, 32, 1), (2, 7, 1)],
)
def test_tensor_parallel_size(gpus: int, heads: int | None, expected: int) -> None:
    assert tensor_parallel_size(gpus, heads) == expected


@pytest.mark.parametrize(
    ("cc", "vendor", "expected"),
    [
        ((9, 0), "nvidia", "fp8"),
        ((8, 9), "nvidia", "fp8"),
        ((8, 6), "nvidia", "awq"),
        ((7, 5), "nvidia", "awq"),
        ((7, 0), "nvidia", "gptq"),
        ((6, 1), "nvidia", None),
        (None, "amd", "fp8"),
    ],
)
def test_vllm_quantization_by_generation(
    cc: tuple[int, int] | None, vendor: str, expected: str | None
) -> None:
    assert vllm_quantization(cc, vendor) == expected


def test_unknown_model_is_reported_not_guessed() -> None:
    profile = recommend_runtime_profile(facts("rtx_24gb"), Settings(), ["org/unknown-model"])[
        "llama.cpp"
    ]
    assert profile.models[0].fit == "unknown"
    assert profile.per_model == {}
    assert all(m.is_estimate for m in profile.models)


def test_model_spec_from_catalog_like_mapping() -> None:
    spec = ModelSpec.from_any(
        {
            "id": "org/model-gguf",
            "parameters": 8_000_000_000,
            "context_length": 32768,
            "architecture": {
                "num_hidden_layers": 32,
                "num_attention_heads": 32,
                "num_key_value_heads": 8,
                "hidden_size": 4096,
                "max_position_embeddings": 131072,
                "layer_types": ["full_attention"] * 16 + ["sliding_attention"] * 16,
                "sliding_window": 4096,
            },
            "files": [
                {"path": "model-Q4_K_M-00001-of-00002.gguf", "size": 3_000_000_000},
                {"path": "model-Q4_K_M-00002-of-00002.gguf", "size": 2_000_000_000},
                {"path": "mmproj-F16.gguf", "size": 600_000_000},
            ],
        }
    )
    assert spec.head_dim == 128
    assert (spec.full_layers, spec.sliding_layers, spec.sliding_window) == (16, 16, 4096)
    assert spec.max_context == 32768
    assert spec.quant_sizes == {"Q4_K_M": 5_000_000_000}
    assert spec.available_quants() == ("Q4_K_M",)
    # 16 full layers x 8192 + 16 sliding x min(8192, 4096) cells
    assert spec.kv_bytes(8192) == 2 * 8 * 128 * 2 * (16 * 8192 + 16 * 4096)
