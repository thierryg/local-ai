"""Login, lockout, session cookie, CSRF, security headers, API bearer tokens."""

from __future__ import annotations

from fastapi.testclient import TestClient

from local_ai_infra.webadmin.app import CSP, WebState
from local_ai_infra.webadmin.security import (
    LoginThrottle,
    SessionManager,
    check_password_policy,
    hash_password,
    verify_password,
)

from .conftest import ADMIN, PASSWORD, Clock, audit_lines, login, page_csrf


def test_login_success_sets_hardened_cookie(client: TestClient, web_state: WebState) -> None:
    response = login(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("__Host-lai_session=")
    lowered = cookie.lower()
    for flag in ("secure", "httponly", "samesite=strict", "path=/"):
        assert flag in lowered
    assert "domain=" not in lowered
    assert any(e["action"] == "login" and e["result"] == "ok" for e in audit_lines(web_state))


def test_login_failure_and_lockout(client: TestClient, web_state: WebState) -> None:
    for _ in range(3):
        response = login(client, password="wrong password!!")  # noqa: S106 - test value
        assert response.status_code in (401, 429)
    locked = login(client)  # right password, but locked out now
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0
    entries = audit_lines(web_state)
    assert any(e["action"] == "login" and e["result"] == "failed" for e in entries)
    assert all(PASSWORD not in str(e) and "wrong password" not in str(e) for e in entries)


def test_throttle_backoff_and_expiry() -> None:
    clock = Clock()
    throttle = LoginThrottle(max_failures=2, base_seconds=10, cap_seconds=40, clock=clock)
    assert throttle.failure("u") == 0
    assert throttle.failure("u") == 10
    assert throttle.retry_after("u") == 10
    clock.now += 11
    assert throttle.retry_after("u") == 0
    assert throttle.failure("u") == 20  # backoff doubles
    clock.now += 21
    assert throttle.failure("u") == 40
    clock.now += 41
    assert throttle.failure("u") == 40  # capped
    throttle.success("u")
    assert throttle.retry_after("u") == 0


def test_session_idle_and_absolute_timeouts() -> None:
    clock = Clock()
    sessions = SessionManager(b"s" * 32, idle_seconds=60, absolute_seconds=300, clock=clock)
    cookie = sessions.cookie_value(sessions.login(None, "admin"))
    assert sessions.get(cookie) is not None
    clock.now += 61
    assert sessions.get(cookie) is None  # idle
    cookie = sessions.cookie_value(sessions.login(None, "admin"))
    for _ in range(7):
        clock.now += 50
        sessions.get(cookie)
    assert sessions.get(cookie) is None  # absolute
    assert sessions.get(cookie[:-2] + "xx") is None  # forged signature


def test_unauthenticated_access_redirects_or_401(client: TestClient) -> None:
    page = client.get("/admin/models", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"].startswith("/admin/login")
    assert client.get("/admin/api/status").status_code == 401
    assert client.get("/admin/api/inventory").status_code == 401
    assert client.get("/admin/partials/live", follow_redirects=False).status_code in (303, 401)


def test_csrf_required_on_post(admin_client: TestClient, web_state: WebState) -> None:
    missing = admin_client.post("/admin/clients/tokens", data={"client": "x"})
    assert missing.status_code == 403
    wrong = admin_client.post("/admin/clients/tokens", data={"client": "x", "csrf_token": "forged"})
    assert wrong.status_code == 403
    assert web_state.tokens.load() == []


def test_security_headers(client: TestClient) -> None:
    response = client.get("/admin/login")
    headers = response.headers
    assert headers["content-security-policy"] == CSP
    assert "unsafe-inline" not in CSP
    assert "unsafe-eval" not in CSP
    assert "max-age=" in headers["strict-transport-security"]
    assert headers["x-frame-options"] == "DENY"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    assert "camera=()" in headers["permissions-policy"]
    assert "no-store" in headers["cache-control"]
    assert "<script>" not in response.text
    assert " style=" not in response.text


def test_untrusted_host_rejected(client: TestClient) -> None:
    assert client.get("/admin/login", headers={"host": "evil.example"}).status_code == 400


def test_api_bearer_admin_token(client: TestClient, web_state: WebState) -> None:
    with web_state.ctx.transaction("t") as tx:
        _, admin_secret = web_state.tokens.create(tx, "automation", "admin", "test")
        _, inference_secret = web_state.tokens.create(tx, "aider", "inference", "test")
    ok = client.get("/admin/api/status", headers={"authorization": f"Bearer {admin_secret}"})
    assert ok.status_code == 200
    denied = client.get(
        "/admin/api/status", headers={"authorization": f"Bearer {inference_secret}"}
    )
    assert denied.status_code == 401


def test_password_policy_and_hashing() -> None:
    assert check_password_policy("admin", "short")
    assert check_password_policy("administrator1", "administrator1")
    assert check_password_policy("admin", "aaaaaaaaaaaaaaaa")
    assert check_password_policy("admin", "line\nbreak in password")
    assert check_password_policy(ADMIN, PASSWORD) == []
    digest = hash_password(PASSWORD)
    assert digest.startswith("$argon2id$")
    assert verify_password(digest, PASSWORD)
    assert not verify_password(digest, PASSWORD + "x")


def test_password_change(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client)
    new = "another long passphrase 42"
    response = admin_client.post(
        "/admin/settings/password",
        data={"csrf_token": csrf, "current": PASSWORD, "new": new, "confirm": new},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert web_state.admins.authenticate(ADMIN, new)
    assert any(
        e["action"] == "admin.password" and e["result"] == "ok" for e in audit_lines(web_state)
    )
