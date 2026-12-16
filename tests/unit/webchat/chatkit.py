"""Helpers of the chat service tests: a wired app on a fake root and a fake API front.

Plain functions (not fixtures) so each test module states what it builds.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webadmin.security import LoginThrottle
from local_ai_infra.webadmin.stores import AuditLog
from local_ai_infra.webchat.app import ChatState, create_app
from local_ai_infra.webchat.auth import ChatSessionManager
from local_ai_infra.webchat.history import History, history_file
from local_ai_infra.webchat.upstream import ApiFrontClient
from local_ai_infra.webchat.users import ChatUser, ChatUserStore

PASSWORD = "correct horse battery staple"  # noqa: S105 - test fixture
NEW_PASSWORD = "another long passphrase 42"  # noqa: S105 - test fixture
GATEWAY = "lai_gateway-test-secret"
CSRF_RE = re.compile(r'name="csrf-token" content="([^"]+)"|name="csrf_token" value="([^"]+)"')


@dataclass
class FakeApiFront:
    """OpenAI-compatible fake of the API front (models + streamed chat completions)."""

    models: list[str] = field(default_factory=lambda: ["qwen3-coder", "llama-3.1-8b"])
    chunks: list[str] = field(default_factory=lambda: ["Hello", ", ", "world"])
    status: int = 200
    error_body: dict[str, Any] | None = None
    requests: list[httpx.Request] = field(default_factory=list)
    bodies: list[dict[str, Any]] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("authorization") != f"Bearer {GATEWAY}":
            return httpx.Response(401, json={"error": {"message": "invalid token"}})
        if self.status != 200:
            return httpx.Response(self.status, json=self.error_body or {"error": "boom"})
        if request.url.path == "/v1/models":
            return httpx.Response(
                200, json={"object": "list", "data": [{"id": m} for m in self.models]}
            )
        if request.url.path == "/v1/chat/completions":
            body = json.loads(request.content)
            self.bodies.append(body)
            events = [
                "data: "
                + json.dumps({"choices": [{"index": 0, "delta": {"content": chunk}}]})
                + "\n\n"
                for chunk in self.chunks
            ]
            events.append("data: [DONE]\n\n")
            return httpx.Response(
                200,
                content="".join(events).encode(),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(404, json={"error": "not found"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def write_gateway_token(ctx: AppContext) -> None:
    path = ctx.paths.etc / "tokens" / "chat-gateway.token"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(GATEWAY + "\n", encoding="utf-8")


def make_state(
    ctx: AppContext,
    *,
    chat: ChatSettings | None = None,
    api: FakeApiFront | None = None,
    web: WebSettings | None = None,
    clock: Callable[[], float] | None = None,
) -> ChatState:
    chat = chat or ChatSettings(enabled=True)
    write_gateway_token(ctx)
    client = None
    if chat.frontend == "builtin":
        client = ApiFrontClient.from_paths(
            ctx.paths, "http://127.0.0.1:8081", transport=(api or FakeApiFront()).transport()
        )
    sessions = (
        ChatSessionManager(b"s" * 32, clock=clock) if clock else ChatSessionManager(b"s" * 32)
    )
    return ChatState(
        ctx=ctx,
        chat=chat,
        web=web or WebSettings(domain="chat.example.org"),
        sessions=sessions,
        users=ChatUserStore(ctx.paths),
        history=History(history_file(ctx.paths), enabled=chat.history),
        audit=AuditLog(ctx.paths.logs / "chat-audit.log"),
        api=client,
        throttle=LoginThrottle(max_failures=3, base_seconds=30),
        allowed_hosts=("testserver", "chat.example.org"),
        api_base="https://chat.example.org:8443",
    )


def client_for(state: ChatState) -> TestClient:
    return TestClient(create_app(state), base_url="https://testserver", follow_redirects=False)


def add_user(
    ctx: AppContext,
    name: str = "alice",
    *,
    password: str | None = PASSWORD,
    must_change: bool = False,
    mfa_required: bool = False,
    first: str = "Alice",
    last: str = "Liddell",
) -> ChatUser:
    with ctx.transaction("test-chat-user") as tx:
        return ChatUserStore(ctx.paths).create(
            tx,
            name,
            password,
            email=f"{name}@example.org",
            first_name=first,
            last_name=last,
            actor="admin",
            must_change_password=must_change,
            mfa_required=mfa_required,
        )


def csrf_of(html: str) -> str:
    match = CSRF_RE.search(html)
    assert match, "no CSRF token in page"
    return match.group(1) or match.group(2)


def login(
    client: TestClient, login_name: str = "alice", password: str = PASSWORD, next_path: str = "/"
) -> httpx.Response:
    page = client.get("/_auth/login", params={"next": next_path})
    return client.post(
        "/_auth/login",
        data={
            "username": login_name,
            "password": password,
            "csrf_token": csrf_of(page.text),
            "next": next_path,
        },
    )


def page_csrf(client: TestClient, path: str = "/_auth/account") -> str:
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code)
    return csrf_of(response.text)


NAVIGATE = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}
