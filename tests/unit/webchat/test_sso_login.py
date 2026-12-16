"""Chat service single sign-on: browser flow with a fake IdP, local login policy, MFA,
logout (RP-initiated and back-channel), re-authentication, audit hygiene."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core import totp
from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import ChatSettings, SsoSettings
from local_ai_infra.webchat.app import ChatState
from local_ai_infra.webchat.auth import COOKIE_NAME
from local_ai_infra.webchat.frontends.base import EMAIL_HEADER, USER_HEADER
from local_ai_infra.webchat.sso import SsoService
from local_ai_infra.webchat.sso_config import sso_settings_file
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.webchat.chatkit import (
    PASSWORD,
    add_user,
    client_for,
    csrf_of,
    login,
    make_state,
)
from tests.unit.webchat.fake_idp import FakeIdp, sso_config, write_client_secret

REFRESH_RE = re.compile(r'http-equiv="refresh" content="0;url=([^"]+)"')


def build(
    app_ctx: AppContext, idp: FakeIdp, *, chat: ChatSettings | None = None, **sso: Any
) -> ChatState:
    write_client_secret(app_ctx.paths.root)
    state = make_state(app_ctx, chat=chat)
    state.sso = SsoService(
        app_ctx.paths, SsoSettings.model_validate(sso_config(**sso)), transport=idp.transport()
    )
    return state


@pytest.fixture
def idp() -> FakeIdp:
    fake = FakeIdp()
    fake.add_user("ada")
    return fake


@pytest.fixture
def groups(app_ctx: AppContext) -> None:
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).create_group(tx, "chat-users")


@pytest.fixture
def state(app_ctx: AppContext, idp: FakeIdp, groups: None) -> ChatState:
    add_user(app_ctx, "alice")  # a local account next to the SSO ones
    return build(app_ctx, idp)


@pytest.fixture
def client(state: ChatState) -> Iterator[TestClient]:
    with client_for(state) as test_client:
        yield test_client


def sso_login(client: TestClient, idp: FakeIdp, username: str = "ada", next_path: str = "/") -> Any:
    start = client.get("/_auth/sso/start", params={"next": next_path})
    assert start.status_code == 303, start.text
    callback = idp.authorize(start.headers["location"], username)
    return client.get(callback.split("chat.example.org", 1)[1])


def audit_text(app_ctx: AppContext) -> str:
    path = app_ctx.paths.logs / "chat-audit.log"
    return path.read_text() if path.exists() else ""


# -- login page --------------------------------------------------------------------------------
def test_sso_disabled_by_default(app_ctx: AppContext, idp: FakeIdp) -> None:
    add_user(app_ctx)
    state = make_state(app_ctx)
    state.sso = SsoService(app_ctx.paths, transport=idp.transport())
    with client_for(state) as client:
        page = client.get("/_auth/login")
        assert "Sign in with" not in page.text
        assert 'name="password"' in page.text
        assert client.get("/_auth/sso/start").status_code == 404
        assert login(client).status_code == 303


def test_login_page_offers_both(client: TestClient) -> None:
    page = client.get("/_auth/login", params={"next": "/c/abc"})
    assert "Sign in with Acme SSO" in page.text
    assert "/_auth/sso/start?next=/c/abc" in page.text.replace("%2F", "/")
    assert 'name="password"' in page.text


def test_local_login_still_works_with_sso_enabled(client: TestClient) -> None:
    response = login(client)
    assert response.status_code == 303
    assert client.get("/_auth/verify").headers[USER_HEADER] == "alice"


# -- full flow -----------------------------------------------------------------------------------
def test_full_flow_jit_provisioning(client: TestClient, idp: FakeIdp, app_ctx: AppContext) -> None:
    start = client.get("/_auth/sso/start", params={"next": "/c/0123456789abcdef01234567"})
    location = start.headers["location"]
    query = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
    assert location.startswith(idp.proto + "/auth?")
    assert query["redirect_uri"] == "https://chat.example.org/_auth/sso/callback"
    assert query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 40
    cookie = start.headers["set-cookie"]
    assert cookie.startswith("__Host-lai_sso=")
    for attribute in ("HttpOnly", "Path=/", "SameSite=lax", "Secure"):
        assert attribute in cookie
    callback = client.get(idp.authorize(location).split("chat.example.org", 1)[1])
    assert callback.status_code == 200, callback.text
    assert REFRESH_RE.search(callback.text).group(1) == "/c/0123456789abcdef01234567"  # type: ignore[union-attr]
    assert "SameSite=strict" in callback.headers["set-cookie"]
    verify = client.get("/_auth/verify")
    assert verify.status_code == 200
    assert verify.headers[USER_HEADER] == "ada"
    assert verify.headers[EMAIL_HEADER] == "ada@corp.example"
    user = ChatUserStore(app_ctx.paths).get("ada")
    assert user is not None
    assert user.is_sso
    assert user.groups == ["chat-users"]
    assert user.external_id == f"{idp.issuer}#0000-ada"
    text = audit_text(app_ctx)
    assert '"chat.sso.login"' in text
    assert '"provisioning": "created"' in text


def test_password_login_refused_for_sso_user(client: TestClient, idp: FakeIdp) -> None:
    sso_login(client, idp)
    client.cookies.clear()
    assert login(client, "ada", PASSWORD).status_code == 401
    assert login(client, "ada@corp.example", "").status_code in (401, 429)


def test_state_replay_and_binding(client: TestClient, idp: FakeIdp) -> None:
    start = client.get("/_auth/sso/start")
    path = idp.authorize(start.headers["location"]).split("chat.example.org", 1)[1]
    assert client.get(path).status_code == 200
    replay = client.get(path)
    assert replay.status_code == 400
    assert "expired or was already used" in replay.text
    # Another browser (no pre-login cookie) cannot complete someone else's sign-in.
    start = client.get("/_auth/sso/start")
    path = idp.authorize(start.headers["location"]).split("chat.example.org", 1)[1]
    client.cookies.delete("__Host-lai_sso")
    assert client.get(path).status_code == 400


def test_idp_error_and_missing_code(client: TestClient, idp: FakeIdp, app_ctx: AppContext) -> None:
    start = client.get("/_auth/sso/start")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    denied = client.get("/_auth/sso/callback", params={"state": state, "error": "access_denied"})
    assert denied.status_code == 403
    assert '"reason": "idp-access_denied"' in audit_text(app_ctx)


def test_unverified_email_refused(client: TestClient, idp: FakeIdp, app_ctx: AppContext) -> None:
    idp.users["0000-ada"].email_verified = False
    response = sso_login(client, idp)
    assert response.status_code == 403
    assert "not verified" in response.text
    assert ChatUserStore(app_ctx.paths).get("ada") is None


def test_unmapped_user_refused(client: TestClient, idp: FakeIdp, app_ctx: AppContext) -> None:
    idp.users["0000-ada"].groups = ["/visitors"]
    assert sso_login(client, idp).status_code == 403
    assert '"reason": "unmapped"' in audit_text(app_ctx)


def test_existing_local_account_conflict(
    client: TestClient, idp: FakeIdp, app_ctx: AppContext
) -> None:
    idp.add_user("alice2", email="alice@example.org", sub="0000-alice")
    response = sso_login(client, idp, "alice2")
    assert response.status_code == 403
    assert "Ask an administrator to link it" in response.text
    assert '"reason": "email-local"' in audit_text(app_ctx)
    alice = ChatUserStore(app_ctx.paths).get("alice")
    assert alice is not None
    assert not alice.is_sso


def test_link_existing_by_email_option(app_ctx: AppContext, idp: FakeIdp, groups: None) -> None:
    add_user(app_ctx, "alice")
    idp.add_user("alice2", email="alice@example.org", sub="0000-alice")
    with client_for(build(app_ctx, idp, link_existing_by_email=True)) as client:
        assert sso_login(client, idp, "alice2").status_code == 200
        assert client.get("/_auth/verify").headers[USER_HEADER] == "alice"


def test_locally_disabled_sso_user_refused(
    client: TestClient, idp: FakeIdp, app_ctx: AppContext
) -> None:
    sso_login(client, idp)
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).update(tx, "ada", disabled=True)
    assert client.get("/_auth/verify").status_code == 401  # session ended at once
    client.cookies.clear()
    assert sso_login(client, idp).status_code == 403


def test_callback_failures_are_throttled(client: TestClient) -> None:
    for _ in range(3):
        assert client.get("/_auth/sso/callback", params={"state": "x"}).status_code == 400
    locked = client.get("/_auth/sso/callback", params={"state": "x"})
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers


def test_no_token_or_code_in_audit_or_page(
    client: TestClient, idp: FakeIdp, app_ctx: AppContext
) -> None:
    start = client.get("/_auth/sso/start")
    callback = idp.authorize(start.headers["location"])
    code = parse_qs(urlsplit(callback).query)["code"][0]
    page = client.get(callback.split("chat.example.org", 1)[1])
    text = audit_text(app_ctx)
    assert code not in text
    assert code not in page.text
    assert "eyJ" not in text
    assert "eyJ" not in page.text
    assert "client-secret-value" not in text


# -- local login policy --------------------------------------------------------------------------
def test_local_login_disabled_except_break_glass(
    app_ctx: AppContext, idp: FakeIdp, groups: None
) -> None:
    add_user(app_ctx, "alice")
    add_user(app_ctx, "root-admin")
    state = build(app_ctx, idp, allow_local_login=False, break_glass_users=["root-admin"])
    with client_for(state) as client:
        page = client.get("/_auth/login")
        assert 'name="password"' not in page.text
        assert "/_auth/login?local=1" in page.text
        assert 'name="password"' in client.get("/_auth/login?local=1").text
        refused = login(client, "alice")
        assert refused.status_code == 401
        assert "Invalid user name or password" in refused.text
        assert '"result": "local-login-disabled"' in audit_text(app_ctx)
        client.cookies.clear()
        assert login(client, "root-admin@example.org").status_code == 303


# -- MFA -----------------------------------------------------------------------------------------
@pytest.fixture
def mfa_group(app_ctx: AppContext) -> None:
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).update_group(tx, "chat-users", mfa_required=True)


def test_idp_mfa_skips_local_totp(client: TestClient, idp: FakeIdp, mfa_group: None) -> None:
    idp.users["0000-ada"].amr = ["pwd", "otp"]
    page = sso_login(client, idp)
    assert REFRESH_RE.search(page.text).group(1) == "/"  # type: ignore[union-attr]
    assert client.get("/_auth/verify").status_code == 200


def test_no_idp_mfa_falls_back_to_local(
    client: TestClient, idp: FakeIdp, mfa_group: None, app_ctx: AppContext
) -> None:
    page = sso_login(client, idp)
    assert REFRESH_RE.search(page.text).group(1).startswith("/_auth/mfa/enroll")  # type: ignore[union-attr]
    assert client.get("/_auth/verify").status_code == 401
    enroll = client.get("/_auth/mfa/enroll")
    secret = re.search(r'id="totp-secret">([A-Z2-7 ]+)<', enroll.text).group(1).replace(" ", "")  # type: ignore[union-attr]
    done = client.post(
        "/_auth/mfa/enroll", data={"csrf_token": csrf_of(enroll.text), "code": totp.totp(secret)}
    )
    assert done.status_code == 200
    assert client.get("/_auth/verify").status_code == 200
    # Next sign-in: the enrolled factor is asked once, after the IdP.
    client.cookies.clear()
    page = sso_login(client, idp)
    assert REFRESH_RE.search(page.text).group(1).startswith("/_auth/mfa")  # type: ignore[union-attr]


def test_local_mode_asks_totp_even_after_idp_mfa(
    app_ctx: AppContext, idp: FakeIdp, groups: None, mfa_group: None
) -> None:
    idp.users["0000-ada"].amr = ["otp"]
    with client_for(build(app_ctx, idp, mfa="local")) as client:
        page = sso_login(client, idp)
        assert "/_auth/mfa/enroll" in REFRESH_RE.search(page.text).group(1)  # type: ignore[union-attr]


# -- logout ---------------------------------------------------------------------------------------
def test_rp_initiated_logout(client: TestClient, idp: FakeIdp, app_ctx: AppContext) -> None:
    sso_login(client, idp)
    page = client.get("/_auth/account")
    out = client.post("/_auth/logout", data={"csrf_token": csrf_of(page.text)})
    assert out.status_code == 200
    target = REFRESH_RE.search(out.text).group(1)  # type: ignore[union-attr]
    assert target.startswith("/_auth/sso/logout?h=")
    assert "eyJ" not in out.text
    assert client.get("/_auth/verify").status_code == 401
    redirect = client.get(target.replace("&amp;", "&"))
    assert redirect.status_code == 303
    query = parse_qs(urlsplit(redirect.headers["location"]).query)
    assert redirect.headers["location"].startswith(idp.proto + "/logout?")
    assert query["post_logout_redirect_uri"] == ["https://chat.example.org/_auth/login"]
    assert query["id_token_hint"][0].startswith("eyJ")
    assert client.get(target).headers["location"] == "/_auth/login"  # single use


def test_local_logout_without_rp_initiated(app_ctx: AppContext, idp: FakeIdp, groups: None) -> None:
    state = build(app_ctx, idp, logout={"rp_initiated": False})
    with client_for(state) as client:
        sso_login(client, idp)
        session = state.sessions.get(client.cookies.get(COOKIE_NAME))
        assert session is not None
        assert session.id_token is None
        page = client.get("/_auth/account")
        out = client.post("/_auth/logout", data={"csrf_token": csrf_of(page.text)})
        assert out.status_code == 303
        assert out.headers["location"] == "/_auth/login"


def test_backchannel_logout(
    client: TestClient, idp: FakeIdp, state: ChatState, app_ctx: AppContext
) -> None:
    sso_login(client, idp)
    session = state.sessions.get(client.cookies.get(COOKIE_NAME))
    assert session is not None
    assert session.sso_sid == "sid-1"
    other = TestClient(client.app, base_url="https://testserver", follow_redirects=False)
    sso_login(other, idp)  # second browser, IdP session sid-2
    token = idp.logout_token(sid="sid-1", sub="0000-ada")
    response = other.post("/_auth/sso/backchannel-logout", data={"logout_token": token})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert client.get("/_auth/verify").status_code == 401
    assert other.get("/_auth/verify").status_code == 200  # other IdP session untouched
    replay = other.post("/_auth/sso/backchannel-logout", data={"logout_token": token})
    assert replay.status_code == 400
    by_sub = idp.logout_token(sub="0000-ada")
    assert (
        other.post("/_auth/sso/backchannel-logout", data={"logout_token": by_sub}).status_code
        == 200
    )
    assert other.get("/_auth/verify").status_code == 401
    assert '"sessions_ended": 1' in audit_text(app_ctx)


def test_backchannel_logout_refusals(client: TestClient, idp: FakeIdp) -> None:
    assert client.post("/_auth/sso/backchannel-logout").status_code == 400
    bad = idp.logout_token(sid="s", nonce="n")
    assert (
        client.post("/_auth/sso/backchannel-logout", data={"logout_token": bad}).status_code == 400
    )
    assert (
        client.post("/_auth/sso/backchannel-logout", data={"logout_token": "x.y.z"}).status_code
        == 400
    )


def test_backchannel_disabled(app_ctx: AppContext, idp: FakeIdp, groups: None) -> None:
    with client_for(build(app_ctx, idp, logout={"backchannel": False})) as client:
        token = idp.logout_token(sid="s")
        assert (
            client.post("/_auth/sso/backchannel-logout", data={"logout_token": token}).status_code
            == 404
        )


# -- account page, re-authentication, admin unlink ----------------------------------------------
def test_sso_account_page_and_reauth(client: TestClient, idp: FakeIdp, state: ChatState) -> None:
    sso_login(client, idp)
    page = client.get("/_auth/account")
    assert "single sign-on" in page.text
    assert "/_auth/password" not in page.text
    assert client.get("/_auth/password").headers["location"] == "/_auth/account"
    created = client.post(
        "/_auth/account/tokens",
        data={"csrf_token": csrf_of(page.text), "label": "laptop", "days": "7"},
    )
    assert created.status_code == 200
    assert "lai_" in created.text
    session = state.sessions.get(client.cookies.get(COOKIE_NAME))
    assert session is not None
    session.auth_time = time.time() - 3600  # sign-in too old for a sensitive action
    stale = client.post(
        "/_auth/account/tokens",
        data={"csrf_token": csrf_of(page.text), "label": "ide", "days": "7"},
    )
    assert stale.status_code == 400
    assert "sign in again with single sign-on" in stale.text
    assert "reauth=1" in client.get("/_auth/account").text


def test_reauth_flow_sends_prompt_login(client: TestClient, idp: FakeIdp) -> None:
    sso_login(client, idp)
    start = client.get("/_auth/sso/start", params={"reauth": "1", "next": "/_auth/account"})
    query = parse_qs(urlsplit(start.headers["location"]).query)
    assert query["prompt"] == ["login"]
    assert query["max_age"] == ["0"]
    page = client.get(idp.authorize(start.headers["location"]).split("chat.example.org", 1)[1])
    assert REFRESH_RE.search(page.text).group(1) == "/_auth/account"  # type: ignore[union-attr]


def test_admin_unlink_ends_sso_session(
    client: TestClient, idp: FakeIdp, app_ctx: AppContext
) -> None:
    sso_login(client, idp)
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).sso_unlink(tx, "ada")
    assert client.get("/_auth/verify").status_code == 401


def test_admin_link_ends_local_session(client: TestClient, app_ctx: AppContext) -> None:
    login(client)
    assert client.get("/_auth/verify").status_code == 200
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).sso_link(
            tx, "alice", "https://idp.example.org/realms/acme", "0000-alice"
        )
    assert client.get("/_auth/verify").status_code == 401


def test_settings_reloaded_from_sso_yaml(app_ctx: AppContext, idp: FakeIdp, groups: None) -> None:
    write_client_secret(app_ctx.paths.root)
    state = make_state(app_ctx)
    state.sso = SsoService(app_ctx.paths, transport=idp.transport())
    with client_for(state) as client:
        assert "Sign in with" not in client.get("/_auth/login").text
        path = sso_settings_file(app_ctx.paths)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "sso:\n  enabled: true\n  issuer: https://idp.example.org/realms/acme\n"
            "  client_id: local-ai-chat\n  display_name: Corp\n"
            "  base_url: https://chat.example.org\n"
            "  group_mapping: {staff: [chat-users]}\n"
        )
        assert "Sign in with Corp" in client.get("/_auth/login").text
        assert sso_login(client, idp).status_code == 200
        path.write_text("sso:\n  enabled: true\n")  # invalid: SSO off, local login unaffected
        client.cookies.clear()
        page = client.get("/_auth/login")
        assert "Sign in with" not in page.text
        assert 'name="password"' in page.text
        assert state.sso.error
        assert "issuer" in state.sso.error
