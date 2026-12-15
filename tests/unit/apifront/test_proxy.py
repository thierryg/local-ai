"""End-to-end behavior of the API front against fake runtimes (no network, no root)."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, MutableMapping
from typing import Any

import httpx

from local_ai_infra.apifront.app import create_app
from local_ai_infra.apifront.audit import AccessRecord
from tests.unit.apifront.conftest import (
    ANTHROPIC_CHUNKS,
    BOOTSTRAP_TOKEN,
    CLIENT_TOKEN,
    LLAMA,
    OLLAMA,
    OPENAI_CHUNKS,
    OTHER_TOKEN,
    RUNTIME_KEY,
    Harness,
    run,
    token_record,
    write_tokens,
)

Factory = Callable[..., Harness]
BEARER = {"Authorization": f"Bearer {CLIENT_TOKEN}"}
ANTHROPIC = {"x-api-key": CLIENT_TOKEN, "anthropic-version": "2023-06-01"}
CHAT = {"model": "qwen3-coder", "messages": [{"role": "user", "content": "hi"}]}


async def call(h: Harness, method: str, path: str, **kwargs: Any) -> httpx.Response:
    async with h.client() as client:
        return await client.request(method, path, **kwargs)


# -- authentication ---------------------------------------------------------------------------
def test_bearer_and_x_api_key_and_bootstrap_are_accepted(make_front: Factory) -> None:
    h = make_front()
    assert run(call(h, "GET", "/v1/models", headers=BEARER)).status_code == 200
    assert run(call(h, "GET", "/v1/models", headers={"x-api-key": CLIENT_TOKEN})).status_code == 200
    boot = {"Authorization": f"Bearer {BOOTSTRAP_TOKEN}"}
    assert run(call(h, "GET", "/v1/models", headers=boot)).status_code == 200


def test_unknown_missing_and_admin_tokens_are_rejected(make_front: Factory) -> None:
    h = make_front()
    bad = run(call(h, "GET", "/v1/models", headers={"Authorization": "Bearer lai_nope"}))
    assert bad.status_code == 401
    assert bad.json()["error"]["type"] == "authentication_error"
    assert run(call(h, "POST", "/v1/chat/completions", json=CHAT)).status_code == 401
    admin = "lai_admin-token-0123456789abcdefghijklmnopq"
    write_tokens(h.ctx.paths.etc, [token_record("tok_adm", "ops", admin, scope="admin")])
    resp = run(call(h, "GET", "/v1/models", headers={"Authorization": f"Bearer {admin}"}))
    assert resp.status_code == 401


def test_revoked_and_expired_tokens_and_store_reload(make_front: Factory) -> None:
    h = make_front()
    assert run(call(h, "GET", "/v1/models", headers=BEARER)).status_code == 200
    path = write_tokens(
        h.ctx.paths.etc,
        [token_record("tok_laptop", "laptop", CLIENT_TOKEN, revoked="2026-12-15T10:00:00Z")],
    )
    os.utime(path, ns=(1, 2_000_000_000_000_000_000))
    assert run(call(h, "GET", "/v1/models", headers=BEARER)).status_code == 401
    write_tokens(
        h.ctx.paths.etc,
        [token_record("tok_laptop", "laptop", CLIENT_TOKEN, expires="2020-01-01T00:00:00Z")],
    )
    assert run(call(h, "GET", "/v1/models", headers=BEARER)).status_code == 401
    write_tokens(
        h.ctx.paths.etc,
        [token_record("tok_new", "new", CLIENT_TOKEN, expires="2099-01-01T00:00:00Z")],
    )
    ok = run(call(h, "GET", "/v1/models", headers=BEARER))
    assert ok.status_code == 200
    assert h.access_entries()[-1]["client"] == "new"


def test_errors_use_the_client_dialect(make_front: Factory) -> None:
    h = make_front()
    anthropic = run(call(h, "POST", "/v1/messages", json=CHAT, headers={"x-api-key": "wrong"}))
    assert anthropic.status_code == 401
    body = anthropic.json()
    assert body["type"] == "error"
    assert body["error"]["type"] == "authentication_error"
    openai = run(call(h, "POST", "/v1/chat/completions", json=CHAT))
    assert set(openai.json()) == {"error"}
    assert openai.json()["error"]["message"] == "missing API token"
    unknown = run(call(h, "POST", "/v1/messages", headers=ANTHROPIC, json={**CHAT, "model": "x"}))
    assert unknown.status_code == 404
    assert unknown.json()["error"]["type"] == "not_found_error"
    unknown_oa = run(
        call(h, "POST", "/v1/chat/completions", headers=BEARER, json={**CHAT, "model": "x"})
    )
    assert unknown_oa.status_code == 404
    assert unknown_oa.json()["error"]["type"] == "not_found_error"


# -- routing ------------------------------------------------------------------------------------
def test_models_are_aggregated_deduplicated_and_filtered(make_front: Factory) -> None:
    h = make_front(model_map={"claude-sonnet-4-5": "qwen3-coder", "claude-*": "qwen3-coder"})
    data = run(call(h, "GET", "/v1/models", headers=BEARER)).json()["data"]
    owners = {m["id"]: m["owned_by"] for m in data}
    assert owners == {
        "qwen3-coder": "llama.cpp",
        "embed-small": "llama.cpp",  # served by both: the first upstream wins
        "llama3:8b": "ollama",
        "claude-sonnet-4-5": "llama.cpp",
    }
    alias = next(m for m in data if m["id"] == "claude-sonnet-4-5")
    assert alias["alias_of"] == "qwen3-coder"
    shadow = {r["model"]: r["shadowed"] for r in h.state.routes.snapshot()["routes"]}
    assert shadow["embed-small"] == ["ollama"]
    anthropic = run(call(h, "GET", "/v1/models", headers=ANTHROPIC)).json()
    assert anthropic["has_more"] is False
    assert anthropic["data"][0]["type"] == "model"
    restricted = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    ids = [m["id"] for m in run(call(h, "GET", "/v1/models", headers=restricted)).json()["data"]]
    assert ids == ["embed-small"]
    one = run(call(h, "GET", "/v1/models/llama3:8b", headers=BEARER))
    assert one.json()["owned_by"] == "ollama"
    assert run(call(h, "GET", "/v1/models/missing", headers=BEARER)).status_code == 404


def test_explicit_model_map_rewrites_the_upstream_model(make_front: Factory) -> None:
    h = make_front(model_map={"claude-*": "qwen3-coder"})
    resp = run(call(h, "POST", "/v1/chat/completions", headers=BEARER,
                    json={**CHAT, "model": "claude-opus-4-1"}))  # fmt: skip
    assert resp.status_code == 200
    assert json.loads(h.runtimes.bodies[-1])["model"] == "qwen3-coder"
    assert str(h.runtimes.requests[-1].url).startswith(LLAMA)
    plain = make_front()  # no map: no silent mapping
    resp = run(call(plain, "POST", "/v1/chat/completions", headers=BEARER,
                    json={**CHAT, "model": "claude-opus-4-1"}))  # fmt: skip
    assert resp.status_code == 404


def test_per_token_model_allowlist(make_front: Factory) -> None:
    h = make_front()
    restricted = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    denied = run(call(h, "POST", "/v1/chat/completions", headers=restricted, json=CHAT))
    assert denied.status_code == 403
    allowed = run(call(h, "POST", "/v1/embeddings", headers=restricted,
                       json={"model": "embed-small", "input": "x"}))  # fmt: skip
    assert allowed.status_code == 200


def test_count_tokens_unsupported_by_ollama_is_501(make_front: Factory) -> None:
    h = make_front()
    body = {"model": "llama3:8b", "messages": [{"role": "user", "content": "hi"}]}
    resp = run(call(h, "POST", "/v1/messages/count_tokens", headers=ANTHROPIC, json=body))
    assert resp.status_code == 501
    assert resp.json()["type"] == "error"
    assert "ollama" in resp.json()["error"]["message"]
    assert not h.runtimes.requests[2:]  # only the two /v1/models refreshes reached upstreams
    ok = run(call(h, "POST", "/v1/messages/count_tokens", headers=ANTHROPIC,
                  json={**body, "model": "qwen3-coder"}))  # fmt: skip
    assert ok.json() == {"input_tokens": 7}


def test_responses_retrieve_has_no_capable_runtime(make_front: Factory) -> None:
    h = make_front()
    resp = run(call(h, "GET", "/v1/responses/resp_123", headers=BEARER))
    assert resp.status_code == 501
    assert run(call(h, "PUT", "/v1/chat/completions", headers=BEARER)).status_code == 405
    assert run(call(h, "POST", "/v1/unknown", headers=BEARER, json={})).status_code == 404


# -- proxying ---------------------------------------------------------------------------------
def test_upstream_key_injected_and_client_token_never_forwarded(make_front: Factory) -> None:
    h = make_front()
    headers = {**ANTHROPIC, "Authorization": f"Bearer {CLIENT_TOKEN}",
               "anthropic-beta": "interleaved-thinking-2025-05-14", "Cookie": "a=b"}  # fmt: skip
    resp = run(call(h, "POST", "/v1/messages?beta=true", headers=headers,
                    json={**CHAT, "stream": True, "max_tokens": 8}))  # fmt: skip
    assert resp.status_code == 200
    upstream = h.runtimes.requests[-1]
    assert upstream.url.query == b"beta=true"
    assert upstream.headers["authorization"] == f"Bearer {RUNTIME_KEY}"
    assert upstream.headers["anthropic-beta"] == "interleaved-thinking-2025-05-14"
    assert upstream.headers["anthropic-version"] == "2023-06-01"
    assert "x-api-key" not in upstream.headers
    assert "cookie" not in upstream.headers
    assert all(CLIENT_TOKEN not in v for v in upstream.headers.values())
    ollama = run(call(h, "POST", "/v1/chat/completions", headers=BEARER,
                      json={**CHAT, "model": "llama3:8b"}))  # fmt: skip
    assert ollama.status_code == 200
    assert "authorization" not in h.runtimes.requests[-1].headers  # Ollama: no key


def test_openai_stream_passes_through_in_order(make_front: Factory) -> None:
    h = make_front()
    resp = run(call(h, "POST", "/v1/chat/completions", headers=BEARER,
                    json={**CHAT, "stream": True}))  # fmt: skip
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.content == b"".join(OPENAI_CHUNKS)
    entry = h.access_entries()[-1]
    assert (entry["prompt_tokens"], entry["completion_tokens"]) == (11, 2)
    assert entry["stream"] is True
    assert entry["ttft_s"] is not None


def test_anthropic_full_event_sequence_and_usage(make_front: Factory) -> None:
    h = make_front()
    resp = run(call(h, "POST", "/v1/messages?beta=true", headers=ANTHROPIC,
                    json={**CHAT, "stream": True, "max_tokens": 8}))  # fmt: skip
    assert resp.content == b"".join(ANTHROPIC_CHUNKS)
    events = [line[7:] for line in resp.text.splitlines() if line.startswith("event: ")]
    assert events[0] == "message_start"
    assert events[-2:] == ["message_delta", "message_stop"]
    entry = h.access_entries()[-1]
    assert (entry["prompt_tokens"], entry["completion_tokens"]) == (21, 3)


def test_non_stream_chat_responses_and_embeddings(make_front: Factory) -> None:
    h = make_front()
    chat = run(call(h, "POST", "/v1/chat/completions", headers=BEARER, json=CHAT))
    assert chat.json()["choices"][0]["message"]["content"] == "OK"
    responses = run(call(h, "POST", "/v1/responses", headers=BEARER,
                         json={"model": "qwen3-coder", "input": "hi"}))  # fmt: skip
    assert responses.json()["id"] == "resp_1"
    emb = run(call(h, "POST", "/v1/embeddings", headers=BEARER,
                   json={"model": "embed-small", "input": "x"}))  # fmt: skip
    assert emb.json()["data"][0]["embedding"] == [0.1, 0.2]
    tokens = [(e["endpoint"], e["prompt_tokens"], e["completion_tokens"])
              for e in h.access_entries()]  # fmt: skip
    assert tokens == [("/v1/chat/completions", 9, 1), ("/v1/responses", 4, 6),
                      ("/v1/embeddings", 3, None)]  # fmt: skip


def test_streaming_is_chunked_and_client_disconnect_cancels_upstream(make_front: Factory) -> None:
    """Drive the ASGI app directly: one body message per upstream chunk, then a disconnect
    while the upstream is still generating must close the upstream stream."""
    h = make_front(max_concurrent_streams=1)
    h.runtimes.hold_streams = True
    app = create_app(h.state, refresh=False)
    sent: list[MutableMapping[str, Any]] = []
    body = json.dumps({**CHAT, "stream": True}).encode()
    got_chunks: asyncio.Event | None = None  # created inside the event loop below

    async def scenario() -> None:
        nonlocal got_chunks
        got_chunks = asyncio.Event()
        messages = [{"type": "http.request", "body": body, "more_body": False}]

        async def receive() -> dict[str, Any]:
            if messages:
                return messages.pop(0)
            assert got_chunks is not None
            await got_chunks.wait()
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            sent.append(message)
            chunks = [m for m in sent if m["type"] == "http.response.body" and m.get("body")]
            if len(chunks) == len(OPENAI_CHUNKS):
                assert got_chunks is not None
                got_chunks.set()

        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
            "query_string": b"", "root_path": "", "client": ("127.0.0.1", 5000),
            "server": ("127.0.0.1", 8081),
            "headers": [(b"host", b"127.0.0.1:8081"), (b"content-type", b"application/json"),
                        (b"authorization", f"Bearer {CLIENT_TOKEN}".encode())],
        }  # fmt: skip
        await asyncio.wait_for(app(scope, receive, send), timeout=5)

    run(scenario())
    bodies = [m["body"] for m in sent if m["type"] == "http.response.body" and m.get("body")]
    assert bodies == OPENAI_CHUNKS  # one ASGI message per upstream chunk: no buffering
    assert h.runtimes.streams[-1].closed  # upstream connection closed -> generation aborted
    entry = h.access_entries()[-1]
    assert entry["outcome"] == "client_closed"
    assert h.state.streams is not None
    assert h.state.streams.active("tok_laptop") == 0


def test_upstream_down_gives_502_in_dialect(make_front: Factory) -> None:
    h = make_front()
    h.runtimes.down.add(LLAMA)
    resp = run(call(h, "POST", "/v1/messages", headers=ANTHROPIC, json=CHAT))
    assert resp.status_code == 502
    assert resp.json()["error"]["type"] == "api_error"
    run(h.state.routes.refresh(h.state.client))
    assert h.state.routes.resolve("qwen3-coder") is not None  # last known models kept
    assert not h.state.routes.upstreams[0].up


# -- request hygiene and policy -----------------------------------------------------------------
def test_host_body_size_and_content_type_checks(make_front: Factory) -> None:
    h = make_front(max_body_bytes=65536)
    evil = run(call(h, "GET", "/v1/models", headers={**BEARER, "Host": "evil.example"}))
    assert evil.status_code == 400
    big = {**CHAT, "messages": [{"role": "user", "content": "x" * 70000}]}
    assert run(call(h, "POST", "/v1/chat/completions", headers=BEARER, json=big)).status_code == 413
    form = run(call(h, "POST", "/v1/chat/completions", headers=BEARER, data={"model": "x"}))
    assert form.status_code == 415
    broken = run(call(h, "POST", "/v1/chat/completions", content=b"{",
                      headers={**BEARER, "Content-Type": "application/json"}))  # fmt: skip
    assert broken.status_code == 400
    nomodel = run(call(h, "POST", "/v1/chat/completions", headers=BEARER, json={"messages": []}))
    assert nomodel.status_code == 400


def test_no_cors_headers(make_front: Factory) -> None:
    h = make_front()
    resp = run(call(h, "GET", "/v1/models", headers={**BEARER, "Origin": "https://evil.example"}))
    assert "access-control-allow-origin" not in resp.headers
    pre = run(call(h, "OPTIONS", "/v1/chat/completions", headers={"Origin": "https://x"}))
    assert pre.status_code == 401
    assert "access-control-allow-origin" not in pre.headers


def test_rate_limit_and_stream_cap(make_front: Factory) -> None:
    h = make_front(rate_per_minute=60, rate_burst=2)
    codes = [run(call(h, "POST", "/v1/chat/completions", headers=BEARER, json=CHAT)).status_code
             for _ in range(3)]  # fmt: skip
    assert codes == [200, 200, 429]
    limited = run(call(h, "POST", "/v1/messages", headers=ANTHROPIC, json=CHAT))
    assert limited.json()["error"]["type"] == "rate_limit_error"
    assert int(limited.headers["retry-after"]) >= 1
    other = {"Authorization": f"Bearer {BOOTSTRAP_TOKEN}"}  # separate bucket per token
    assert run(call(h, "POST", "/v1/chat/completions", headers=other, json=CHAT)).status_code == 200

    capped = make_front(max_concurrent_streams=1)
    assert capped.state.streams is not None
    assert capped.state.streams.try_acquire("tok_laptop")
    resp = run(call(capped, "POST", "/v1/chat/completions", headers=BEARER,
                    json={**CHAT, "stream": True}))  # fmt: skip
    assert resp.status_code == 429
    assert capped.state.streams.active("tok_laptop") == 1  # the refused one released nothing


def test_access_log_has_no_secrets_or_prompts(make_front: Factory) -> None:
    h = make_front()
    secret_prompt = "MY-PRIVATE-PROMPT-CONTENT"  # noqa: S105 - test value
    body = {**CHAT, "messages": [{"role": "user", "content": secret_prompt}], "stream": True}
    run(call(h, "POST", "/v1/chat/completions", headers=BEARER, json=body))
    run(call(h, "POST", "/v1/messages", headers={"x-api-key": "lai_wrong-but-secret-value-xyz"},
             json=body))  # fmt: skip
    text = h.access_log.read_text()
    for forbidden in (secret_prompt, CLIENT_TOKEN, RUNTIME_KEY, "lai_wrong-but-secret-value-xyz",
                      "OK", "assistant"):  # fmt: skip
        assert forbidden not in text
    entries = h.access_entries()
    assert entries[0]["client"] == "laptop"
    assert entries[0]["model"] == "qwen3-coder"
    assert entries[1]["status"] == 401
    assert entries[1]["client"] == "anonymous"
    assert set(entries[0]) == {"time", *AccessRecord.__dataclass_fields__}


# -- metrics and health -----------------------------------------------------------------------
def test_metrics_exposition_and_internal_only(make_front: Factory) -> None:
    h = make_front()
    run(call(h, "POST", "/v1/chat/completions", headers=BEARER, json={**CHAT, "stream": True}))
    run(call(h, "GET", "/v1/models"))
    text = run(call(h, "GET", "/metrics")).text
    assert ('local_ai_api_requests_total{client="laptop",model="qwen3-coder",'
            'endpoint="/v1/chat/completions",status="200"} 1') in text  # fmt: skip
    assert 'local_ai_api_requests_total{client="anonymous",model="unknown"' in text
    assert 'local_ai_api_tokens_total{client="laptop",model="qwen3-coder",type="prompt"} 11' in text
    assert "local_ai_api_ttft_seconds_bucket" in text
    assert "local_ai_api_request_duration_seconds_count" in text
    assert 'local_ai_api_in_flight_requests{endpoint="/v1/chat/completions"} 0' in text
    assert 'local_ai_api_upstream_up{upstream="ollama",runtime="ollama"} 1' in text
    forwarded = run(call(h, "GET", "/metrics", headers={"X-Forwarded-For": "203.0.113.9"}))
    assert forwarded.status_code == 404
    routes = run(call(h, "GET", "/internal/routes")).json()
    assert routes["ready"] is True
    assert RUNTIME_KEY not in json.dumps(routes)


def test_health_and_readiness(make_front: Factory) -> None:
    h = make_front(refresh=False)
    assert run(call(h, "GET", "/healthz")).json()["status"] == "ok"
    assert run(call(h, "GET", "/readyz")).status_code == 503
    run(h.state.routes.refresh(h.state.client))
    assert run(call(h, "GET", "/readyz")).status_code == 200
    h.runtimes.down.update({LLAMA, OLLAMA})
    run(h.state.routes.refresh(h.state.client))
    assert run(call(h, "GET", "/readyz")).status_code == 503
