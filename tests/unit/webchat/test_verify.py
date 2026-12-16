"""``/_auth/verify``: the Caddy forward_auth target (decisions C-2, C-5, C-8)."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core import totp
from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webchat import oidc
from local_ai_infra.webchat.app import ChatState
from local_ai_infra.webchat.auth import header_value, wants_redirect
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.webchat.chatkit import NAVIGATE, add_user, client_for, login, make_state


@pytest.fixture
def state(app_ctx: AppContext) -> ChatState:
    add_user(app_ctx, first="Zoë", last="Ångström")
    return make_state(app_ctx, chat=ChatSettings(enabled=True, frontend="openwebui"))


@pytest.fixture
def client(state: ChatState) -> TestClient:
    with client_for(state) as test_client:
        yield test_client  # type: ignore[misc]


def test_navigation_without_session_redirects_to_login(client: TestClient) -> None:
    response = client.get("/_auth/verify", headers={**NAVIGATE, "X-Forwarded-Uri": "/c/42?x=1&y=2"})
    assert response.status_code == 302
    assert response.headers["location"] == "/_auth/login?next=%2Fc%2F42%3Fx%3D1%26y%3D2"
    assert response.headers["cache-control"] == "no-store"


def test_unsafe_forwarded_uri_is_not_reflected(client: TestClient) -> None:
    response = client.get(
        "/_auth/verify", headers={**NAVIGATE, "X-Forwarded-Uri": "//evil.example/x"}
    )
    assert response.headers["location"] == "/_auth/login?next=%2F"


@pytest.mark.parametrize(
    "headers",
    [
        {"Accept": "application/json"},
        {"Accept": "text/html", "Sec-Fetch-Mode": "cors"},
        {"Accept": "text/html", "X-Requested-With": "XMLHttpRequest"},
        {"Accept": "text/html", "X-Forwarded-Method": "POST"},
        {},
    ],
)
def test_api_calls_get_401(client: TestClient, headers: dict[str, str]) -> None:
    response = client.get("/_auth/verify", headers=headers)
    assert response.status_code == 401
    assert "x-local-ai-user" not in response.headers


def test_valid_session_returns_identity(client: TestClient) -> None:
    assert login(client, next_path="/_auth/account").status_code == 303
    response = client.get("/_auth/verify")
    assert response.status_code == 200
    assert response.headers["x-local-ai-user"] == "alice"
    assert response.headers["x-local-ai-email"] == "alice@example.org"
    assert response.headers["x-local-ai-name"] == "Zo%C3%AB %C3%85ngstr%C3%B6m"


def test_spoofed_identity_headers_are_ignored(client: TestClient) -> None:
    spoof = {"X-Local-AI-User": "admin", "X-Local-AI-Email": "admin@example.org"}
    assert client.get("/_auth/verify", headers=spoof).status_code == 401
    login(client, next_path="/_auth/account")
    response = client.get("/_auth/verify", headers=spoof)
    assert response.headers["x-local-ai-user"] == "alice"


def test_forged_cookie_is_refused(client: TestClient) -> None:
    client.cookies.set("__Host-lai_chat", "forged.0123456789abcdef0123456789abcdef")
    assert client.get("/_auth/verify").status_code == 401


def test_console_cookie_is_not_a_chat_session(client: TestClient) -> None:
    login(client, next_path="/_auth/account")
    value = client.cookies.get("__Host-lai_chat")
    assert value
    client.cookies.clear()
    client.cookies.set("__Host-lai_session", value)
    assert client.get("/_auth/verify").status_code == 401


def test_session_idle_timeout(app_ctx: AppContext) -> None:
    now = [1_800_000_000.0]
    add_user(app_ctx, "bob")
    state = make_state(
        app_ctx, chat=ChatSettings(enabled=True, frontend="openwebui"), clock=lambda: now[0]
    )
    with client_for(state) as client:
        login(client, "bob", next_path="/_auth/account")
        assert client.get("/_auth/verify").status_code == 200
        now[0] += state.sessions.idle + 1
        assert client.get("/_auth/verify").status_code == 401


def test_third_party_mode_serves_no_chat_ui(client: TestClient) -> None:
    login(client, next_path="/_auth/account")
    assert client.get("/").status_code == 404
    assert client.post("/api/chat", json={}).status_code == 404
    health = client.get("/_auth/healthz")
    assert health.json() == {"status": "ok", "frontend": "openwebui"}
    assert client.get("/_auth/login").headers["location"] == "/_auth/account"


def test_helpers() -> None:
    assert header_value("plain ASCII") == "plain ASCII"
    assert header_value("100%\r\nX: y") == "100%25%0D%0AX: y"
    assert wants_redirect({"sec-fetch-mode": "navigate"}, "GET")
    assert not wants_redirect({"accept": "text/html", "hx-request": "true"}, "GET")
    assert wants_redirect({"accept": "text/html"}, "GET")


# -- OIDC (LibreChat): only complete sessions get an authorization code ------------------------
REDIRECT = "https://chat.example.org/oauth/openid/callback"
AUTHORIZE = {
    "client_id": "librechat",
    "redirect_uri": REDIRECT,
    "response_type": "code",
    "scope": "openid profile email",
    "state": "st",
}


def _oidc_state(ctx: AppContext) -> ChatState:
    with ctx.transaction("t") as tx:
        oidc.register_client(
            ctx, tx, issuer="https://chat.example.org/_auth/oidc", client_id="librechat",
            client_secret="s" * 32, redirect_uris=(REDIRECT,),
        )  # fmt: skip
    state = make_state(ctx, chat=ChatSettings(enabled=True, frontend="librechat"))
    state.oidc = oidc.OidcProvider(ctx.paths)
    return state


def _authorize(client: TestClient) -> str:
    response = client.get("/_auth/oidc/authorize", params=AUTHORIZE)
    assert response.status_code in (302, 303), response.text
    return response.headers["location"]


def test_oidc_code_needs_a_complete_session(app_ctx: AppContext) -> None:
    add_user(app_ctx, "mfa", mfa_required=True)
    add_user(app_ctx, "temp", must_change=True)
    with app_ctx.transaction("t") as tx:
        secret = totp.generate_secret()
        ChatUserStore(app_ctx.paths).enroll_mfa(tx, "mfa", secret, totp.totp(secret))
    state = _oidc_state(app_ctx)
    with client_for(state) as anonymous:
        assert _authorize(anonymous).startswith("/_auth/login?next=")
    for name in ("mfa", "temp"):  # second factor pending / forced password change pending
        with client_for(state) as client:
            assert login(client, name).status_code == 303
            location = _authorize(client)
            assert "code=" not in location
            assert location.startswith("/_auth/login?next=")
    with client_for(state) as client:
        add_user(app_ctx, "ok")
        login(client, "ok")
        location = _authorize(client)
        assert location.startswith(REDIRECT + "?code=")
