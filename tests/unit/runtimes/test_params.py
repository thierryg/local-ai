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


# -- model configuration parameters (MoE offload, warmup, LoRA, generation config) ---------
def test_new_llamacpp_load_params_round_trip() -> None:
    values = rp.validate_params(
        "llama.cpp",
        {"n_cpu_moe": "10", "override_tensor": "ffn_up_exps=CPU,ffn_down_exps=CPU",
         "keep": "256", "warmup": "off", "cpu_moe": "true"},
    )  # fmt: skip
    compiled = rp.compile_params("llama.cpp", values)
    for flag in ("--n-cpu-moe", "--override-tensor", "--keep", "--no-warmup", "--cpu-moe"):
        assert flag in compiled.args, flag
    parsed, raw = rp.parse_args("llama.cpp", compiled.args)
    assert raw == []
    assert parsed["n_cpu_moe"] == values["n_cpu_moe"]
    assert parsed["override_tensor"] == "ffn_up_exps=CPU,ffn_down_exps=CPU"


@pytest.mark.parametrize(
    ("runtime", "values", "key"),
    [
        ("llama.cpp", {"override_tensor": "a=CPU;rm -rf"}, "override_tensor"),
        ("llama.cpp", {"n_cpu_moe": "-1"}, "n_cpu_moe"),
        ("vllm", {"max_lora_rank": "12"}, "max_lora_rank"),
        ("vllm", {"generation_config": "/etc/passwd"}, "generation_config"),
        ("vllm", {"max_loras": "4", "max_cpu_loras": "2"}, "max_cpu_loras"),
    ],
)
def test_new_params_rejected(runtime: str, values: dict[str, str], key: str) -> None:
    with pytest.raises(rp.ParamErrors) as info:
        rp.validate_params(runtime, values)
    assert key in info.value.errors


def test_new_vllm_params_and_verification_flags() -> None:
    values = rp.validate_params(
        "vllm", {"generation_config": "vllm", "max_loras": "2", "max_lora_rank": "64",
                 "max_cpu_loras": "4"},
    )  # fmt: skip
    args = rp.compile_params("vllm", values).args
    assert args[args.index("--max-lora-rank") + 1] == "64"
    assert args[args.index("--generation-config") + 1] == "vllm"
    specs = {s.key: s for s in rp.runtime_params("vllm").specs}
    assert specs["structured_outputs_backend"].verified is False  # dotted form: not in docs
    for key in ("generation_config", "max_loras", "max_lora_rank", "max_cpu_loras"):
        assert specs[key].verified, key
        assert specs[key].doc, key
    llama = {s.key: s for s in rp.runtime_params("llama.cpp").specs}
    for key in ("n_cpu_moe", "cpu_moe", "override_tensor", "keep", "warmup", "n_cpu_ffn"):
        assert llama[key].verified, key
        assert llama[key].doc, key
    # sampling defaults live in the presets only: no --temp/--top-k typed field
    flags = {s.flag for s in rp.runtime_params("llama.cpp").specs}
    assert not flags & {"--temp", "--top-k", "--top-p", "--min-p", "--repeat-penalty"}
