"""Fixtures of the API front tests: fake runtimes on httpx.MockTransport, token store files.

Two upstreams are faked: ``llama`` (llama.cpp on 127.0.0.1:9931, needs its own key) serving
``qwen3-coder`` and ``embed-small``, and ``ollama`` (127.0.0.1:11434, no key) serving
``llama3:8b``. Every upstream request is recorded for header assertions.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest

pytest.importorskip("starlette")
pytest.importorskip("uvicorn")

from local_ai_infra.apifront.app import FrontState, create_app
from local_ai_infra.apifront.capabilities import capabilities_for
from local_ai_infra.apifront.config import ApiFrontSettings
from local_ai_infra.apifront.routing import Upstream
from local_ai_infra.apifront.server import build_state
from local_ai_infra.core.context import AppContext
from local_ai_infra.webadmin import security

T = TypeVar("T")

CLIENT_TOKEN = "lai_client-laptop-0123456789abcdefghijklmnop"  # noqa: S105 - test value
OTHER_TOKEN = "lai_client-ci-0123456789abcdefghijklmnopqrstu"  # noqa: S105 - test value
BOOTSTRAP_TOKEN = "lai_bootstrap-0123456789abcdefghijklmnopqrs"  # noqa: S105 - test value
RUNTIME_KEY = "lai_runtime-key-0123456789abcdefghijklmnop"
LLAMA = "http://127.0.0.1:9931"
OLLAMA = "http://127.0.0.1:11434"
FRONT = "http://127.0.0.1:8081"


def _chunk(delta: dict[str, str]) -> bytes:
    data = {"id": "c1", "object": "chat.completion.chunk", "choices": [{"delta": delta}]}
    return b"data: " + json.dumps(data).encode() + b"\n\n"


OPENAI_CHUNKS = [
    _chunk({"role": "assistant"}),
    _chunk({"content": "O"}),
    _chunk({"content": "K"}),
    b'data: {"id":"c1","choices":[],"usage":{"prompt_tokens":11,"completion_tokens":2}}\n\n',
    b"data: [DONE]\n\n",
]
ANTHROPIC_EVENTS = [
    ("message_start", {"type": "message_start", "message": {"id": "msg_1", "type": "message",
     "role": "assistant", "content": [], "model": "qwen3-coder",
     "usage": {"input_tokens": 21, "output_tokens": 1}}}),
    ("content_block_start", {"type": "content_block_start", "index": 0,
     "content_block": {"type": "text", "text": ""}}),
    ("ping", {"type": "ping"}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0,
     "delta": {"type": "text_delta", "text": "OK"}}),
    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
    ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
     "usage": {"output_tokens": 3}}),
    ("message_stop", {"type": "message_stop"}),
]  # fmt: skip
ANTHROPIC_CHUNKS = [
    f"event: {name}\ndata: {json.dumps(data)}\n\n".encode() for name, data in ANTHROPIC_EVENTS
]


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class ChunkStream(httpx.AsyncByteStream):
    """Upstream body yielded chunk by chunk; ``hold`` blocks after the chunks (generation
    still running) until closed."""

    def __init__(self, chunks: Iterable[bytes], *, hold: bool = False) -> None:
        self.chunks = list(chunks)
        self.hold = hold
        self.closed = False
        self.sent = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.sent += 1
            yield chunk
            await asyncio.sleep(0)
        if self.hold:
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class FakeRuntimes:
    requests: list[httpx.Request] = field(default_factory=list)
    bodies: list[bytes] = field(default_factory=list)
    streams: list[ChunkStream] = field(default_factory=list)
    hold_streams: bool = False
    down: set[str] = field(default_factory=set)

    def models(self, base: str) -> list[str]:
        return ["qwen3-coder", "embed-small"] if base == LLAMA else ["llama3:8b", "embed-small"]

    def _stream(self, chunks: list[bytes]) -> httpx.Response:
        stream = ChunkStream(chunks, hold=self.hold_streams)
        self.streams.append(stream)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

    async def handler(self, request: httpx.Request) -> httpx.Response:
        response = await self._handle(request)
        if response.headers.get("content-type") == "application/json":
            # Real transports stream bodies; a json= Response would be pre-read by httpx.
            content = response.content
            return httpx.Response(
                response.status_code, headers=response.headers, stream=ChunkStream([content])
            )
        return response

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        base = f"{request.url.scheme}://{request.url.host}:{request.url.port}"
        if base in self.down:
            raise httpx.ConnectError("connection refused", request=request)
        body = await request.aread()
        self.requests.append(request)
        self.bodies.append(body)
        if base == LLAMA and request.headers.get("authorization") != f"Bearer {RUNTIME_KEY}":
            return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})
        path = request.url.path
        payload: dict[str, Any] = json.loads(body) if body else {}
        if path == "/v1/models":
            data = [{"id": m, "object": "model", "created": 1765000000, "owned_by": "x"}
                    for m in self.models(base)]  # fmt: skip
            return httpx.Response(200, json={"object": "list", "data": data})
        if path == "/v1/chat/completions":
            if payload.get("stream"):
                return self._stream(OPENAI_CHUNKS)
            message = {"role": "assistant", "content": "OK"}
            return httpx.Response(200, json={
                "id": "c2", "object": "chat.completion", "model": payload["model"],
                "choices": [{"index": 0, "message": message}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1}})  # fmt: skip
        if path == "/v1/messages":
            return self._stream(ANTHROPIC_CHUNKS)
        if path == "/v1/messages/count_tokens":
            return httpx.Response(200, json={"input_tokens": 7})
        if path == "/v1/responses":
            return httpx.Response(200, json={
                "id": "resp_1", "object": "response", "status": "completed",
                "output": [], "usage": {"input_tokens": 4, "output_tokens": 6}})  # fmt: skip
        if path == "/v1/embeddings":
            item = {"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}
            return httpx.Response(200, json={
                "object": "list", "data": [item], "usage": {"prompt_tokens": 3}})  # fmt: skip
        return httpx.Response(404, json={"error": {"message": "not found"}})


def write_tokens(etc: Path, records: list[dict[str, Any]]) -> Path:
    path = etc / "tokens" / "api-tokens.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "tokens": records}), encoding="utf-8")
    return path


def token_record(token_id: str, client: str, secret: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": token_id, "client": client, "scope": extra.pop("scope", "inference"),
        "digest": security.token_digest(secret), "hint": secret[:8] + "...",
        "created": "2026-12-15T00:00:00Z", "created_by": "admin",
        "revoked": extra.pop("revoked", None), "extra": extra,
    }  # fmt: skip


@dataclass
class Harness:
    state: FrontState
    runtimes: FakeRuntimes
    ctx: AppContext

    @property
    def app(self) -> Any:
        return create_app(self.state, refresh=False)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=("127.0.0.1", 50000)),
            base_url=FRONT,
        )

    @property
    def access_log(self) -> Path:
        return self.ctx.paths.logs / "api-access.log"

    def access_entries(self) -> list[dict[str, Any]]:
        if not self.access_log.exists():
            return []
        return [json.loads(line) for line in self.access_log.read_text().splitlines()]


def upstreams() -> list[Upstream]:
    return [
        Upstream("llama.cpp", "llama.cpp", LLAMA, key_file=None,
                 capabilities=capabilities_for("llama.cpp")),
        Upstream("ollama", "ollama", OLLAMA, capabilities=capabilities_for("ollama")),
    ]  # fmt: skip


@pytest.fixture
def make_front(app_ctx: AppContext) -> Callable[..., Harness]:
    etc = app_ctx.paths.etc
    write_tokens(
        etc,
        [
            token_record("tok_laptop", "laptop", CLIENT_TOKEN),
            token_record("tok_ci", "ci", OTHER_TOKEN, models=["embed-*"]),
        ],
    )
    (etc / "tokens" / "api.token").write_text(BOOTSTRAP_TOKEN + "\n")
    key_file = etc / "tokens" / "runtime.key"
    key_file.write_text(RUNTIME_KEY + "\n")

    def factory(refresh: bool = True, **overrides: Any) -> Harness:
        runtimes = FakeRuntimes()
        cfg = ApiFrontSettings(**overrides)
        ups = upstreams()
        ups[0].key_file = key_file
        state = build_state(
            app_ctx, cfg, upstreams=ups, transport=httpx.MockTransport(runtimes.handler)
        )
        if refresh:
            run(state.routes.refresh(state.client))
        return Harness(state, runtimes, app_ctx)

    return factory
