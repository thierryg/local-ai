"""Live test of ``local-ai-chat`` (integration): real sockets, real uvicorn, real Caddy.

* A fake OpenAI-compatible API front (uvicorn) answers ``/v1/models`` and streams
  ``/v1/chat/completions`` slowly; it accepts the chat gateway token (with
  ``X-Local-AI-User``) and the real personal tokens of the token store.
* The real chat service (``webchat.server.build_state`` + uvicorn) runs on loopback:
  login, forced password change, streamed chat, persisted history, verify semantics,
  personal token creation (then used against the API front), logout.
* When a Caddy binary is available (``LOCAL_AI_TEST_CADDY`` or ``caddy`` on PATH), the
  rendered chat sites run in a real Caddy with ``tls internal``: the built-in site streams
  through ``reverse_proxy``, and the ``openwebui`` site's forward-auth chain proves that
  spoofed identity headers and the console cookie never reach the front end.

Run: ``pytest -m integration tests/integration/test_webchat_live.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")
pytest.importorskip("uvicorn")

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from local_ai_infra.apifront.auth import TokenAuthenticator
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.paths import Paths
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webchat.app import create_app
from local_ai_infra.webchat.caddy import render_chat_site
from local_ai_infra.webchat.server import build_state
from local_ai_infra.webchat.users import ChatUserStore

pytestmark = pytest.mark.integration

PASSWORD = "temporary passphrase 2026"  # noqa: S105 - test fixture
NEW_PASSWORD = "my own long passphrase 42"  # noqa: S105 - test fixture
GATEWAY = "lai_live-gateway-secret"
CHUNKS = ["Streaming ", "works ", "<b>safely</b>", " here."]
CHUNK_DELAY = 0.4
CSRF_RE = re.compile(r'name="csrf-token" content="([^"]+)"|name="csrf_token" value="([^"]+)"')
TOKEN_RE = re.compile(r'id="new-token">([^<]+)<')


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def csrf_of(html: str) -> str:
    match = CSRF_RE.search(html)
    assert match, html[:500]
    return match.group(1) or match.group(2)


class Server:
    """uvicorn in a thread (stopped by the fixture)."""

    def __init__(self, app: Any, port: int) -> None:
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                lifespan="on")  # fmt: skip
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.port = port

    def __enter__(self) -> Server:
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=15)


def fake_api_front(paths: Paths, seen: list[dict[str, Any]]) -> FastAPI:
    app = FastAPI()
    tokens = TokenAuthenticator(paths, scopes=("inference",))

    def identity(request: Request) -> str | None:
        auth = request.headers.get("authorization", "")
        secret = auth.removeprefix("Bearer ").strip()
        user = request.headers.get("x-local-ai-user")
        if secret == GATEWAY:
            return f"chat:{user}" if user else None
        found = tokens.authenticate(secret)
        return f"token:{found.owner}" if found else None

    @app.get("/v1/models")
    def models(request: Request) -> Response:
        who = identity(request)
        seen.append({"path": "/v1/models", "who": who})
        if who is None:
            return JSONResponse({"error": {"message": "invalid token"}}, status_code=401)
        return JSONResponse({"object": "list", "data": [{"id": "live-model"}]})

    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> Response:
        who = identity(request)
        body = await request.json()
        seen.append({"path": "/v1/chat/completions", "who": who, "body": body})
        if who is None:
            return JSONResponse({"error": {"message": "invalid token"}}, status_code=401)

        async def stream() -> AsyncIterator[bytes]:
            for chunk in CHUNKS:
                event = {"choices": [{"index": 0, "delta": {"content": chunk}}]}
                yield f"data: {json.dumps(event)}\n\n".encode()
                await asyncio.sleep(CHUNK_DELAY)
            yield b"data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def echo_front_end() -> FastAPI:
    """Stands for Open WebUI: shows what reached it."""
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    def echo(request: Request, path: str) -> Response:
        return JSONResponse({"path": "/" + path, "headers": dict(request.headers)})

    return app


@pytest.fixture
def root(app_ctx: AppContext) -> AppContext:
    ctx, paths = app_ctx, app_ctx.paths
    with ctx.transaction("live-users") as tx:
        ChatUserStore(paths).create(
            tx, "alice", PASSWORD, email="alice@example.org", first_name="Alice",
            last_name="Live", actor="admin", must_change_password=True,
        )  # fmt: skip
    token = paths.etc / "tokens" / "chat-gateway.token"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(GATEWAY + "\n")
    return ctx


def chat_service(ctx: AppContext, chat: ChatSettings, api_port: int, *, dev: bool) -> Server:
    state = build_state(
        ctx, chat=chat, web=WebSettings(), api_url=f"http://127.0.0.1:{api_port}",
        session_key=b"live-session-key-0123456789abcdef", dev=dev,
    )  # fmt: skip
    return Server(create_app(state), chat.internal_port)


def sse_deltas(response: httpx.Response) -> list[tuple[float, str, dict[str, Any]]]:
    """``(arrival time, event, data)`` of each SSE event, read as it arrives."""
    out: list[tuple[float, str, dict[str, Any]]] = []
    event = "message"
    for line in response.iter_lines():
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            out.append((time.monotonic(), event, json.loads(line[6:])))
    return out


def log_in_and_change_password(
    client: httpx.Client, next_path: str, password: str = PASSWORD
) -> None:
    page = client.get("/_auth/login", params={"next": next_path})
    response = client.post("/_auth/login", data={
        "username": "alice", "password": password, "csrf_token": csrf_of(page.text),
        "next": next_path,
    })  # fmt: skip
    assert response.status_code == 303, response.text
    if response.headers["location"].startswith("/_auth/password"):
        form = client.get(response.headers["location"])
        response = client.post("/_auth/password", data={
            "csrf_token": csrf_of(form.text), "current_password": PASSWORD,
            "new_password": NEW_PASSWORD, "repeat_password": NEW_PASSWORD, "next": next_path,
        })  # fmt: skip
        assert response.status_code == 303, response.text
        assert response.headers["location"] == next_path


def stream_question(client: httpx.Client, question: str, cid: str | None = None) -> list[Any]:
    csrf = csrf_of(client.get("/").text)
    with client.stream(
        "POST", "/api/chat", headers={"X-CSRF-Token": csrf},
        json={"content": question, "model": "live-model", "conversation_id": cid},
    ) as response:  # fmt: skip
        assert response.status_code == 200
        return sse_deltas(response)


def assert_streamed(events: list[tuple[float, str, dict[str, Any]]]) -> str:
    deltas = [(t, d["text"]) for t, e, d in events if e == "delta"]
    assert [text for _, text in deltas] == CHUNKS
    # Events arrive as the model writes them, not all at the end (no buffering).
    assert deltas[-1][0] - deltas[0][0] >= CHUNK_DELAY * (len(CHUNKS) - 1) * 0.6
    done = next(d for _, e, d in events if e == "done")
    assert "&lt;b&gt;safely&lt;/b&gt;" in done["html"]
    return str(next(d for _, e, d in events if e == "meta")["conversation_id"])


# -- direct (loopback) ----------------------------------------------------------------------------
def test_chat_service_end_to_end(root: AppContext) -> None:
    seen: list[dict[str, Any]] = []
    api_port, chat_port = free_port(), free_port()
    chat = ChatSettings(enabled=True, internal_port=chat_port, frontend_port=free_port())
    with Server(fake_api_front(root.paths, seen), api_port), \
            chat_service(root, chat, api_port, dev=True):  # fmt: skip
        base = f"http://127.0.0.1:{chat_port}"
        with httpx.Client(base_url=base, timeout=30) as client:
            # verify without a session: redirect for a navigation, 401 for fetch
            nav = client.get("/_auth/verify", headers={
                "Accept": "text/html", "Sec-Fetch-Mode": "navigate", "X-Forwarded-Uri": "/c/1",
            })  # fmt: skip
            assert nav.status_code == 302
            assert nav.headers["location"] == "/_auth/login?next=%2Fc%2F1"
            assert client.get("/_auth/verify").status_code == 401

            log_in_and_change_password(client, "/")
            ok = client.get("/_auth/verify", headers={"X-Local-AI-User": "mallory"})
            assert ok.status_code == 200
            assert ok.headers["x-local-ai-user"] == "alice"
            assert ok.headers["x-local-ai-email"] == "alice@example.org"

            page = client.get("/")
            assert "live-model" in page.text
            events = stream_question(client, "first question")
            cid = assert_streamed(events)
            events = stream_question(client, "second question", cid)
            assert_streamed(events)
            assert seen[-1]["who"] == "chat:alice"
            assert [m["content"] for m in seen[-1]["body"]["messages"]] == [
                "first question", "".join(CHUNKS), "second question",
            ]  # fmt: skip

            # history persisted on disk, visible after reload, isolated per user
            conversation = client.get(f"/c/{cid}")
            assert conversation.text.count("first question") >= 1
            assert "&lt;b&gt;safely&lt;/b&gt;" in conversation.text

            # personal token: created on the account page, accepted by the API front
            account = client.get("/_auth/account")
            created = client.post("/_auth/account/tokens", data={
                "csrf_token": csrf_of(account.text), "label": "laptop opencode", "days": "7",
                "current_password": NEW_PASSWORD,
            })  # fmt: skip
            assert created.status_code == 200, created.text
            match = TOKEN_RE.search(created.text)
            assert match
            secret = match.group(1)
            api = httpx.get(f"http://127.0.0.1:{api_port}/v1/models",
                            headers={"Authorization": f"Bearer {secret}"})  # fmt: skip
            assert api.status_code == 200
            assert seen[-1]["who"] == "token:alice"
            assert secret not in client.get("/_auth/account").text  # shown once

            # logout ends the session
            csrf = csrf_of(client.get("/_auth/account").text)
            assert client.post("/_auth/logout", data={"csrf_token": csrf}).status_code == 303
            assert client.get("/_auth/verify").status_code == 401
            assert (
                client.get(
                    "/", headers={"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}
                ).status_code
                == 303
            )
    db = root.paths.state / "chat" / "history.db"
    assert db.exists()
    audit = (root.paths.logs / "chat-audit.log").read_text()
    assert "chat.token.create" in audit
    assert secret not in audit


# -- through a real Caddy ------------------------------------------------------------------------
def caddy_binary() -> str | None:
    candidate = os.environ.get("LOCAL_AI_TEST_CADDY") or shutil.which("caddy")
    return candidate if candidate and Path(candidate).is_file() else None


@contextlib.contextmanager
def caddy(binary: str, sites: list[str], workdir: Path, http_port: int) -> Iterator[None]:
    config = workdir / "Caddyfile"
    config.write_text(
        "{\n\tadmin off\n\tskip_install_trust\n"
        f"\thttp_port {http_port}\n\tauto_https disable_redirects\n}}\n\n" + "\n".join(sites)
    )
    env = {**os.environ, "XDG_DATA_HOME": str(workdir / "data"),
           "XDG_CONFIG_HOME": str(workdir / "config")}  # fmt: skip
    log = (workdir / "caddy.log").open("w")
    process = subprocess.Popen(
        [binary, "run", "--config", str(config), "--adapter", "caddyfile"],
        stdout=log, stderr=subprocess.STDOUT, env=env,
    )  # fmt: skip
    try:
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()


def wait_https(url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(url, verify=False, timeout=2).status_code < 500:  # noqa: S501
                return
        time.sleep(0.3)
    raise RuntimeError(f"{url} not ready")


@pytest.mark.skipif(caddy_binary() is None, reason="no caddy binary (LOCAL_AI_TEST_CADDY)")
def test_through_caddy(root: AppContext, tmp_path: Path) -> None:
    binary = caddy_binary() or "caddy"
    seen: list[dict[str, Any]] = []
    api_port, echo_port = free_port(), free_port()
    builtin = ChatSettings(enabled=True, internal_port=free_port(), frontend_port=free_port(),
                           public_port=free_port())  # fmt: skip
    third = ChatSettings(enabled=True, frontend="openwebui", internal_port=free_port(),
                         frontend_port=echo_port, public_port=free_port())  # fmt: skip
    web = WebSettings(public_port=free_port(), http_port=free_port())
    sites = [render_chat_site(web, builtin), render_chat_site(web, third)]
    with Server(fake_api_front(root.paths, seen), api_port), \
            chat_service(root, builtin, api_port, dev=False), \
            chat_service(root, third, api_port, dev=False), \
            Server(echo_front_end(), echo_port), \
            caddy(binary, sites, tmp_path, web.http_port):  # fmt: skip
        built_url = f"https://localhost:{builtin.public_port}"
        third_url = f"https://localhost:{third.public_port}"
        wait_https(built_url + "/_auth/healthz")
        wait_https(third_url + "/_auth/healthz")

        # Built-in through Caddy: login, password change, streamed answer (flush_interval -1).
        with httpx.Client(base_url=built_url, verify=False, timeout=30) as client:  # noqa: S501
            log_in_and_change_password(client, "/")
            assert_streamed(stream_question(client, "through caddy"))

        # Open WebUI mode: forward_auth chain in front of the (echo) front end.
        with httpx.Client(base_url=third_url, verify=False, timeout=30) as client:  # noqa: S501
            spoof = {"X-Local-AI-User": "admin", "X-Local-AI-Email": "admin@example.org",
                     "Remote-User": "root"}  # fmt: skip
            denied = client.get("/anything", headers={**spoof, "Accept": "application/json"})
            assert denied.status_code == 401  # never reached the front end
            navigate = client.get("/c/7?x=1", headers={"Accept": "text/html",
                                                       "Sec-Fetch-Mode": "navigate"})  # fmt: skip
            assert navigate.status_code == 302
            assert navigate.headers["location"] == "/_auth/login?next=%2Fc%2F7%3Fx%3D1"
            log_in_and_change_password(client, "/_auth/account", NEW_PASSWORD)
            client.cookies.set("__Host-lai_session", "console-session-value", domain="localhost")
            reached = client.get("/anything", headers=spoof)
            assert reached.status_code == 200, reached.text
            headers = reached.json()["headers"]
            assert headers["x-local-ai-user"] == "alice"
            assert headers["x-local-ai-email"] == "alice@example.org"
            assert headers["x-local-ai-name"] == "Alice Live"
            assert "remote-user" not in headers
            cookie = headers.get("cookie", "")
            assert "lai_session" not in cookie
            assert "lai_chat" not in cookie
            # /_auth/* is served by the chat service itself, never by the front end
            assert "My account" in client.get("/_auth/account").text
