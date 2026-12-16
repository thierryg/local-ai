"""Typed runtime parameter catalog (runtimes/params.py): validation, round trip, allow-lists."""

from __future__ import annotations

import pytest

from local_ai_infra.runtimes import llamacpp, vllm
from local_ai_infra.runtimes import params as rp


@pytest.mark.parametrize("runtime", rp.RUNTIMES)
def test_catalog_is_consistent(runtime: str) -> None:
    catalog = rp.runtime_params(runtime)
    keys = [s.key for s in catalog.specs]
    assert len(keys) == len(set(keys))
    for spec in catalog.specs:
        assert spec.help
        assert spec.label
        if spec.kind == "choice":
            assert spec.choices
        if spec.ge is not None and spec.le is not None:
            assert spec.ge <= spec.le
    data = rp.to_json(runtime)
    assert sum(len(g["params"]) for g in data["groups"]) == len(keys)


def test_typed_flags_are_allow_listed() -> None:
    for runtime, allowed in (
        ("llama.cpp", llamacpp.ALLOWED_EXTRA_FLAGS),
        ("vllm", vllm.ALLOWED_EXTRA_FLAGS),
    ):
        for spec in rp.runtime_params(runtime).specs:
            if spec.store == "arg":
                assert spec.flag in allowed or spec.flag.startswith("--speculative-config."), (
                    runtime,
                    spec.flag,
                )


@pytest.mark.parametrize(
    ("runtime", "values", "key"),
    [
        ("llama.cpp", {"ctx_size": "-1"}, "ctx_size"),
        ("llama.cpp", {"batch_size": "256", "ubatch_size": "512"}, "ubatch_size"),
        ("llama.cpp", {"cache_type_v": "q8_0", "flash_attn": "off"}, "cache_type_v"),
        ("llama.cpp", {"cache_type_k": "q3_k"}, "cache_type_k"),
        ("vllm", {"gpu_memory_utilization": "1.5"}, "gpu_memory_utilization"),
        ("vllm", {"bogus": "1"}, "bogus"),
        ("ollama", {"num_parallel": "abc"}, "num_parallel"),
    ],
)
def test_validation_rejects(runtime: str, values: dict[str, str], key: str) -> None:
    with pytest.raises(rp.ParamErrors) as info:
        rp.validate_params(runtime, values)
    assert key in info.value.errors


def test_compile_and_parse_round_trip() -> None:
    values = rp.validate_params(
        "llama.cpp",
        {
            "ctx_size": "16384",
            "parallel": "4",
            "flash_attn": "on",
            "cache_type_k": "q8_0",
            "cache_type_v": "q8_0",
            "cont_batching": "on",
        },
    )
    compiled = rp.compile_params("llama.cpp", values)
    assert "--ctx-size" in compiled.args
    assert "16384" in compiled.args
    parsed, raw = rp.parse_args("llama.cpp", compiled.args)
    assert raw == []
    for key in ("ctx_size", "parallel", "cache_type_k"):
        assert parsed[key] == values[key]


def test_raw_args_refuse_unknown_and_owned_flags() -> None:
    with pytest.raises(rp.ParamErrors):
        rp.check_raw_args("llama.cpp", ["--not-a-flag"])
    with pytest.raises(rp.ParamErrors):
        rp.check_raw_args("llama.cpp", ["--ctx-size", "4096"])  # owned by a typed field
    with pytest.raises(rp.ParamErrors):
        rp.check_raw_args("ollama", ["--anything"])
    rp.check_raw_args("llama.cpp", ["--no-models-autoload"])


def test_build_section_keeps_unrelated_keys_and_defaults_minimal() -> None:
    current = {"enabled": True, "port": 8080, "extra_args": ["--ctx-size", "4096"]}
    values = rp.validate_params("llama.cpp", {"ctx_size": "8192"})
    section = rp.build_section("llama.cpp", values, [], current)
    assert section["enabled"] is True
    assert section["port"] == 8080
    assert section["extra_args"] == ["--ctx-size", "8192"]
    assert "models_max" not in section


def test_ollama_env_section() -> None:
    values = rp.validate_params("ollama", {"flash_attention": "1", "kv_cache_type": "q8_0"})
    section = rp.build_section("ollama", values, [], {})
    assert section["env"]["OLLAMA_FLASH_ATTENTION"] == "1"
    assert section["env"]["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
