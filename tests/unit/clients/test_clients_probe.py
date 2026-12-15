"""Backend capability probe against an httpx.MockTransport fake server."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from clients_fakes import MODEL, SECRET

from local_ai_infra.clients.base import Api
from local_ai_infra.clients.probe import (
    BackendCapabilities,
    BackendProbe,
    CheckResult,
    Compatibility,
    Status,
    derive_compatibility,
    parse_sse,
)
from local_ai_infra.clients.registry import get_adapter

URL = "https://127.0.0.1:8443"


def probe(
    backend: Any, token: str | None = SECRET, model: str | None = None
) -> BackendCapabilities:
    with BackendProbe(URL, token, model=model, transport=backend.transport()) as p:
        return p.run()


def statuses(caps: BackendCapabilities) -> dict[str, Status]:
    return {c.name: c.status for c in caps.checks}


def test_full_backend_passes_every_check(backend: Any) -> None:
    caps = probe(backend)
    assert caps.model == MODEL  # discovered from /v1/models
    assert set(statuses(caps).values()) == {Status.PASS}, caps.checks
    assert all(caps.api_available(api) for api in Api)
    # token sent as Bearer on every authenticated request, never in the URL
    authed = [r for r in backend.requests if "authorization" in r.headers]
    assert authed
    assert all(SECRET not in str(r.url) for r in backend.requests)
    assert any(r.headers.get("anthropic-version") == "2023-06-01" for r in backend.requests)
    for name in ("claude-code", "codex", "opencode", "aider", "goose"):
        assert derive_compatibility(get_adapter(name), caps)[0] is Compatibility.COMPATIBLE


def test_backend_without_responses_api(backend: Any) -> None:
    backend.serve_responses = False
    caps = probe(backend)
    s = statuses(caps)
    assert s["responses"] is Status.FAIL
    assert s["responses_stream"] is Status.SKIP
    compat, reasons = derive_compatibility(get_adapter("codex"), caps)
    assert compat is Compatibility.NOT_COMPATIBLE
    assert "openai-responses" in reasons[0]
    assert derive_compatibility(get_adapter("aider"), caps)[0] is Compatibility.COMPATIBLE


def test_backend_without_messages_api(backend: Any) -> None:
    backend.serve_messages = False
    caps = probe(backend)
    assert statuses(caps)["count_tokens"] is Status.SKIP
    assert derive_compatibility(get_adapter("claude-code"), caps)[0] is (
        Compatibility.NOT_COMPATIBLE
    )


def test_chat_only_client_with_alternative_protocol_is_partial(backend: Any) -> None:
    backend.serve_chat = False
    compat, reasons = derive_compatibility(get_adapter("opencode"), probe(backend))
    assert compat is Compatibility.PARTIAL
    assert "manual configuration" in reasons[1]


def test_broken_anthropic_stream_makes_claude_code_partial(backend: Any) -> None:
    backend.broken_anthropic_stream = True
    caps = probe(backend)
    stream = next(c for c in caps.checks if c.name == "messages_stream")
    assert stream.status is Status.FAIL
    assert "message_stop" in stream.detail
    compat, reasons = derive_compatibility(get_adapter("claude-code"), caps)
    assert compat is Compatibility.PARTIAL
    assert any("messages_stream" in r for r in reasons)


def test_no_tool_calls_degrades_agents_not_aider(backend: Any) -> None:
    backend.tools = False
    caps = probe(backend)
    assert statuses(caps)["chat_tools"] is Status.FAIL
    assert derive_compatibility(get_adapter("goose"), caps)[0] is Compatibility.PARTIAL
    assert derive_compatibility(get_adapter("aider"), caps)[0] is Compatibility.COMPATIBLE


def test_count_tokens_is_optional(backend: Any) -> None:
    backend.serve_count_tokens = False
    caps = probe(backend)
    assert statuses(caps)["count_tokens"] is Status.WARN
    compat, reasons = derive_compatibility(get_adapter("claude-code"), caps)
    assert compat is Compatibility.COMPATIBLE
    assert any("count_tokens" in r for r in reasons)


def test_auth_not_enforced_is_reported(backend: Any) -> None:
    backend.require_auth = False
    assert statuses(probe(backend))["auth_required"] is Status.FAIL


def test_wrong_token_fails_with_401(backend: Any) -> None:
    caps = probe(backend, token="wrong")  # noqa: S106 - fake value
    models = next(c for c in caps.checks if c.name == "models")
    assert models.status is Status.FAIL
    assert "401" in models.detail
    assert statuses(caps)["chat"] is Status.SKIP or statuses(caps)["chat"] is Status.FAIL


def test_unknown_model_is_reported(backend: Any) -> None:
    caps = probe(backend, model="missing")
    assert "not listed" in next(c.detail for c in caps.checks if c.name == "models")


def test_html_error_page_is_detected() -> None:
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, headers={"content-type": "text/html"}, text="<html>")
    )
    with BackendProbe(URL, SECRET, model=MODEL, transport=transport) as p:
        result = p.run_check("models", None, p.check_models)
    assert result.status is Status.FAIL
    assert "non-JSON" in result.detail


def test_network_error_is_a_failure_not_a_crash() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with BackendProbe(URL, SECRET, transport=httpx.MockTransport(refuse)) as p:
        caps = p.run()
    assert statuses(caps)["models"] is Status.FAIL
    assert not any(caps.api_available(api) for api in Api)


def test_gemini_never_compatible_and_unknown_without_probe(backend: Any) -> None:
    assert derive_compatibility(get_adapter("gemini-cli"), probe(backend))[0] is (
        Compatibility.NOT_COMPATIBLE
    )
    assert derive_compatibility(get_adapter("codex"), None)[0] is Compatibility.UNKNOWN


def test_capabilities_roundtrip() -> None:
    caps = BackendCapabilities(URL, MODEL, [CheckResult("chat", Status.PASS, "ok", "openai-chat")])
    again = BackendCapabilities.from_json(caps.to_json())
    assert again.api_available(Api.OPENAI_CHAT)
    assert caps.to_json()["disclaimer"].startswith("API conformance only")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (["event: a", "data: 1", "", "data: 2", ""], [("a", "1"), (None, "2")]),
        ([": comment", "data: x", "data: y"], [(None, "x\ny")]),
    ],
)
def test_parse_sse(raw: list[str], expected: list[tuple[str | None, str]]) -> None:
    assert [(e.event, e.data) for e in parse_sse(raw)] == expected
