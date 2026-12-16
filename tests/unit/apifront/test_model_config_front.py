"""API front: extended generation fields reach the runtime unchanged (DRY, XTC, Mirostat,
logit_bias, structured output), preset ranges clamp (metric), client-only fields are
stripped, and LoRA adapter names route to their base model (llama.cpp ``lora`` field)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from local_ai_infra.apifront.ai_policy import AiPolicyFile, dump_policy
from local_ai_infra.models.adapters import AdapterRoute
from tests.unit.apifront.conftest import CLIENT_TOKEN, Harness, run

Factory = Callable[..., Harness]
BEARER = {"Authorization": f"Bearer {CLIENT_TOKEN}"}
CHAT = {"model": "qwen3-coder", "messages": [{"role": "user", "content": "hi"}]}


def _policy(h: Harness, data: dict[str, Any]) -> None:
    (h.ctx.paths.etc / "ai-policy.yaml").write_text(dump_policy(AiPolicyFile.model_validate(data)))


def _post(h: Harness, body: dict[str, Any], path: str = "/v1/chat/completions") -> Any:
    async def go() -> Any:
        async with h.client() as client:
            return await client.post(path, headers=BEARER, json=body)

    return run(go())


def _sent(h: Harness) -> dict[str, Any]:
    data = json.loads(h.runtimes.bodies[-1])
    assert isinstance(data, dict)
    return data


def test_client_extension_fields_are_forwarded(make_front: Factory) -> None:
    h = make_front()
    extras = {
        "dry_multiplier": 0.8, "dry_base": 1.75, "dry_allowed_length": 2,
        "xtc_probability": 0.5, "xtc_threshold": 0.1, "mirostat": 2, "mirostat_tau": 5.0,
        "logit_bias": {"15043": -100}, "response_format": {"type": "json_object"},
        "top_n_sigma": 1.0, "samplers": ["top_k", "temperature"],
    }  # fmt: skip
    resp = _post(h, {**CHAT, **extras})
    assert resp.status_code == 200, resp.text
    sent = _sent(h)
    for key, value in extras.items():
        assert sent[key] == value, key


def test_preset_extended_keys_ranges_and_metric(make_front: Factory) -> None:
    h = make_front()
    _policy(h, {"presets": {"qwen3-*": {
        "dry_multiplier": 0.8, "xtc_probability": 0.5, "xtc_threshold": 0.1,
        "response_format": "json_object", "logit_bias": {"42": -100},
        "ranges": {"temperature": {"min": 0.1, "max": 1.0}},
        "logprobs_allowed": False,
    }}})  # fmt: skip
    resp = _post(h, {**CHAT, "temperature": 1.9, "logprobs": True, "top_logprobs": 3,
                     "ignore_eos": True})  # fmt: skip
    assert resp.status_code == 200, resp.text
    sent = _sent(h)
    assert sent["temperature"] == 1.0
    assert sent["dry_multiplier"] == 0.8
    assert sent["response_format"] == {"type": "json_object"}
    assert sent["logit_bias"] == {"42": -100}
    assert "logprobs" not in sent
    assert "top_logprobs" not in sent
    assert "ignore_eos" not in sent  # administrator-only (presets)
    families = {f.name: f for f in h.state.metrics.registry.collect()}
    samples = families["local_ai_api_preset_clamps_total"].samples
    assert any(dict(labels).get("key") == "temperature" and v == 1 for _, labels, v in samples)


def test_adapter_alias_routes_to_base_with_lora(make_front: Factory) -> None:
    h = make_front()
    h.state.adapters = {
        "qwen3-coder+sql": AdapterRoute("qwen3-coder+sql", "qwen3-coder", "llama.cpp", ((0, 0.5),))
    }
    resp = _post(h, {**CHAT, "model": "qwen3-coder+sql", "lora": [{"id": 3, "scale": 9}]})
    assert resp.status_code == 200, resp.text
    sent = _sent(h)
    assert sent["model"] == "qwen3-coder"
    assert sent["lora"] == [{"id": 0, "scale": 0.5}]
    # a client cannot pick adapters on the base model itself
    _post(h, {**CHAT, "lora": [{"id": 0, "scale": 1}]})
    assert "lora" not in _sent(h)

    async def models() -> Any:
        async with h.client() as client:
            return await client.get("/v1/models", headers=BEARER)

    ids = [m["id"] for m in run(models()).json()["data"]]
    assert "qwen3-coder+sql" in ids


def test_adapter_allow_lists(make_front: Factory) -> None:
    h = make_front()
    h.state.adapters = {
        "qwen3-coder+hr": AdapterRoute(
            "qwen3-coder+hr", "qwen3-coder", "llama.cpp", ((0, 1.0),), allowed_groups=("hr",)
        )
    }
    resp = _post(h, {**CHAT, "model": "qwen3-coder+hr"})
    assert resp.status_code == 403
    assert "restricted" in resp.text
