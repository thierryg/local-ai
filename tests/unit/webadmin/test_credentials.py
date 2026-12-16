"""Console credentials page and SMTP page: inventory, actions, secrets never displayed."""

from __future__ import annotations

import json
import stat
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.notify.settings import (
    SmtpSettings,
    load_alert_settings,
    load_smtp_settings,
    save_smtp_settings,
    smtp_password_file,
)
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.security_view import SecurityAdapter
from local_ai_infra.webadmin.stores import AdminStore, TokenStore
from local_ai_infra.webchat.gateway import ensure_gateway_token, gateway_token_file
from local_ai_infra.webchat.personal_tokens import create_personal_token
from local_ai_infra.webchat.users import ChatUserStore
from tests.conftest import FakeRunner
from tests.unit.webadmin import test_chat_users
from tests.unit.webadmin.conftest import ADMIN, audit_lines, login
from tests.unit.webadmin.test_chat_users import csrf, post

PASS2 = "second admin passphrase 9"
BOOT = "lai_bootstrap-secret-value-0123456789abcd"
HF = "hf_SECRETVALUE0123456789abcdefghij"
NVD = "nvd-0000-1111-2222-3333-SECRET"
SMTP = "smtp-password-SECRET-42"


@pytest.fixture(autouse=True)
def _fresh_csrf() -> None:
    test_chat_users._CSRF.clear()


@pytest.fixture
def secrets_on_disk(web_state: WebState) -> list[str]:
    """Every kind of credential, so the tests can check none of their values leak."""
    ctx = web_state.ctx
    etc = ctx.paths.etc
    (etc / "tokens").mkdir(parents=True, exist_ok=True)
    (etc / "tokens" / "api.token").write_text(BOOT + "\n")
    (etc / "tokens" / "hf_token").write_text(HF + "\n")
    (etc / "security").mkdir(parents=True, exist_ok=True)
    nvd = etc / "security" / "nvd-api-key"
    nvd.write_text(NVD + "\n")
    nvd.chmod(0o640)
    values = [BOOT, HF, NVD]
    with ctx.transaction("t") as tx:
        _, client_secret = TokenStore(ctx.paths).create(tx, "ci", "inference", "admin")
        ChatUserStore(ctx.paths).create(
            tx,
            "alice",
            "alice temporary pass 1",
            email="alice@example.org",
            first_name="Alice",
            last_name="Doe",
            actor="admin",
        )
    with ctx.transaction("t") as tx:
        _, personal = create_personal_token(
            tx, ctx.paths, ChatSettings(), "alice", "laptop", expires_days=5, actor="admin"
        )
        ensure_gateway_token(ctx, tx)
    values += [client_secret, personal, gateway_token_file(ctx.paths).read_text().strip()]
    values.append("alice temporary pass 1")
    return values


def assert_no_secret(text: str, values: list[str]) -> None:
    for value in values:
        assert value not in text


def test_inventory_never_shows_secret_values(
    admin_client: TestClient, web_state: WebState, secrets_on_disk: list[str]
) -> None:
    page = admin_client.get("/admin/credentials")
    assert page.status_code == 200
    html = page.text
    for expected in (
        "Console administrators",
        "alice",
        "laptop",
        "Chat gateway token",
        "Installer bootstrap token",
        "Hugging Face token",
        "NVD API key",
        "SMTP password",
        "TLS private keys",
        "/admin/certificates",
    ):
        assert expected in html
    assert_no_secret(html, secrets_on_disk)
    data = admin_client.get("/admin/api/credentials").json()
    raw = json.dumps(data)
    assert_no_secret(raw, secrets_on_disk)
    assert "digest" not in raw
    assert "password_hash" not in raw
    secrets = {s["id"]: s for s in data["secrets"]}
    assert secrets["hf-token"]["set"] is True
    assert secrets["nvd-api-key"]["mode"] == "0640"
    assert secrets["github-token"]["set"] is False
    assert secrets["grafana-admin"]["replaceable"] is False
    assert [t["client"] for t in data["client_tokens"]] == ["ci"]
    assert data["chat_users"][0]["tokens"][0]["label"] == "laptop"
    service = {s["id"]: s for s in data["service_tokens"]}
    assert service["gateway:chat-gateway"]["set"] is True
    assert service["bootstrap"]["accepted"] is True
    assert data["admin_mfa"] == {}


def test_replace_and_clear_secret_keeps_mode(
    admin_client: TestClient, web_state: WebState, secrets_on_disk: list[str]
) -> None:
    path = web_state.ctx.paths.etc / "security" / "nvd-api-key"
    resp = post(admin_client, "/admin/credentials/secrets/nvd-api-key", {"value": "new-nvd-key-1"})
    assert resp.status_code == 303
    assert path.read_text() == "new-nvd-key-1\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert "new-nvd-key-1" not in admin_client.get("/admin/credentials").text
    bad = post(admin_client, "/admin/credentials/secrets/nvd-api-key", {"value": "a\nb"})
    assert bad.status_code == 303
    assert path.read_text() == "new-nvd-key-1\n"
    confirm = post(admin_client, "/admin/credentials/secrets/nvd-api-key/clear")
    assert "Confirm" in confirm.text
    post(admin_client, "/admin/credentials/secrets/nvd-api-key/clear", {"confirmed": "1"})
    assert not path.exists()
    assert (
        post(admin_client, "/admin/credentials/secrets/grafana-admin", {"value": "x"}).status_code
        == 400
    )
    assert post(admin_client, "/admin/credentials/secrets/nope", {"value": "x"}).status_code == 404
    text = web_state.audit.path.read_text()
    assert "new-nvd-key-1" not in text
    assert_no_secret(text, secrets_on_disk)
    acts = [(e["action"], e["result"]) for e in audit_lines(web_state)]
    assert ("secret.replace", "ok") in acts
    assert ("secret.clear", "ok") in acts
    assert ("secret.replace", "failed") in acts


def test_admin_accounts(admin_client: TestClient, web_state: WebState) -> None:
    admins = AdminStore(web_state.ctx.paths)
    post(
        admin_client,
        "/admin/credentials/admins/create",
        {"username": "ops", "password": PASS2, "password_confirm": PASS2},
    )
    assert admins.authenticate("ops", PASS2)
    post(
        admin_client,
        "/admin/credentials/admins/create",
        {"username": "ops", "password": PASS2, "password_confirm": PASS2},
    )
    new = "third admin passphrase 7"
    post(
        admin_client,
        "/admin/credentials/admins/ops/password",
        {"password": new, "password_confirm": new},
    )
    assert admins.authenticate("ops", new)
    post(admin_client, "/admin/credentials/admins/ops/delete", {"confirmed": "1"})
    assert "ops" not in admins.load()
    # The last administrator can never be deleted.
    post(admin_client, f"/admin/credentials/admins/{ADMIN}/delete", {"confirmed": "1"})
    assert ADMIN in admins.load()
    acts = [(e["action"], e["result"]) for e in audit_lines(web_state)]
    assert ("admin.create", "ok") in acts
    assert ("admin.create", "failed") in acts
    assert ("admin.delete", "failed") in acts
    text = web_state.audit.path.read_text()
    assert PASS2 not in text
    assert new not in text


def test_self_delete_needs_confirmation_and_signs_out(
    admin_client: TestClient, web_state: WebState
) -> None:
    with web_state.ctx.transaction("t") as tx:
        AdminStore(web_state.ctx.paths).create(tx, "ops", PASS2)
    page = post(admin_client, f"/admin/credentials/admins/{ADMIN}/delete")
    assert "YOUR OWN" in page.text
    resp = post(admin_client, f"/admin/credentials/admins/{ADMIN}/delete", {"confirmed": "1"})
    assert resp.headers["location"] == "/admin/login"
    assert admin_client.get("/admin/", follow_redirects=False).status_code == 303
    assert login(admin_client, "ops", PASS2).status_code == 303


def test_rotate_bootstrap_token(
    admin_client: TestClient,
    web_state: WebState,
    secrets_on_disk: list[str],
    fake_runner: FakeRunner,
) -> None:
    path = web_state.ctx.paths.etc / "tokens" / "api.token"
    path.chmod(0o600)
    confirm = post(admin_client, "/admin/credentials/service/bootstrap/rotate")
    assert "runtimes" in confirm.text
    resp = post(admin_client, "/admin/credentials/service/bootstrap/rotate", {"confirmed": "1"})
    job_id = resp.headers["location"].rsplit("/", 1)[-1]
    job = web_state.jobs.wait(job_id, timeout=10)
    assert job is not None
    assert job.status == "succeeded", job
    assert job.to_dict()
    new = path.read_text().strip()
    assert new != BOOT
    assert new.startswith("lai_")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert ("systemctl", "restart", "local-ai-api.service") in fake_runner.calls
    assert new not in json.dumps(job.to_dict())
    assert new not in web_state.audit.path.read_text()
    assert post(admin_client, "/admin/credentials/service/nope/rotate").status_code == 404


def test_rotate_gateway_token(
    admin_client: TestClient, web_state: WebState, secrets_on_disk: list[str]
) -> None:
    path = gateway_token_file(web_state.ctx.paths)
    before = path.read_text()
    resp = post(
        admin_client, "/admin/credentials/service/gateway:chat-gateway/rotate", {"confirmed": "1"}
    )
    job = web_state.jobs.wait(resp.headers["location"].rsplit("/", 1)[-1], timeout=10)
    assert job is not None
    assert job.status == "succeeded", job
    assert job.to_dict()
    assert path.read_text() != before
    active = [
        r for r in TokenStore(web_state.ctx.paths).load() if r.scope == "chat-gateway" and r.active
    ]
    assert len(active) == 1


def test_api_actions_need_confirm(admin_client: TestClient) -> None:
    headers = {"X-CSRF-Token": csrf(admin_client)}
    no = admin_client.post("/admin/api/credentials/admins", json={"username": "x"}, headers=headers)
    assert no.status_code == 400
    ok = admin_client.post(
        "/admin/api/credentials/admins",
        headers=headers,
        json={"confirm": True, "username": "ops", "password": PASS2},
    )
    assert ok.status_code == 201
    weak = admin_client.post(
        "/admin/api/credentials/admins",
        headers=headers,
        json={"confirm": True, "username": "x2", "password": "short"},
    )
    assert weak.status_code == 400
    sec = admin_client.post(
        "/admin/api/credentials/secrets/hf-token",
        headers=headers,
        json={"confirm": True, "value": "hf_new"},
    )
    assert sec.status_code == 200
    assert "hf_new" not in sec.text
    assert sec.json()["set"] is True


# -- SMTP ---------------------------------------------------------------------------------------
def smtp_form(**extra: Any) -> dict[str, Any]:
    return {
        "enabled": "1",
        "host": "127.0.0.1",
        "port": "2525",
        "security": "none",
        "from_address": "ai@example.org",
        "from_name": "local-ai",
        "verify_tls": "1",
        "username": "mailer",
        "password": SMTP,
        **extra,
    }


def test_smtp_settings_password_write_only(admin_client: TestClient, web_state: WebState) -> None:
    etc = web_state.ctx.paths.etc
    assert post(admin_client, "/admin/smtp", smtp_form()).status_code == 303
    settings = load_smtp_settings(etc)
    assert settings.enabled
    assert settings.port == 2525
    assert settings.username == "mailer"
    assert smtp_password_file(etc).read_text().strip() == SMTP
    assert stat.S_IMODE(smtp_password_file(etc).stat().st_mode) == 0o600
    page = admin_client.get("/admin/smtp").text
    assert SMTP not in page
    assert "(set;" in page
    # Empty password keeps it; clear removes it.
    post(admin_client, "/admin/smtp", smtp_form(password=""))
    assert smtp_password_file(etc).exists()
    post(admin_client, "/admin/smtp", smtp_form(password="", clear_password="1"))  # noqa: S106
    assert not smtp_password_file(etc).exists()
    # security none to a remote host is refused, nothing saved.
    post(admin_client, "/admin/smtp", smtp_form(host="mail.example.org"))
    assert load_smtp_settings(etc).host == "127.0.0.1"
    assert "loopback" in admin_client.get("/admin/smtp").text
    assert SMTP not in web_state.audit.path.read_text()
    acts = [(e["action"], e["result"]) for e in audit_lines(web_state)]
    assert ("smtp.update", "ok") in acts
    assert ("smtp.update", "failed") in acts
    api = admin_client.get("/admin/api/smtp").json()
    assert api["password_set"] is False
    assert SMTP not in json.dumps(api)


def test_smtp_test_failure_is_reported(admin_client: TestClient, web_state: WebState) -> None:
    post(admin_client, "/admin/smtp/test", {"to": "ops@example.org"})
    page = admin_client.get("/admin/smtp").text
    assert "Test e-mail NOT sent" in page
    entry = [e for e in audit_lines(web_state) if e["action"] == "smtp.test"][-1]
    assert entry["result"] == "error"
    headers = {"X-CSRF-Token": csrf(admin_client)}
    api = admin_client.post(
        "/admin/api/smtp/test", headers=headers, json={"confirm": True, "to": "ops@example.org"}
    )
    assert api.status_code == 502


def test_front_end_gateways_and_secrets_are_listed_status_only(
    admin_client: TestClient, web_state: WebState
) -> None:
    ctx = web_state.ctx
    chat = ctx.paths.etc / "chat"
    values = {
        chat / "openwebui" / "secrets" / "webui-secret-key": "owui-secret-key-VALUE-1",
        chat / "librechat" / "secrets" / "jwt-secret": "jwt-secret-VALUE-2",
        chat / "librechat" / "secrets" / "mongodb-password": "mongo-VALUE-3",
        chat / "oidc" / "signing-key.pem": "-----BEGIN PRIVATE KEY-----VALUE-4",
    }
    for path, value in values.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n")
        path.chmod(0o600)
    with ctx.transaction("t") as tx:
        ensure_gateway_token(ctx, tx, client="chat-gateway-openwebui",
                             user_header="X-OpenWebUI-User-Email")  # fmt: skip
    gateway_secret = gateway_token_file(ctx.paths, "chat-gateway-openwebui").read_text().strip()
    page = admin_client.get("/admin/credentials").text
    data = admin_client.get("/admin/api/credentials").json()
    for text in (page, json.dumps(data)):
        assert_no_secret(text, [*values.values(), gateway_secret])
    front = {s["id"]: s for s in data["frontend_secrets"]}
    assert front["openwebui-secret-key"]["set"] is True
    assert front["librechat-jwt"]["set"] is True
    assert front["librechat-creds-key"]["set"] is False  # directory exists, file missing
    assert front["oidc-signing-key"]["mode"] == "0600"
    assert "local-ai chat setup" in front["librechat-mongodb"]["note"]
    assert "Chat front-end secrets" in page
    service = {s["id"]: s for s in data["service_tokens"]}
    owui = service["gateway:chat-gateway-openwebui"]
    assert owui["set"] is True
    assert owui["rotatable"] is False
    assert "local-ai chat setup" in owui["note"]
    refused = post(admin_client, "/admin/credentials/service/gateway:chat-gateway-openwebui/rotate",
                   {"confirmed": "1"})  # fmt: skip
    assert refused.status_code == 400
    unknown = post(admin_client, "/admin/credentials/service/gateway:evil/rotate")
    assert unknown.status_code == 404


# -- CVE alerts: settings, test, admin e-mail ---------------------------------------------------
def test_alert_settings_page_and_api(admin_client: TestClient, web_state: WebState) -> None:
    etc = web_state.ctx.paths.etc
    resp = post(admin_client, "/admin/smtp/alerts", {
        "recipients": "sec@example.org\nops@example.org", "cve_enabled": "on",
        "min_severity": "critical", "digest": "1", "max_per_day": "3",
    })  # fmt: skip
    assert resp.status_code == 303
    alerts = load_alert_settings(etc)
    assert alerts.recipients == ["sec@example.org", "ops@example.org"]
    assert alerts.cve.enabled is True
    assert alerts.cve.min_severity == "critical"
    assert alerts.cve.include_model_findings is False  # unchecked box
    post(admin_client, "/admin/smtp/alerts", {"recipients": "not an address"})
    assert load_alert_settings(etc).recipients == ["sec@example.org", "ops@example.org"]
    acts = [(e["action"], e["result"]) for e in audit_lines(web_state)]
    assert ("smtp.alerts-update", "ok") in acts
    assert ("smtp.alerts-update", "failed") in acts
    page = admin_client.get("/admin/smtp").text
    assert "Security alerts (CVE e-mails)" in page
    assert "ops@example.org" in page
    headers = {"X-CSRF-Token": csrf(admin_client)}
    body = {"confirm": True, "cve": {"enabled": None, "max_per_day": 9}}
    api = admin_client.post("/admin/api/smtp/alerts", headers=headers, json=body)
    assert api.status_code == 200, api.text
    assert api.json()["alerts"]["cve"] == {
        "enabled": None, "min_severity": "critical", "digest": True, "max_per_day": 9,
        "include_model_findings": False,
    }  # fmt: skip
    # SMTP not configured: the test alert reports the failure, never silently.
    post(admin_client, "/admin/smtp/test-cve", {"back": "/admin/security"})
    assert "Test CVE alert NOT sent" in admin_client.get("/admin/smtp").text
    failed = admin_client.post("/admin/api/smtp/test-cve", headers=headers, json={"confirm": True})
    assert failed.status_code == 502


def test_admin_alert_e_mail(admin_client: TestClient, web_state: WebState) -> None:
    admins = AdminStore(web_state.ctx.paths)
    resp = post(admin_client, f"/admin/credentials/admins/{ADMIN}/email",
                {"email": "me@example.org", "back": "/admin/settings"})  # fmt: skip
    assert resp.headers["location"] == "/admin/settings"
    assert admins.load()[ADMIN].email == "me@example.org"
    assert 'value="me@example.org"' in admin_client.get("/admin/settings").text
    assert "me@example.org" in admin_client.get("/admin/credentials").text
    post(admin_client, f"/admin/credentials/admins/{ADMIN}/email", {"email": "bad"})
    assert admins.load()[ADMIN].email == "me@example.org"
    post(admin_client, f"/admin/credentials/admins/{ADMIN}/email", {"email": ""})
    assert admins.load()[ADMIN].email == ""
    acts = [(e["action"], e["result"]) for e in audit_lines(web_state)]
    assert ("admin.email", "ok") in acts
    assert ("admin.email", "failed") in acts
    # The security page warns when alerts are on but nobody receives them.
    web_state.services.security = SecurityAdapter(web_state.ctx)
    with web_state.ctx.transaction("t") as tx:
        smtp = SmtpSettings(
            enabled=True, host="127.0.0.1", security="none", from_address="ai@example.org"
        )
        save_smtp_settings(tx, web_state.ctx.paths.etc, smtp)
    page = admin_client.get("/admin/security").text
    assert "nobody receives them" in page
    assert "CVE alert e-mails" in page
