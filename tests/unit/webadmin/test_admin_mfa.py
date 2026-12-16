"""Second factor (TOTP) of console administrators (``web.admin_mfa``)."""

from __future__ import annotations

import re
import stat
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.core import totp
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.webadmin.admin_mfa import AdminMfaStore
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.stores import AdminStore
from tests.unit.webadmin.conftest import ADMIN, PASSWORD, audit_lines, csrf_of, login, page_csrf

SECRET_RE = re.compile(r"Secret key \(manual entry\): <code>([A-Z2-7 ]+)</code>")


def enroll_store(ctx: AppContext, user: str = ADMIN) -> tuple[str, list[str]]:
    secret = totp.generate_secret()
    store = AdminMfaStore(ctx.paths)
    with ctx.transaction("t") as tx:
        codes = store.enroll(tx, user, secret, totp.totp(secret))
    # The enrollment consumed the current step: tests use the next one.
    return secret, codes


def next_code(secret: str) -> str:
    return totp.hotp(secret, totp.current_step() + 1)


def mfa_post(client: TestClient, code: str) -> Any:
    page = client.get("/admin/login/mfa")
    return client.post(
        "/admin/login/mfa",
        data={"csrf_token": csrf_of(page.text), "code": code},
        follow_redirects=False,
    )


def all_text(state: WebState) -> str:
    return state.audit.path.read_text() if state.audit.path.exists() else ""


# -- store ------------------------------------------------------------------------------------
def test_store_enroll_verify_replay_and_recovery(app_ctx: AppContext) -> None:
    secret, codes = enroll_store(app_ctx)
    store = AdminMfaStore(app_ctx.paths)
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    raw = store.path.read_text()
    assert all(c not in raw for c in codes)
    assert store.status() == {ADMIN: True}
    code = next_code(secret)
    with app_ctx.transaction("t") as tx:
        assert store.verify(tx, ADMIN, code)
    with app_ctx.transaction("t") as tx:
        assert not store.verify(tx, ADMIN, code)  # replay
    with app_ctx.transaction("t") as tx:
        assert store.verify(tx, ADMIN, codes[0].upper())
    with app_ctx.transaction("t") as tx:
        assert not store.verify(tx, ADMIN, codes[0])  # single use
    with app_ctx.transaction("t") as tx:
        assert not store.verify(tx, "nobody", code)
    with app_ctx.transaction("t") as tx:
        assert store.reset(tx, ADMIN)
    assert store.get(ADMIN) is None


def test_store_refuses_a_wrong_enrollment_code(app_ctx: AppContext) -> None:
    secret = totp.generate_secret()
    with pytest.raises(UsageError), app_ctx.transaction("t") as tx:
        AdminMfaStore(app_ctx.paths).enroll(
            tx, ADMIN, secret, "000000" if totp.totp(secret) != "000000" else "111111"
        )


# -- login flow -------------------------------------------------------------------------------
def test_optional_policy_without_enrollment_keeps_the_normal_login(
    admin_client: TestClient,
) -> None:
    assert admin_client.get("/admin/").status_code == 200


def test_enrolled_admin_needs_the_second_step(
    client: TestClient, web_state: WebState, app_ctx: AppContext
) -> None:
    secret, _ = enroll_store(app_ctx)
    first = login(client)
    assert first.status_code == 303
    assert first.headers["location"] == "/admin/login/mfa"
    # Pending session: no admin access yet.
    assert client.get("/admin/", follow_redirects=False).status_code == 303
    assert client.get("/admin/api/status").status_code == 401
    bad = mfa_post(client, "000000" if next_code(secret) != "000000" else "111111")
    assert bad.status_code == 401
    ok = mfa_post(client, next_code(secret))
    assert ok.status_code == 303
    assert client.get("/admin/").status_code == 200
    actions = [(e["action"], e["result"]) for e in audit_lines(web_state)]
    assert ("login", "mfa-pending") in actions
    assert ("login.mfa", "failed") in actions
    assert ("login.mfa", "ok") in actions
    assert secret not in all_text(web_state)


def test_replayed_code_is_refused_at_login(client: TestClient, app_ctx: AppContext) -> None:
    secret, _ = enroll_store(app_ctx)
    login(client)
    code = next_code(secret)
    assert mfa_post(client, code).status_code == 303
    client.cookies.clear()
    login(client)
    assert mfa_post(client, code).status_code == 401


def test_recovery_code_signs_in_once(client: TestClient, app_ctx: AppContext) -> None:
    _, codes = enroll_store(app_ctx)
    login(client)
    assert mfa_post(client, codes[3]).status_code == 303
    client.cookies.clear()
    login(client)
    assert mfa_post(client, codes[3]).status_code == 401


def test_wrong_codes_are_throttled(
    client: TestClient, web_state: WebState, app_ctx: AppContext
) -> None:
    secret, _ = enroll_store(app_ctx)
    wrong = "000000" if next_code(secret) != "000000" else "111111"
    login(client)
    statuses = [mfa_post(client, wrong).status_code for _ in range(4)]
    assert statuses[-1] == 429
    # Even the right code waits for the lockout to end.
    assert mfa_post(client, next_code(secret)).status_code == 429
    assert any(
        e["result"] == "locked" for e in audit_lines(web_state) if e["action"] == "login.mfa"
    )


def test_second_step_needs_csrf_and_a_pending_session(
    client: TestClient, app_ctx: AppContext
) -> None:
    enroll_store(app_ctx)
    assert client.get("/admin/login/mfa", follow_redirects=False).status_code == 303
    login(client)
    resp = client.post(
        "/admin/login/mfa", data={"csrf_token": "x", "code": "123456"}, follow_redirects=False
    )
    assert resp.status_code == 403


def test_off_policy_skips_the_second_factor(
    client: TestClient, web_state: WebState, app_ctx: AppContext
) -> None:
    enroll_store(app_ctx)
    web_state.settings = web_state.settings.model_copy(update={"admin_mfa": "off"})
    resp = login(client)
    assert resp.headers["location"] == "/admin/"


def test_required_policy_forces_enrollment(
    client: TestClient, web_state: WebState, app_ctx: AppContext
) -> None:
    web_state.settings = web_state.settings.model_copy(update={"admin_mfa": "required"})
    resp = login(client)
    assert resp.headers["location"] == "/admin/login/mfa"
    assert client.get("/admin/settings", follow_redirects=False).status_code == 303
    page = client.get("/admin/login/mfa")
    assert "Set up a second factor" in page.text
    match = SECRET_RE.search(page.text)
    assert match
    secret = match.group(1).replace(" ", "")
    done = client.post(
        "/admin/login/mfa", data={"csrf_token": csrf_of(page.text), "code": totp.totp(secret)}
    )
    assert done.status_code == 200
    assert "recovery codes" in done.text
    assert AdminMfaStore(app_ctx.paths).get(ADMIN) is not None
    assert client.get("/admin/").status_code == 200
    assert secret not in all_text(web_state)
    # The recovery codes are not shown again.
    assert "Save your recovery codes" not in client.get("/admin/settings").text


# -- settings ---------------------------------------------------------------------------------
def test_enroll_from_settings_then_disable(
    admin_client: TestClient, web_state: WebState, app_ctx: AppContext
) -> None:
    token = page_csrf(admin_client)
    start = admin_client.post("/admin/settings/mfa/start", data={"csrf_token": token})
    assert start.status_code == 200
    secret = SECRET_RE.search(start.text).group(1).replace(" ", "")  # type: ignore[union-attr]
    bad = admin_client.post(
        "/admin/settings/mfa/confirm", data={"csrf_token": token, "code": "abcdef"}
    )
    assert bad.status_code == 400
    ok = admin_client.post(
        "/admin/settings/mfa/confirm", data={"csrf_token": token, "code": totp.totp(secret)}
    )
    assert ok.status_code == 200
    block = ok.text.split('<code id="codes">', 1)[1].split("</code>", 1)[0]
    codes = re.findall(r"\b[a-z2-9]{5}-[a-z2-9]{5}\b", block)
    assert len(codes) == 10
    settings = admin_client.get("/admin/settings").text
    assert secret not in settings
    assert codes[0] not in settings
    assert "Enrolled" in settings
    wrong = admin_client.post(
        "/admin/settings/mfa/disable",
        data={"csrf_token": token, "current": "nope"},
        follow_redirects=False,
    )
    assert wrong.status_code == 303
    assert AdminMfaStore(app_ctx.paths).get(ADMIN) is not None
    admin_client.post(
        "/admin/settings/mfa/disable", data={"csrf_token": token, "current": PASSWORD}
    )
    assert AdminMfaStore(app_ctx.paths).get(ADMIN) is None
    text = all_text(web_state)
    assert secret not in text
    assert all(c not in text for c in codes)
    assert PASSWORD not in text
    actions = [e["action"] for e in audit_lines(web_state)]
    assert "admin.mfa-enroll" in actions
    assert "admin.mfa-disable" in actions


def test_settings_routes_require_csrf(admin_client: TestClient) -> None:
    assert admin_client.post("/admin/settings/mfa/start", data={}).status_code == 403
    assert admin_client.post("/admin/settings/mfa/reset/other", data={}).status_code == 403


def test_required_policy_forbids_disabling(
    admin_client: TestClient, web_state: WebState, app_ctx: AppContext
) -> None:
    enroll_store(app_ctx)
    web_state.settings = web_state.settings.model_copy(update={"admin_mfa": "required"})
    token = page_csrf(admin_client)
    admin_client.post(
        "/admin/settings/mfa/disable", data={"csrf_token": token, "current": PASSWORD}
    )
    assert AdminMfaStore(app_ctx.paths).get(ADMIN) is not None


def test_another_admin_resets_a_lost_device(
    admin_client: TestClient, web_state: WebState, app_ctx: AppContext
) -> None:
    with app_ctx.transaction("t") as tx:
        AdminStore(app_ctx.paths).set_password(tx, "ops", "another long passphrase")
    enroll_store(app_ctx, "ops")
    token = page_csrf(admin_client)
    confirm = admin_client.post("/admin/settings/mfa/reset/ops", data={"csrf_token": token})
    assert confirm.status_code == 200
    assert "Confirm" in confirm.text
    assert AdminMfaStore(app_ctx.paths).get("ops") is not None
    done = admin_client.post(
        "/admin/settings/mfa/reset/ops",
        data={"csrf_token": token, "confirmed": "1"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert AdminMfaStore(app_ctx.paths).get("ops") is None
    assert any(
        e["action"] == "admin.mfa-reset" and e["target"] == "ops" for e in audit_lines(web_state)
    )
    own = admin_client.post(
        "/admin/settings/mfa/reset/admin", data={"csrf_token": token, "confirmed": "1"}
    )
    assert own.status_code == 400
    unknown = admin_client.post(
        "/admin/settings/mfa/reset/ghost", data={"csrf_token": token, "confirmed": "1"}
    )
    assert unknown.status_code == 404


def test_status_api(admin_client: TestClient, app_ctx: AppContext) -> None:
    enroll_store(app_ctx)
    data = admin_client.get("/admin/api/admin-mfa").json()
    assert data == {"policy": "optional", "enrolled": {ADMIN: True}}
