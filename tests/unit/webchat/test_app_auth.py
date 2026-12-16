"""Chat service authentication: login, lockout, CSRF, sessions, password change, 2FA, links."""

from __future__ import annotations

import re

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core import totp
from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webchat.app import ChatState
from local_ai_infra.webchat.auth import COOKIE_NAME, safe_next
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.webchat.chatkit import (
    NAVIGATE,
    NEW_PASSWORD,
    PASSWORD,
    add_user,
    client_for,
    csrf_of,
    login,
    make_state,
    page_csrf,
)

SECRET_RE = re.compile(r'id="totp-secret">([A-Z2-7 ]+)<')
CODES_RE = re.compile(r"^([a-z2-9]{5}-[a-z2-9]{5})$", re.M)
CODES_BLOCK = re.compile(r'id="recovery-codes"><code>(.*?)</code>', re.S)


def recovery_codes(html: str) -> list[str]:
    block = CODES_BLOCK.search(html)
    return CODES_RE.findall(block.group(1)) if block else []


@pytest.fixture
def state(app_ctx: AppContext) -> ChatState:
    add_user(app_ctx)
    return make_state(app_ctx)


@pytest.fixture
def client(state: ChatState) -> TestClient:
    with client_for(state) as test_client:
        yield test_client  # type: ignore[misc]


def verify(client: TestClient, **headers: str) -> int:
    return client.get("/_auth/verify", headers=headers).status_code


# -- login ---------------------------------------------------------------------------------
def test_login_page_headers_and_cookie(client: TestClient) -> None:
    page = client.get("/_auth/login")
    assert page.status_code == 200
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert "unsafe-inline" not in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["x-frame-options"] == "DENY"
    cookie = page.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE_NAME}=")
    for attribute in ("HttpOnly", "Path=/", "SameSite=strict", "Secure"):
        assert attribute in cookie
    assert "<script>" not in page.text  # no inline script (CSP)


def test_login_success_rotates_session(client: TestClient) -> None:
    client.get("/_auth/login")
    before = client.cookies.get(COOKIE_NAME)
    response = login(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert client.cookies.get(COOKIE_NAME) != before
    assert verify(client) == 200


def test_login_with_email(client: TestClient) -> None:
    assert login(client, "ALICE@example.org").status_code == 303
    assert verify(client) == 200


def test_uniform_errors(client: TestClient) -> None:
    wrong = login(client, "alice", "wrong password value")
    unknown = login(client, "nobody", "wrong password value")
    assert wrong.status_code == unknown.status_code == 401
    assert "Invalid user name or password." in wrong.text
    assert "Invalid user name or password." in unknown.text


def test_disabled_user_gets_the_same_error(app_ctx: AppContext, client: TestClient) -> None:
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).update(tx, "alice", disabled=True)
    response = login(client)
    assert response.status_code == 401
    assert "Invalid user name or password." in response.text


def test_lockout_per_user_even_with_right_password(client: TestClient) -> None:
    for _ in range(3):
        login(client, "alice", "wrong password value")
    locked = login(client)
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    assert verify(client) == 401


def test_lockout_counts_email_and_username_together(client: TestClient) -> None:
    login(client, "alice", "wrong password value")
    login(client, "alice@example.org", "wrong password value")
    login(client, "alice", "wrong password value")
    assert login(client, "alice@example.org").status_code == 429


def test_login_requires_csrf(client: TestClient) -> None:
    client.get("/_auth/login")
    response = client.post("/_auth/login", data={"username": "alice", "password": PASSWORD})
    assert response.status_code == 403
    assert verify(client) == 401


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("/c/abc?x=1", "/c/abc?x=1"),
        ("//evil.example/", "/"),
        ("https://evil.example/", "/"),
        ("/\\evil.example", "/"),
        ("/_auth/logout", "/"),
        ("/_auth/oidc/authorize?client_id=x", "/_auth/oidc/authorize?client_id=x"),
        ("/_auth/account", "/_auth/account"),
        ("javascript:alert(1)", "/"),
    ],
)
def test_safe_next(target: str, expected: str) -> None:
    assert safe_next(target) == expected


def test_login_redirect_is_never_off_site(client: TestClient) -> None:
    response = login(client, next_path="https://evil.example/")
    assert response.headers["location"] == "/"


def test_unknown_host_is_refused(client: TestClient) -> None:
    assert client.get("/_auth/login", headers={"Host": "evil.example"}).status_code == 400


def test_logout(client: TestClient) -> None:
    login(client)
    csrf = page_csrf(client, "/_auth/account")
    assert client.get("/_auth/logout").status_code == 200  # confirmation page (OIDC logout)
    response = client.post("/_auth/logout", data={"csrf_token": csrf})
    assert response.status_code == 303
    assert verify(client) == 401


# -- sessions end with the account -----------------------------------------------------------
def test_disabling_the_user_ends_the_session(app_ctx: AppContext, client: TestClient) -> None:
    login(client)
    assert verify(client) == 200
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).update(tx, "alice", disabled=True)
    assert verify(client) == 401


def test_deleting_the_user_ends_the_session(app_ctx: AppContext, client: TestClient) -> None:
    login(client)
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).delete(tx, "alice")
    assert verify(client) == 401


def test_admin_reset_ends_the_session(app_ctx: AppContext, client: TestClient) -> None:
    login(client)
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).set_password(tx, "alice", NEW_PASSWORD, must_change=True)
    assert verify(client) == 401


# -- forced and self-service password change ----------------------------------------------------
def test_forced_password_change(app_ctx: AppContext, state: ChatState) -> None:
    add_user(app_ctx, "bob", must_change=True)
    with client_for(state) as client:
        response = login(client, "bob", next_path="/c/x")
        assert response.headers["location"].startswith("/_auth/password?next=")
        assert verify(client) == 401
        assert client.get("/", headers=NAVIGATE).headers["location"].startswith("/_auth/password")
        assert client.get("/_auth/account", headers=NAVIGATE).status_code == 303
        csrf = page_csrf(client, "/_auth/password")
        changed = client.post(
            "/_auth/password",
            data={
                "csrf_token": csrf,
                "current_password": PASSWORD,
                "new_password": NEW_PASSWORD,
                "repeat_password": NEW_PASSWORD,
                "next": "/c/x",
            },
        )
        assert changed.status_code == 303
        assert changed.headers["location"] == "/c/x"
        assert verify(client) == 200
    user = ChatUserStore(app_ctx.paths).get("bob")
    assert user is not None
    assert not user.must_change_password


def test_password_change_rejections(client: TestClient) -> None:
    login(client)
    csrf = page_csrf(client, "/_auth/password")
    response = client.post(
        "/_auth/password",
        data={
            "csrf_token": csrf,
            "current_password": "not the password",
            "new_password": "short",
            "repeat_password": "different",
        },
    )
    assert response.status_code == 400
    for fragment in ("current password is wrong", "differ", "at least 12"):
        assert fragment in response.text


def test_password_change_ends_other_sessions(state: ChatState) -> None:
    with client_for(state) as first, client_for(state) as second:
        login(first)
        login(second)
        csrf = page_csrf(first, "/_auth/password")
        first.post(
            "/_auth/password",
            data={
                "csrf_token": csrf,
                "current_password": PASSWORD,
                "new_password": NEW_PASSWORD,
                "repeat_password": NEW_PASSWORD,
            },
        )
        assert verify(first) == 200
        assert verify(second) == 401


def test_password_change_requires_csrf(client: TestClient) -> None:
    login(client)
    response = client.post(
        "/_auth/password",
        data={
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "repeat_password": NEW_PASSWORD,
        },
    )
    assert response.status_code == 403


# -- second factor ----------------------------------------------------------------------------
def _enroll(client: TestClient) -> tuple[str, list[str]]:
    page = client.get("/_auth/mfa/enroll")
    assert page.status_code == 200
    secret = SECRET_RE.search(page.text)
    assert secret, page.text
    raw = secret.group(1).replace(" ", "")
    done = client.post(
        "/_auth/mfa/enroll",
        data={"csrf_token": csrf_of(page.text), "code": totp.totp(raw), "next": "/"},
    )
    assert done.status_code == 200, done.text
    return raw, recovery_codes(done.text)


def _mfa(client: TestClient, code: str) -> int:
    page = client.get("/_auth/mfa")
    return client.post(
        "/_auth/mfa", data={"csrf_token": csrf_of(page.text), "code": code, "next": "/"}
    ).status_code


def test_required_mfa_forces_enrollment_then_codes(app_ctx: AppContext, state: ChatState) -> None:
    add_user(app_ctx, "carol", mfa_required=True)
    with client_for(state) as client:
        response = login(client, "carol")
        assert response.headers["location"].startswith("/_auth/mfa/enroll")
        assert verify(client) == 401  # restricted until enrolled
        assert (
            client.get("/_auth/verify", headers=NAVIGATE)
            .headers["location"]
            .startswith("/_auth/mfa/enroll")
        )
        secret, codes = _enroll(client)
        assert len(codes) == 10
        assert verify(client) == 200
    # Next login: the code is required; verify refuses the half-authenticated session.
    with client_for(state) as client:
        assert login(client, "carol").headers["location"].startswith("/_auth/mfa?")
        assert verify(client) == 401
        assert client.get("/", headers=NAVIGATE).headers["location"].startswith("/_auth/mfa?")
        assert client.get("/_auth/account", headers=NAVIGATE).status_code == 303
        assert _mfa(client, "000000") == 401
        assert verify(client) == 401
        assert _mfa(client, codes[0]) == 303  # recovery code
        assert verify(client) == 200
    with client_for(state) as client:
        login(client, "carol")
        assert _mfa(client, codes[0]) == 401  # single use
        assert verify(client) == 401
    assert secret


def test_mfa_attempts_are_throttled(app_ctx: AppContext, state: ChatState) -> None:
    add_user(app_ctx, "dave", mfa_required=True)
    with client_for(state) as client:
        login(client, "dave")
        secret, _ = _enroll(client)
    with client_for(state) as client:
        login(client, "dave")
        for _ in range(3):
            assert _mfa(client, "000000") == 401
        assert _mfa(client, totp.totp(secret)) == 429


def test_mfa_policy_off_skips_the_second_factor(app_ctx: AppContext) -> None:
    add_user(app_ctx, "erin", mfa_required=True)
    state = make_state(app_ctx, chat=ChatSettings(enabled=True, mfa="off"))
    with client_for(state) as client:
        assert login(client, "erin").headers["location"] == "/"
        assert verify(client) == 200


def test_optional_mfa_recovery_codes_and_disable(app_ctx: AppContext, client: TestClient) -> None:
    login(client)
    _, codes = _enroll(client)
    account = client.get("/_auth/account")
    assert "Disable two-factor authentication" in account.text
    csrf = csrf_of(account.text)
    refused = client.post(
        "/_auth/account/mfa/disable",
        data={"csrf_token": csrf, "current_password": PASSWORD, "code": "000000"},
    )
    assert refused.status_code == 400
    regenerated = client.post(
        "/_auth/account/mfa/recovery",
        data={"csrf_token": csrf, "current_password": PASSWORD, "code": codes[0]},
    )
    assert regenerated.status_code == 200
    fresh = recovery_codes(regenerated.text)
    assert len(fresh) == 10
    stale = client.post(
        "/_auth/account/mfa/disable",
        data={"csrf_token": csrf, "current_password": PASSWORD, "code": codes[1]},
    )
    assert stale.status_code == 400  # old codes were replaced
    disabled = client.post(
        "/_auth/account/mfa/disable",
        data={"csrf_token": csrf, "current_password": PASSWORD, "code": fresh[0]},
    )
    assert disabled.status_code == 303
    user = ChatUserStore(app_ctx.paths).get("alice")
    assert user is not None
    assert not user.mfa_enabled
    assert verify(client) == 200


def test_mfa_cannot_be_disabled_when_required(app_ctx: AppContext, state: ChatState) -> None:
    add_user(app_ctx, "frank", mfa_required=True)
    with client_for(state) as client:
        login(client, "frank")
        _enroll(client)
        account = client.get("/_auth/account")
        assert "Disable two-factor authentication" not in account.text
        response = client.post(
            "/_auth/account/mfa/disable",
            data={"csrf_token": csrf_of(account.text), "current_password": PASSWORD, "code": "1"},
        )
        assert response.status_code == 403


# -- invitation and reset links -------------------------------------------------------------------
def test_invitation_link_sets_password_once(app_ctx: AppContext, client: TestClient) -> None:
    add_user(app_ctx, "gina", password=None)
    with app_ctx.transaction("t") as tx:
        secret = ChatUserStore(app_ctx.paths).create_link(tx, "gina", "invite", actor="admin")
    assert login(client, "gina", "").status_code == 401  # invitation pending: no password
    page = client.get(f"/_auth/link/{secret}")
    assert page.status_code == 200
    assert "Welcome" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    done = client.post(
        f"/_auth/link/{secret}",
        data={
            "csrf_token": csrf_of(page.text),
            "new_password": NEW_PASSWORD,
            "repeat_password": NEW_PASSWORD,
        },
    )
    assert done.status_code == 200
    assert "You can log in now" in done.text
    assert client.get(f"/_auth/link/{secret}").status_code == 404  # used
    assert login(client, "gina", NEW_PASSWORD).status_code == 303


def test_reset_link_wording_and_invalid_links(app_ctx: AppContext, client: TestClient) -> None:
    with app_ctx.transaction("t") as tx:
        secret = ChatUserStore(app_ctx.paths).create_link(tx, "alice", "reset", actor="admin")
    assert "Reset your password" in client.get(f"/_auth/link/{secret}").text
    invalid = client.get("/_auth/link/not-a-valid-secret")
    assert invalid.status_code == 404
    assert "invalid or has expired" in invalid.text


def test_link_policy_errors(app_ctx: AppContext, client: TestClient) -> None:
    with app_ctx.transaction("t") as tx:
        secret = ChatUserStore(app_ctx.paths).create_link(tx, "alice", "reset", actor="admin")
    page = client.get(f"/_auth/link/{secret}")
    response = client.post(
        f"/_auth/link/{secret}",
        data={"csrf_token": csrf_of(page.text), "new_password": "x", "repeat_password": "y"},
    )
    assert response.status_code == 400
    assert client.get(f"/_auth/link/{secret}").status_code == 200  # not consumed


# -- audit and login history --------------------------------------------------------------------
def test_audit_and_login_history(app_ctx: AppContext, client: TestClient) -> None:
    login(client, "alice", "wrong password value")
    login(client)
    audit = (app_ctx.paths.logs / "chat-audit.log").read_text()
    assert '"actor": "chat:alice"' in audit
    assert PASSWORD not in audit
    account = client.get("/_auth/account", headers={"User-Agent": "pytest-agent"})
    assert "Recent logins" in account.text
    assert "wrong password" in account.text
    assert "testclient" in account.text  # user agent of the login requests
