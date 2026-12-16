"""Model presets, routing switches and limits of the API front (apifront/presets, limits,
ai_policy): unit behavior and end-to-end through the proxy against fake runtimes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from local_ai_infra.apifront.ai_policy import AiPolicy, AiPolicyFile, dump_policy, parse_policy
from local_ai_infra.apifront.limits import (
    LimitExceeded,
    LimitRule,
    LimitsEngine,
    LimitsSettings,
    ModelQueue,
    Subject,
    estimate_tokens,
)
from local_ai_infra.apifront.presets import ModelPreset, apply_preset, cap_output, find_preset
from local_ai_infra.core.errors import ConfigError
from tests.unit.apifront.conftest import CLIENT_TOKEN, Harness, run

Factory = Callable[..., Harness]
BEARER = {"Authorization": f"Bearer {CLIENT_TOKEN}"}
CHAT = {"model": "qwen3-coder", "messages": [{"role": "user", "content": "hi"}]}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# -- presets ----------------------------------------------------------------------------------
def test_preset_validation_ranges() -> None:
    with pytest.raises(ValueError, match="temperature"):
        ModelPreset(temperature=2.5)
    with pytest.raises(ValueError, match="enforce"):
        ModelPreset.model_validate({"enforce": ["bogus"]})
    with pytest.raises(ValueError, match="stop"):
        ModelPreset.model_validate({"stop": [str(i) for i in range(9)]})
    assert ModelPreset(top_k=40).top_k == 40


def test_client_values_win_unless_enforced() -> None:
    preset = ModelPreset(temperature=0.2, top_k=20, max_tokens=256, enforce=("top_k",))
    payload = {"model": "m", "temperature": 0.9, "top_k": 80, "messages": []}
    out, applied = apply_preset(
        payload, preset, endpoint="/v1/chat/completions", runtime="llama.cpp"
    )
    assert out["temperature"] == 0.9  # client wins
    assert out["top_k"] == 20  # enforced
    assert out["max_tokens"] == 256  # default filled in
    assert "temperature" not in applied
    assert "top_k" in applied
    assert payload["top_k"] == 80  # input not mutated


def test_runtime_specific_mapping_and_unsupported_keys() -> None:
    preset = ModelPreset(top_k=20, repeat_penalty=1.1, min_p=0.05)
    vllm, _ = apply_preset(
        {"messages": []}, preset, endpoint="/v1/chat/completions", runtime="vllm"
    )
    assert vllm["repetition_penalty"] == 1.1
    assert "repeat_penalty" not in vllm
    ollama, applied = apply_preset(
        {"messages": []}, preset, endpoint="/v1/chat/completions", runtime="ollama"
    )
    assert applied == []
    assert "top_k" not in ollama


def test_system_prompt_and_tools() -> None:
    preset = ModelPreset(system_prompt="Policy.", tools_enabled=False)
    payload = {"messages": [{"role": "system", "content": "Mine."}], "tools": [{}]}
    out, _ = apply_preset(payload, preset, endpoint="/v1/chat/completions", runtime="vllm")
    assert out["messages"][0]["content"] == "Mine."
    assert "tools" not in out
    enforced = ModelPreset(system_prompt="Policy.", enforce=("system_prompt",))
    out, _ = apply_preset(payload, enforced, endpoint="/v1/chat/completions", runtime="vllm")
    assert out["messages"][0]["content"] == "Policy."
    anth, _ = apply_preset({"messages": []}, enforced, endpoint="/v1/messages", runtime="llama.cpp")
    assert anth["system"] == "Policy."


def test_find_preset_exact_then_pattern() -> None:
    presets = {"qwen3-*": ModelPreset(temperature=0.5), "qwen3-coder": ModelPreset(top_p=0.8)}
    assert find_preset(presets, "qwen3-coder")[0] == "qwen3-coder"  # type: ignore[index]
    assert find_preset(presets, "qwen3-8b")[0] == "qwen3-*"  # type: ignore[index]
    assert find_preset(presets, None, "llama3") is None


def test_cap_output() -> None:
    payload: dict[str, Any] = {"max_tokens": 9000}
    assert cap_output(payload, 1024, endpoint="/v1/chat/completions")
    assert payload["max_tokens"] == 1024


# -- limits -----------------------------------------------------------------------------------
def test_request_rate_429_with_retry_after() -> None:
    clock = Clock()
    engine = LimitsEngine(clock)
    cfg = LimitsSettings(per_token=LimitRule(requests_per_minute=2))
    subject = Subject("tok")

    async def scenario() -> None:
        for _ in range(2):
            engine.finish(
                await engine.admit(cfg, subject, model="m", input_tokens=1, output_tokens=None),
                None,
            )
        with pytest.raises(LimitExceeded) as info:
            await engine.admit(cfg, subject, model="m", input_tokens=1, output_tokens=None)
        assert info.value.status == 429
        assert int(info.value.headers["Retry-After"]) == 30
        clock.now += 30
        await engine.admit(cfg, subject, model="m", input_tokens=1, output_tokens=None)

    asyncio.run(scenario())


def test_token_rate_and_actual_usage_correction() -> None:
    clock = Clock()
    engine = LimitsEngine(clock)
    cfg = LimitsSettings(per_token=LimitRule(tokens_per_minute=1000))
    subject = Subject("tok")

    async def scenario() -> None:
        ticket = await engine.admit(cfg, subject, model="m", input_tokens=100, output_tokens=None)
        engine.finish(ticket, 1200)  # real usage above the estimate: debt
        with pytest.raises(LimitExceeded, match="token rate"):
            await engine.admit(cfg, subject, model="m", input_tokens=10, output_tokens=None)

    asyncio.run(scenario())


def test_concurrency_group_rules_and_input_limit() -> None:
    engine = LimitsEngine(Clock())
    cfg = LimitsSettings(groups={"students": LimitRule(max_concurrent=1)}, max_input_tokens=50)
    subject = Subject("tok", user="alice", groups=("students",))

    async def scenario() -> None:
        ticket = await engine.admit(cfg, subject, model="m", input_tokens=1, output_tokens=None)
        with pytest.raises(LimitExceeded, match="concurrent"):
            await engine.admit(cfg, subject, model="m", input_tokens=1, output_tokens=None)
        engine.finish(ticket, None)
        await engine.admit(cfg, subject, model="m", input_tokens=1, output_tokens=None)
        with pytest.raises(LimitExceeded) as info:
            await engine.admit(cfg, subject, model="m", input_tokens=51, output_tokens=None)
        assert info.value.status == 400

    asyncio.run(scenario())


def test_model_queue_waits_then_rejects_when_full() -> None:
    engine = LimitsEngine(Clock())
    cfg = LimitsSettings(
        models={"m": ModelQueue(max_concurrent=1, queue_length=1, queue_timeout_seconds=5)}
    )

    async def scenario() -> None:
        first = await engine.admit(cfg, Subject("a"), model="m", input_tokens=1, output_tokens=None)
        waiter = asyncio.create_task(
            engine.admit(cfg, Subject("b"), model="m", input_tokens=1, output_tokens=None)
        )
        await asyncio.sleep(0.01)
        with pytest.raises(LimitExceeded, match="queue is full"):
            await engine.admit(cfg, Subject("c"), model="m", input_tokens=1, output_tokens=None)
        engine.finish(first, None)
        second = await asyncio.wait_for(waiter, 1)
        assert second.model_slot

    asyncio.run(scenario())


def test_estimate_tokens() -> None:
    assert estimate_tokens(b"x" * 40) == 10
    assert estimate_tokens(None) == 0


# -- policy file --------------------------------------------------------------------------------
def test_policy_round_trip_and_rejection() -> None:
    policy = AiPolicyFile.model_validate(
        {
            "presets": {"m": {"temperature": 0.1}},
            "routing": {"disabled_models": ["x"]},
            "limits": {"per_token": {"requests_per_minute": 5}},
        }
    )
    assert parse_policy(dump_policy(policy)) == policy
    with pytest.raises(ConfigError):
        parse_policy("presets: {m: {temperature: 7}}")
    with pytest.raises(ConfigError):
        parse_policy("unknown_section: 1")


def test_hot_reload_keeps_last_good(tmp_path: Path) -> None:
    clock = Clock()
    path = tmp_path / "ai-policy.yaml"
    policy = AiPolicy(path, clock=clock)
    assert policy.current().presets == {}
    path.write_text("presets:\n  m:\n    temperature: 0.3\n")
    clock.now += 5
    assert policy.current().presets["m"].temperature == 0.3
    path.write_text("presets:\n  m:\n    temperature: 9\n")  # invalid
    clock.now += 5
    assert policy.current().presets["m"].temperature == 0.3


# -- end to end through the API front -------------------------------------------------------
def _write_policy(h: Harness, data: dict[str, Any]) -> None:
    path = h.ctx.paths.etc / "ai-policy.yaml"
    path.write_text(dump_policy(AiPolicyFile.model_validate(data)))


async def _call(h: Harness, method: str, path: str, **kwargs: Any) -> Any:
    async with h.client() as client:
        return await client.request(method, path, **kwargs)


def test_front_applies_presets_and_disabled_models(make_front: Factory) -> None:
    h = make_front()
    _write_policy(
        h,
        {
            "presets": {"qwen3-*": {"temperature": 0.2, "top_k": 30, "enforce": ["top_k"]}},
            "routing": {"disabled_models": ["llama3:8b"]},
        },
    )
    body = {**CHAT, "temperature": 0.7, "top_k": 99}
    resp = run(_call(h, "POST", "/v1/chat/completions", headers=BEARER, json=body))
    assert resp.status_code == 200, resp.text
    sent = json.loads(h.runtimes.bodies[-1])
    assert sent["temperature"] == 0.7
    assert sent["top_k"] == 30
    ids = [m["id"] for m in run(_call(h, "GET", "/v1/models", headers=BEARER)).json()["data"]]
    assert "llama3:8b" not in ids
    blocked = run(
        _call(
            h, "POST", "/v1/chat/completions", headers=BEARER, json={**CHAT, "model": "llama3:8b"}
        )
    )
    assert blocked.status_code == 404


def test_front_rate_limit_returns_429_retry_after(make_front: Factory) -> None:
    h = make_front()
    _write_policy(h, {"limits": {"per_token": {"requests_per_minute": 1}}})
    first = run(_call(h, "POST", "/v1/chat/completions", headers=BEARER, json=CHAT))
    assert first.status_code == 200
    second = run(_call(h, "POST", "/v1/chat/completions", headers=BEARER, json=CHAT))
    assert second.status_code == 429
    assert int(second.headers["retry-after"]) >= 1
    assert second.json()["error"]


def test_front_output_cap_and_context_length(make_front: Factory) -> None:
    h = make_front()
    _write_policy(
        h,
        {"presets": {"qwen3-coder": {"context_length": 256}}, "limits": {"max_output_tokens": 64}},
    )
    ok = run(
        _call(h, "POST", "/v1/chat/completions", headers=BEARER, json={**CHAT, "max_tokens": 4096})
    )
    assert ok.status_code == 200
    assert json.loads(h.runtimes.bodies[-1])["max_tokens"] == 64
    long = {**CHAT, "messages": [{"role": "user", "content": "x" * 4000}]}
    too_long = run(_call(h, "POST", "/v1/chat/completions", headers=BEARER, json=long))
    assert too_long.status_code == 400
