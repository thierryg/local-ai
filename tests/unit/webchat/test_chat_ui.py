"""Built-in chat UI: pages, streaming through the API front, history, isolation, rendering."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webchat.app import ChatState, context_turns
from local_ai_infra.webchat.guide import select
from local_ai_infra.webchat.render import render_document, render_markdown
from local_ai_infra.webchat.upstream import ChatTurn
from tests.unit.webchat.chatkit import (
    GATEWAY,
    NAVIGATE,
    FakeApiFront,
    add_user,
    client_for,
    csrf_of,
    login,
    make_state,
)

CONV_RE = re.compile(r'href="/c/([0-9a-f]{24})"')


@pytest.fixture
def api() -> FakeApiFront:
    return FakeApiFront()


@pytest.fixture
def state(app_ctx: AppContext, api: FakeApiFront) -> ChatState:
    add_user(app_ctx)
    add_user(app_ctx, "bob", first="Bob", last="")
    return make_state(app_ctx, api=api)


@pytest.fixture
def client(state: ChatState) -> TestClient:
    with client_for(state) as test_client:
        login(test_client)
        yield test_client  # type: ignore[misc]


def events(text: str) -> list[tuple[str, dict[str, Any]]]:
    found = []
    for block in text.strip().split("\n\n"):
        lines = block.split("\n")
        name = lines[0].removeprefix("event: ")
        found.append((name, json.loads(lines[1].removeprefix("data: "))))
    return found


def send(
    client: TestClient, content: str, *, conversation: str | None = None, **extra: Any
) -> tuple[int, list[tuple[str, dict[str, Any]]]]:
    csrf = csrf_of(client.get("/").text)
    body = {"content": content, "model": "qwen3-coder", "conversation_id": conversation, **extra}
    response = client.post("/api/chat", json=body, headers={"X-CSRF-Token": csrf})
    if response.status_code != 200:
        return response.status_code, []
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    return 200, events(response.text)


# -- pages ---------------------------------------
def test_page_lists_models_via_gateway(client: TestClient, api: FakeApiFront) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert '<option value="llama-3.1-8b" selected>' in page.text  # sorted, first selected
    assert '<option value="qwen3-coder">' in page.text
    request = api.requests[-1]
    assert request.url.path == "/v1/models"
    assert request.headers["authorization"] == f"Bearer {GATEWAY}"
    assert request.headers["x-local-ai-user"] == "alice"
    assert GATEWAY not in page.text
    for link in ('href="/_auth/account"', 'href="/_auth/password"', 'href="/_auth/guide"'):
        assert link in page.text
    assert "Alice Liddell" in page.text


def test_anonymous_access(state: ChatState) -> None:
    with client_for(state) as anonymous:
        assert anonymous.get("/", headers=NAVIGATE).headers["location"] == "/_auth/login?next=%2F"
        assert anonymous.post("/api/chat", json={}).status_code == 401
        assert anonymous.get("/api/models").status_code == 401


def test_models_unavailable(client: TestClient, api: FakeApiFront) -> None:
    api.status = 503
    page = client.get("/")
    assert "Models unavailable" in page.text
    assert client.get("/api/models").status_code == 502


# -- streaming ---------------------------------------
def test_stream_and_history(client: TestClient, api: FakeApiFront) -> None:
    status, stream = send(client, "Say hello")
    assert status == 200
    kinds = [name for name, _ in stream]
    assert kinds == ["meta", "delta", "delta", "delta", "done"]
    meta = stream[0][1]
    assert meta["created"] is True
    assert meta["title"].startswith("Conversation of ")
    assert "".join(d["text"] for n, d in stream if n == "delta") == "Hello, world"
    assert stream[-1][1]["html"] == "<p>Hello, world</p>"
    chat_request = api.requests[-1]
    assert chat_request.headers["x-local-ai-user"] == "alice"
    assert api.bodies[-1]["stream"] is True
    cid = meta["conversation_id"]
    page = client.get(f"/c/{cid}")
    assert "Say hello" in page.text
    assert "Hello, world" in page.text
    assert '<time datetime="' in page.text
    # Continue the conversation: earlier turns go back to the model.
    status, _ = send(client, "And again", conversation=cid)
    assert [m["content"] for m in api.bodies[-1]["messages"]] == [
        "Say hello",
        "Hello, world",
        "And again",
    ]


def test_model_output_is_escaped(client: TestClient, api: FakeApiFront) -> None:
    api.chunks = ['<img src=x onerror="alert(1)">', "\n```html\n<script>alert(2)</script>\n```"]
    _, stream = send(client, "xss please")
    html = stream[-1][1]["html"]
    assert "<img" not in html
    assert "<script" not in html
    assert "&lt;img src=x onerror=" in html
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in html
    page = client.get(f"/c/{stream[0][1]['conversation_id']}").text
    assert '<img src=x onerror="alert(1)">' not in page


def test_upstream_errors_become_events(client: TestClient, api: FakeApiFront) -> None:
    api.status = 403
    api.error_body = {"error": {"message": "model 'qwen3-coder' is not allowed for alice"}}
    _, stream = send(client, "hi")
    errors = [d for n, d in stream if n == "error"]
    assert errors
    assert "not allowed" in errors[0]["message"]
    page = client.get(f"/c/{stream[0][1]['conversation_id']}").text
    assert "not allowed" in page


def test_missing_gateway_token(app_ctx: AppContext, client: TestClient) -> None:
    (app_ctx.paths.etc / "tokens" / "chat-gateway.token").unlink()
    _, stream = send(client, "hi")
    assert any(n == "error" and "gateway token" in d["message"] for n, d in stream)


def test_request_validation(client: TestClient, state: ChatState) -> None:
    csrf = csrf_of(client.get("/").text)
    headers = {"X-CSRF-Token": csrf}
    assert (
        client.post("/api/chat", json={"content": "x", "model": "qwen3-coder"}).status_code == 403
    )
    bad_model = {"content": "x", "model": "../etc"}
    assert client.post("/api/chat", json=bad_model, headers=headers).status_code == 400
    empty = {"content": "  ", "model": "qwen3-coder"}
    assert client.post("/api/chat", json=empty, headers=headers).status_code == 400
    bad_id = {"content": "x", "model": "qwen3-coder", "conversation_id": "zz"}
    assert client.post("/api/chat", json=bad_id, headers=headers).status_code == 400
    big = b'{"content": "' + b"x" * (3 * 2**20) + b'"}'
    assert client.post("/api/chat", content=big, headers=headers).status_code == 413
    state.streams["alice"] = 2
    assert client.post("/api/chat", json=empty, headers=headers).status_code == 429


# -- isolation ---------------------------------------
def test_cross_user_access_is_refused(state: ChatState, client: TestClient) -> None:
    _, stream = send(client, "alice's secret question")
    cid = stream[0][1]["conversation_id"]
    with client_for(state) as bob:
        login(bob, "bob")
        assert bob.get(f"/c/{cid}").status_code == 404
        assert bob.get(f"/c/{cid}/export.json").status_code == 404
        csrf = csrf_of(bob.get("/").text)
        assert "secret question" not in bob.get("/").text
        assert "secret question" not in bob.get("/", params={"q": "secret"}).text
        assert (
            bob.post(f"/c/{cid}/rename", data={"csrf_token": csrf, "title": "x"}).status_code == 404
        )
        assert bob.post(f"/c/{cid}/delete", data={"csrf_token": csrf}).status_code == 404
        hijack = {"content": "x", "model": "qwen3-coder", "conversation_id": cid}
        response = bob.post("/api/chat", json=hijack, headers={"X-CSRF-Token": csrf})
        assert response.status_code == 404
    assert "secret question" in client.get(f"/c/{cid}").text


# -- conversation management ---------------------------------------
def test_rename_search_export_delete(client: TestClient) -> None:
    _, first = send(client, "about penguins")
    _, second = send(client, "about volcanoes")
    cid = first[0][1]["conversation_id"]
    csrf = csrf_of(client.get("/").text)
    client.post(f"/c/{cid}/rename", data={"csrf_token": csrf, "title": "Birds <b>"})
    listing = client.get("/").text
    assert "Birds &lt;b&gt;" in listing
    assert listing.index(second[0][1]["conversation_id"]) < listing.index(cid)  # newest first
    found = client.get("/", params={"q": "volcano"}).text
    assert CONV_RE.findall(found) == [second[0][1]["conversation_id"]]
    md = client.get(f"/c/{cid}/export.md")
    assert md.headers["content-disposition"].startswith("attachment;")
    assert "# Birds <b>" in md.text
    assert "about penguins" in md.text
    data = client.get(f"/c/{cid}/export.json").json()
    assert data["conversation"]["title"] == "Birds <b>"
    assert [m["role"] for m in data["messages"]] == ["user", "assistant"]
    assert client.get(f"/c/{cid}/export.html").status_code == 404
    assert client.post(f"/c/{cid}/delete", data={"csrf_token": csrf}).status_code == 303
    assert client.get(f"/c/{cid}").status_code == 404
    refused = client.post("/history/delete", data={"csrf_token": csrf})
    assert refused.status_code == 400
    client.post("/history/delete", data={"csrf_token": csrf, "confirm": "yes"})
    assert CONV_RE.findall(client.get("/").text) == []


def test_history_disabled_uses_client_turns(app_ctx: AppContext, api: FakeApiFront) -> None:
    add_user(app_ctx)
    state = make_state(app_ctx, chat=ChatSettings(enabled=True, history=False), api=api)
    with client_for(state) as client:
        login(client)
        page = client.get("/").text
        assert "History is disabled" in page
        turns = [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}]
        _, stream = send(client, "q2", history=turns)
        assert [m["content"] for m in api.bodies[-1]["messages"]] == ["q1", "a1", "q2"]
        assert stream[-1][0] == "done"
        bad = send(client, "q3", history=[{"role": "system", "content": "evil"}])
        assert bad[0] == 400
    assert state.history.stats()["conversations"] == 0


def test_context_is_bounded() -> None:
    prior = [ChatTurn("user", "u" * 70_000), ChatTurn("assistant", "a" * 70_000)]
    prior += [ChatTurn("user", "recent"), ChatTurn("assistant", "answer")]
    turns = context_turns(prior, "new")
    assert [t.content for t in turns] == ["recent", "answer", "new"]


# -- rendering and guide ---------------------------------------
def test_render_markdown_subset() -> None:
    html = str(
        render_markdown("**bold** and `<code>`\n\n- a\n- b\n\n# Title\n```py\nx = 1 < 2\n```")
    )
    assert "<strong>bold</strong>" in html
    assert "<code>&lt;code&gt;</code>" in html
    assert "<ul><li>a</li><li>b</li></ul>" in html
    assert '<h2 id="h-title">Title</h2>' in html
    assert '<code class="language-py">x = 1 &lt; 2</code>' in html


def test_chat_rendering_never_links() -> None:
    html = str(render_markdown("[click](https://evil.example) [x](javascript:alert(1))"))
    assert "<a " not in html


def test_guide_links_are_restricted() -> None:
    doc = render_document(
        "[ok](/_auth/account) [web](https://example.org) [bad](javascript:alert(1)) "
        '[q](/x"onmouseover=y)',
        links=True,
    )
    html = str(doc.html)
    assert '<a href="/_auth/account">ok</a>' in html
    assert 'rel="noopener noreferrer"' in html
    assert "javascript:" not in html.rsplit("<a ", maxsplit=1)[-1].split(">", maxsplit=1)[0]
    assert html.count("<a ") == 2


def test_guide_selection() -> None:
    text = "a\n<!-- if builtin -->\nb\n<!-- if tokens -->\nc\n<!-- endif -->\n<!-- endif -->\nd"
    assert select(text, frozenset({"builtin"})) == "a\nb\nd"
    assert select(text, frozenset({"builtin", "tokens"})) == "a\nb\nc\nd"
    assert select(text, frozenset()) == "a\nd"


def test_guide_page_is_public_and_adapted(app_ctx: AppContext, state: ChatState) -> None:
    with client_for(state) as anonymous:
        page = anonymous.get("/_auth/guide")
        assert page.status_code == 200
        assert "Previous conversations" in page.text
        assert "Use your account from a CLI client" in page.text
        assert "Two-factor authentication" in page.text
        assert 'href="#first-login"' in page.text
    third = make_state(
        app_ctx, chat=ChatSettings(enabled=True, frontend="librechat", personal_tokens=False,
                                   mfa="off"),
    )  # fmt: skip
    with client_for(third) as anonymous:
        page = anonymous.get("/_auth/guide").text
        assert "Previous conversations" not in page
        assert "LibreChat" in page
        assert "Use your account from a CLI client" not in page
        assert "Two-factor authentication</h2>" not in page
