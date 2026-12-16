"""Extended preset keys (apifront/presets.py), allowed ranges and use-case profiles
(apifront/profiles.py): validation, per-runtime/per-endpoint mapping, clamping."""

from __future__ import annotations

import pytest

from local_ai_infra.apifront import presets as ps
from local_ai_infra.apifront.presets import ModelPreset, apply_preset, clamp_ranges
from local_ai_infra.apifront.profiles import PROFILES, Profile, get_profile

CHAT = "/v1/chat/completions"


def test_validation_of_new_keys() -> None:
    with pytest.raises(ValueError, match="mirostat"):
        ModelPreset.model_validate({"mirostat": 3})
    with pytest.raises(ValueError, match="dry_base"):
        ModelPreset(dry_base=0.5)
    with pytest.raises(ValueError, match="sampler"):
        ModelPreset.model_validate({"samplers": ["top_k", "bogus"]})
    with pytest.raises(ValueError, match="logit_bias"):
        ModelPreset.model_validate({"logit_bias": {"abc": 1}})
    with pytest.raises(ValueError, match="logit_bias"):
        ModelPreset.model_validate({"logit_bias": {"1": 101}})
    with pytest.raises(ValueError, match="response_format"):
        ModelPreset.model_validate({"response_format": "json_schema"})
    with pytest.raises(ValueError, match="min"):
        ModelPreset.model_validate({"ranges": {"temperature": {"min": 1.0, "max": 0.5}}})
    with pytest.raises(ValueError, match="seed"):
        ModelPreset.model_validate({"ranges": {"seed": {"min": 0}}})
    with pytest.raises(ValueError, match="range"):
        ModelPreset.model_validate({"temperature": 1.5, "ranges": {"temperature": {"max": 1.0}}})


def test_every_field_is_a_preset_key_with_help() -> None:
    keys = {f.key for f in ps.FIELDS}
    assert keys <= set(ps.PRESET_KEYS) | {"logprobs_allowed"}
    for f in ps.FIELDS:
        assert f.help, f.key
        assert f.group in dict(ps.GROUPS), f.key
        assert set(f.fields) == set(ps.RUNTIMES), f.key


@pytest.mark.parametrize(
    ("key", "value", "runtime", "field"),
    [
        ("dry_multiplier", 0.8, "llama.cpp", "dry_multiplier"),
        ("xtc_probability", 0.5, "llama.cpp", "xtc_probability"),
        ("mirostat", 2, "llama.cpp", "mirostat"),
        ("top_n_sigma", 1.0, "llama.cpp", "top_n_sigma"),
        ("repeat_last_n", 128, "llama.cpp", "repeat_last_n"),
        ("cache_prompt", False, "llama.cpp", "cache_prompt"),
        ("repeat_penalty", 1.1, "vllm", "repetition_penalty"),
        ("min_tokens", 4, "vllm", "min_tokens"),
        ("truncate_prompt_tokens", 4096, "vllm", "truncate_prompt_tokens"),
        ("reasoning_budget", 512, "vllm", "thinking_token_budget"),
        ("reasoning_budget", 512, "llama.cpp", "reasoning_budget_tokens"),
        ("parallel_tool_calls", False, "vllm", "parallel_tool_calls"),
        ("seed", 7, "ollama", "seed"),
    ],
)
def test_runtime_mapping(key: str, value: object, runtime: str, field: str) -> None:
    preset = ModelPreset.model_validate({key: value})
    out, applied = apply_preset({"messages": []}, preset, endpoint=CHAT, runtime=runtime)
    assert out[field] == value
    assert key in applied


@pytest.mark.parametrize(
    ("key", "value", "runtime"),
    [
        ("dry_multiplier", 0.8, "vllm"),
        ("mirostat", 1, "ollama"),
        ("min_tokens", 4, "llama.cpp"),
        ("bad_words", ["x"], "llama.cpp"),
        ("top_k", 20, "ollama"),
        ("logit_bias", {"1": 1}, "ollama"),
    ],
)
def test_unsupported_keys_are_not_sent(key: str, value: object, runtime: str) -> None:
    preset = ModelPreset.model_validate({key: value})
    out, applied = apply_preset({"messages": []}, preset, endpoint=CHAT, runtime=runtime)
    assert applied == []
    assert key not in out
    assert key in ps.preview(preset, runtime=runtime)["unsupported"]


def test_extended_keys_only_on_chat_and_completions() -> None:
    preset = ModelPreset(dry_multiplier=0.8, temperature=0.5)
    out, _ = apply_preset({"input": "x"}, preset, endpoint="/v1/responses", runtime="llama.cpp")
    assert "dry_multiplier" not in out
    assert out["temperature"] == 0.5
    out, _ = apply_preset({"prompt": "x"}, preset, endpoint="/v1/completions", runtime="llama.cpp")
    assert out["dry_multiplier"] == 0.8


def test_special_keys() -> None:
    preset = ModelPreset.model_validate({
        "response_format": "json_object", "enable_thinking": False, "logprobs_allowed": False,
        "logit_bias": {"42": -100}, "ignore_eos": True,
    })  # fmt: skip
    body = {"messages": [], "chat_template_kwargs": {"x": 1}, "logprobs": True, "top_logprobs": 5}
    out, _ = apply_preset(body, preset, endpoint=CHAT, runtime="llama.cpp")
    assert out["response_format"] == {"type": "json_object"}
    assert out["chat_template_kwargs"] == {"x": 1, "enable_thinking": False}
    assert "logprobs" not in out
    assert "top_logprobs" not in out
    assert out["logit_bias"] == {"42": -100}
    assert out["ignore_eos"] is True  # set by the administrator
    client = {"messages": [], "ignore_eos": True}
    assert ps.strip_client_only(client) == ["ignore_eos"]
    assert "ignore_eos" not in client


def test_enforced_response_format_overrides_client() -> None:
    preset = ModelPreset.model_validate({"response_format": "json_object",
                                         "enforce": ["response_format"]})  # fmt: skip
    out, _ = apply_preset({"messages": [], "response_format": {"type": "text"}}, preset,
                          endpoint=CHAT, runtime="vllm")  # fmt: skip
    assert out["response_format"] == {"type": "json_object"}


def test_clamp_ranges() -> None:
    preset = ModelPreset.model_validate({"ranges": {
        "temperature": {"min": 0.1, "max": 1.0}, "max_tokens": {"max": 1024},
        "repeat_penalty": {"max": 1.2}, "top_k": {"min": 1},
    }})  # fmt: skip
    body = {"temperature": 1.9, "max_completion_tokens": 4096, "repetition_penalty": 2.0,
            "top_k": 0}  # fmt: skip
    clamped = clamp_ranges(body, preset, endpoint=CHAT, runtime="vllm")
    assert body == {"temperature": 1.0, "max_completion_tokens": 1024,
                    "repetition_penalty": 1.2, "top_k": 1}  # fmt: skip
    assert set(clamped) == {"temperature", "max_tokens", "repeat_penalty", "top_k"}
    body = {"temperature": 0.5, "top_k": True}
    assert clamp_ranges(body, preset, endpoint=CHAT, runtime="vllm") == []


@pytest.mark.parametrize("profile", PROFILES, ids=lambda p: p.id)
def test_profiles_are_valid_and_sourced(profile: object) -> None:
    assert isinstance(profile, Profile)
    preset = profile.apply(ModelPreset(system_prompt="Keep me.", enforce=("system_prompt",)))
    assert preset.profile == profile.id
    assert preset.system_prompt == "Keep me."
    for key, value in profile.values.items():
        assert getattr(preset, key) == value
    assert profile.sources
    assert all(s.startswith("https://") for s in profile.sources)


def test_profile_values() -> None:
    assert get_profile("extraction").values["response_format"] == "json_object"
    assert get_profile("code").values["temperature"] == 0.2
    assert get_profile("reasoning").values["temperature"] == 0.6
    with pytest.raises(Exception, match="profile"):
        get_profile("nope")
