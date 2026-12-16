"""Test doubles for client tests: constants and a fake inference backend.

The fake backend is an ``httpx.MockTransport`` handler implementing just enough of the
OpenAI Chat Completions, OpenAI Responses and Anthropic Messages APIs (streaming and tool
calls included) to exercise every probe check without network access.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

SECRET = "lai_THIS-IS-THE-SECRET-TOKEN-VALUE-0123456789"  # noqa: S105 - fake value
MODEL = "qwen3-coder"

#: Self-signed CA certificate (public part only, EC P-256, generated for the unit tests).
TEST_CA_PEM = b"""-----BEGIN CERTIFICATE-----
MIIBXjCCAQSgAwIBAgIBATAKBggqhkjOPQQDAjAtMSswKQYDVQQDDCJsb2NhbC1h
aSB0ZXN0IENBICh1bml0IHRlc3RzIG9ubHkpMCAXDTI2MDEwMTAwMDAwMFoYDzIw
NTUxMjI1MDAwMDAwWjAtMSswKQYDVQQDDCJsb2NhbC1haSB0ZXN0IENBICh1bml0
IHRlc3RzIG9ubHkpMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEn2Boo6xdTnxu
9blb9RC94VPIutbpRh8QgTtFRvndpBF59RU9bQgTPxxBIna3OBlDapKaOfRmThjx
h64ROXh+dqMTMBEwDwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQDAgNIADBFAiBK
7z247ZLhdVuD8vp1n0Kcwo+WRI8H/yM0BRzRigECugIhAP6syMtzY+K/A+ZYbw4y
B3RSN9T/Qe52sJzSZ3vsbhlt
-----END CERTIFICATE-----
"""


def _sse(events: list[tuple[str | None, Any]]) -> bytes:
    chunks = []
    for name, data in events:
        payload = data if isinstance(data, str) else json.dumps(data)
        prefix = f"event: {name}\n" if name else ""
        chunks.append(f"{prefix}data: {payload}\n\n")
    return "".join(chunks).encode()


@dataclass
class FakeBackend:
    """Configurable fake inference server."""

    serve_chat: bool = True
    serve_messages: bool = True
    serve_responses: bool = True
    serve_count_tokens: bool = True
    require_auth: bool = True
    tools: bool = True
    broken_anthropic_stream: bool = False
    answer: str = "LOCAL-AI-OK"
    requests: list[httpx.Request] = field(default_factory=list)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # -- dispatch ---------------------------------------------------------------------
    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        auth = request.headers.get("authorization") == f"Bearer {SECRET}" or (
            request.headers.get("x-api-key") == SECRET
        )
        if self.require_auth and not auth:
            return httpx.Response(401, json={"error": {"message": "unauthorized"}})
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": MODEL}]})
        if path == "/v1/chat/completions" and self.serve_chat:
            return self.chat(body)
        if path == "/v1/messages" and self.serve_messages:
            return self.messages(body)
        if path == "/v1/messages/count_tokens" and self.serve_messages and self.serve_count_tokens:
            return httpx.Response(200, json={"input_tokens": 12})
        if path == "/v1/responses" and self.serve_responses:
            return self.responses(body)
        return httpx.Response(404, json={"error": "not found"})

    # -- OpenAI chat ------------------------------------------------------------------
    def chat(self, body: dict[str, Any]) -> httpx.Response:
        last = body["messages"][-1]
        if body.get("stream"):
            events: list[tuple[str | None, Any]] = [
                (None, {"choices": [{"index": 0, "delta": {"content": part}}]})
                for part in ("LOCAL-", "AI-OK")
            ]
            events.append((None, "[DONE]"))
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=_sse(events)
            )
        if body.get("tools") and last["role"] == "user" and self.tools:
            message: dict[str, Any] = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'},
                    }
                ],
            }
        else:
            message = {"role": "assistant", "content": self.answer}
        return httpx.Response(
            200,
            json={
                "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            },
        )

    # -- Anthropic messages ---------------------------------------------------------------
    def messages(self, body: dict[str, Any]) -> httpx.Response:
        last = body["messages"][-1]
        if body.get("stream"):
            events: list[tuple[str | None, Any]] = [
                ("message_start", {"type": "message_start", "message": {"id": "m1"}}),
                ("ping", {"type": "ping"}),
                (
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    },
                ),
                (
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": self.answer},
                    },
                ),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
                ("message_stop", {"type": "message_stop"}),
            ]
            if self.broken_anthropic_stream:
                events = events[:-2]  # ends early: no message_delta / message_stop
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=_sse(events)
            )
        if body.get("tools") and isinstance(last["content"], str) and self.tools:
            content: list[dict[str, Any]] = [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "get_weather",
                    "input": {"city": "Paris"},
                }
            ]
        else:
            content = [{"type": "text", "text": self.answer}]
        return httpx.Response(
            200,
            json={
                "id": "m1",
                "type": "message",
                "role": "assistant",
                "content": content,
                "stop_reason": "end_turn",
            },
        )

    # -- OpenAI responses ---------------------------------------------------------------
    def responses(self, body: dict[str, Any]) -> httpx.Response:
        if body.get("stream"):
            events: list[tuple[str | None, Any]] = [
                ("response.created", {"type": "response.created"}),
                (
                    "response.output_text.delta",
                    {"type": "response.output_text.delta", "delta": self.answer},
                ),
                ("response.completed", {"type": "response.completed"}),
            ]
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=_sse(events)
            )
        return httpx.Response(
            200,
            json={
                "object": "response",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": self.answer}],
                    }
                ],
            },
        )
