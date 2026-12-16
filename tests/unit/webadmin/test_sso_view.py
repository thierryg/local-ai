"""Console page "Identity provider (SSO)", its JSON API, link/unlink and the credentials list."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.navigation import SIDEBAR
from local_ai_infra.webchat.sso_config import load_sso_settings, sso_settings_file
from local_ai_infra.webchat.users import ChatUserStore, ExternalProfile
from tests.unit.webadmin.conftest import audit_lines, page_csrf
from tests.unit.webchat.fake_idp import (
    CLIENT_SECRET,
    ISSUER,
    SYNC_ID,
    SYNC_SECRET,
    FakeIdp,
    write_client_secret,
)

FORM = {
    "enabled": "1",
    "issuer": ISSUER,
    "client_id": "local-ai-chat",
    "client_auth": "client_secret_basic",
    "display_name": "Acme SSO",
    "client_secret_file": "/etc/local-ai/secrets/chat-sso-client-secret",
    "scopes": "openid email profile",
    "username_claim": "preferred_username",
    "email_claim": "email",
    "given_name_claim": "given_name",
    "family_name_claim": "family_name",
    "groups_claim": "groups",
    "roles_claim": "",
    "require_email_verified": "1",
    "group_mapping": "staff = chat-users\n# comment\n",
    "default_groups": "",
    "allow_local_login": "1",
    "break_glass_users": "",
    "mfa": "idp-or-local",
    "required_acr": "",
    "mfa_amr": "mfa otp hwk",
    "provisioning": "jit",
    "sync.adapter": "none",
    "logout.rp_initiated": "1",
    "logout.backchannel": "1",
    "base_url": "https://chat.example.org",
}


@pytest.fixture
def idp(web_state: WebState) -> FakeIdp:
    fake = FakeIdp()
    fake.add_user("ada")
    web_state.sso_transport = fake.transport()  # type: ignore[attr-defined]
    return fake


def save(client: TestClient, **extra: str) -> Any:
    data = {**FORM, **extra, "csrf_token": page_csrf(client, "/admin/sso")}
    return client.post("/admin/sso", data=data, follow_redirects=False)


def test_page_and_navigation(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/sso")
    assert page.status_code == 200
    assert "Identity provider (SSO)" in page.text
    assert "Disabled" in page.text
    entry = next(i for i in SIDEBAR.items() if i.key == "sso")
    assert entry.section == "access"


def test_save_settings_and_write_only_secret(
    admin_client: TestClient, app_ctx: AppContext, web_state: WebState
) -> None:
    response = save(admin_client, client_secret=CLIENT_SECRET)
    assert response.status_code == 303
    settings = load_sso_settings(app_ctx.paths)
    assert settings.enabled
    assert settings.group_mapping == {"staff": ("chat-users",)}
    secret = app_ctx.paths.etc / "secrets" / "chat-sso-client-secret"
    assert secret.read_text().strip() == CLIENT_SECRET
    assert oct(secret.stat().st_mode & 0o777) == "0o600"
    assert CLIENT_SECRET not in sso_settings_file(app_ctx.paths).read_text()
    page = admin_client.get("/admin/sso")
    assert CLIENT_SECRET not in page.text
    assert "https://chat.example.org/_auth/sso/callback" in page.text
    entry = next(e for e in audit_lines(web_state) if e["action"] == "sso.update")
    assert entry["details"]["client_credential"] == "replaced"
    assert "enabled" in entry["details"]["changed"]
    assert CLIENT_SECRET not in json.dumps(audit_lines(web_state))
    # Keep, then clear.
    save(admin_client)
    assert secret.exists()
    save(admin_client, clear_client_secret="1")  # noqa: S106 - a checkbox
    assert not secret.exists()


def test_invalid_settings_rejected(admin_client: TestClient, app_ctx: AppContext) -> None:
    save(admin_client, issuer="http://idp.example.org/realms/acme")
    assert not sso_settings_file(app_ctx.paths).exists()
    assert "https" in admin_client.get("/admin/sso").text
    save(admin_client, group_mapping="staff = Not-Valid")
    assert not sso_settings_file(app_ctx.paths).exists()


def test_discovery_test_button(admin_client: TestClient, idp: FakeIdp) -> None:
    save(admin_client, client_secret=CLIENT_SECRET)
    page = admin_client.post(
        "/admin/sso/test", data={"csrf_token": page_csrf(admin_client, "/admin/sso")}
    )
    assert page.status_code == 200
    assert "Discovery and keys fetched" in page.text
    assert idp.proto + "/token" in page.text
    assert "rsa-1" in page.text
    idp.discovery_extra = {"issuer": "https://evil.example.org"}
    page = admin_client.post(
        "/admin/sso/test", data={"csrf_token": page_csrf(admin_client, "/admin/sso")}
    )
    assert "discovery-issuer-mismatch" in page.text


def test_preview_mapping(admin_client: TestClient, web_state: WebState) -> None:
    save(admin_client)
    sample = json.dumps(
        {
            "sub": "s",
            "preferred_username": "Ada.L",
            "email": "ada@corp.example",
            "email_verified": True,
            "groups": ["/staff"],
        }
    )
    page = admin_client.post(
        "/admin/sso/preview",
        data={"csrf_token": page_csrf(admin_client, "/admin/sso"), "sample": sample},
    )
    assert "This user may sign in" in page.text
    assert "ada.l" in page.text
    assert "missing locally: chat-users" in page.text
    assert "ada@corp.example" not in json.dumps(audit_lines(web_state))  # never logged
    refused = admin_client.post(
        "/admin/sso/preview",
        data={
            "csrf_token": page_csrf(admin_client, "/admin/sso"),
            "sample": json.dumps({"sub": "s", "email": "x@corp.example"}),
        },
    )
    assert "email-not-verified" in refused.text


def test_json_api(admin_client: TestClient, idp: FakeIdp, app_ctx: AppContext) -> None:
    csrf = page_csrf(admin_client, "/admin/sso")
    headers = {"X-CSRF-Token": csrf}
    body = {
        "confirm": True,
        "enabled": True,
        "issuer": ISSUER,
        "client_id": "local-ai-chat",
        "group_mapping": {"staff": ["chat-users"]},
        "client_secret": CLIENT_SECRET,
        "logout": {"backchannel": False},
    }
    response = admin_client.post("/admin/api/sso", json=body, headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["settings"]["enabled"]
    assert data["client_secret"]["set"]
    assert data["settings"]["logout"] == {"rp_initiated": True, "backchannel": False}
    assert CLIENT_SECRET not in response.text
    assert (
        admin_client.post("/admin/api/sso", json={"enabled": True}, headers=headers).status_code
        == 400
    )
    bad = admin_client.post("/admin/api/sso", json={"confirm": True, "nope": 1}, headers=headers)
    assert bad.status_code == 400
    tested = admin_client.post("/admin/api/sso/test", json={}, headers=headers).json()
    assert tested["ok"]
    assert tested["issuer"] == ISSUER
    preview = admin_client.post(
        "/admin/api/sso/preview",
        headers=headers,
        json={
            "claims": {
                "sub": "s",
                "email": "a@corp.example",
                "email_verified": True,
                "groups": ["staff"],
                "preferred_username": "a",
            }
        },
    ).json()
    assert preview["groups"] == ["chat-users"]
    assert preview["refused"] is None


def test_sync_now(
    admin_client: TestClient, idp: FakeIdp, app_ctx: AppContext, web_state: WebState
) -> None:
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        store.sso_upsert(
            tx, ExternalProfile(ISSUER, "0000-ada", "ada", "ada@corp.example", "Ada", "L", (), ())
        )
    save(
        admin_client,
        client_secret=CLIENT_SECRET,
        provisioning="jit+pull",
        **{"sync.adapter": "keycloak", "sync.client_id": SYNC_ID},
    )
    write_client_secret(app_ctx.paths.root, SYNC_SECRET, "chat-sso-sync-secret")
    idp.users["0000-ada"].enabled = False
    response = admin_client.post(
        "/admin/sso/sync",
        data={"csrf_token": page_csrf(admin_client, "/admin/sso")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    user = store.get("ada")
    assert user is not None
    assert user.disabled
    page = admin_client.get("/admin/sso")
    assert "Synchronization done" in page.text
    assert "disabled" in page.text
    actions = [e["action"] for e in audit_lines(web_state)]
    assert "chat.sso.sync.disabled" in actions


def test_link_unlink_from_user_page(
    admin_client: TestClient, app_ctx: AppContext, web_state: WebState
) -> None:
    save(admin_client)
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).create(
            tx,
            "bob",
            "a long temporary passphrase",
            email="bob@example.org",
            first_name="Bob",
            last_name="B",
            actor="admin",
        )
    listing = admin_client.get("/admin/chat-users")
    assert '<th scope="col">Source</th>' in listing.text
    page = admin_client.get("/admin/chat-users/bob")
    assert "Link to SSO identity" in page.text
    csrf = page_csrf(admin_client, "/admin/chat-users/bob")
    confirm = admin_client.post(
        "/admin/chat-users/bob/sso/link", data={"csrf_token": csrf, "subject": "0000-bob"}
    )
    assert confirm.status_code == 200
    done = admin_client.post(
        "/admin/chat-users/bob/sso/link",
        follow_redirects=False,
        data={"csrf_token": csrf, "subject": "0000-bob", "confirmed": "1"},
    )
    assert done.status_code == 303
    user = ChatUserStore(app_ctx.paths).get("bob")
    assert user is not None
    assert user.external_id == f"{ISSUER}#0000-bob"
    page = admin_client.get("/admin/chat-users/bob")
    assert "Unlink from the IdP identity" in page.text
    assert "Reset the password" not in page.text
    assert "readonly" in page.text
    headers = {"X-CSRF-Token": csrf}
    api = admin_client.post(
        "/admin/api/chat-users/bob/sso/unlink", json={"confirm": True}, headers=headers
    )
    assert api.status_code == 200
    assert api.json()["user"]["source"] == "local"
    actions = [e["action"] for e in audit_lines(web_state)]
    assert "chat-user.sso-link" in actions
    assert "chat-user.sso-unlink" in actions


def test_password_actions_refused_for_sso_user(
    admin_client: TestClient, app_ctx: AppContext
) -> None:
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).sso_upsert(
            tx, ExternalProfile(ISSUER, "0000-ada", "ada", "ada@corp.example", "Ada", "L", (), ())
        )
    csrf = page_csrf(admin_client, "/admin/chat-users/ada")
    response = admin_client.post(
        "/admin/api/chat-users/ada/password",
        json={"confirm": True, "generate": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 400
    assert "single sign-on" in response.text


def test_credentials_page_lists_sso_secrets(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/credentials")
    assert "Chat SSO client secret" in page.text
    assert "Chat SSO sync secret" in page.text
