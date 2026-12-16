"""LibreChat front end: plan, install (OpenID client, secrets, YAML, units), rollback, verify,
uninstall, sync_user, with FakeRunner, a fake root and httpx.MockTransport."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path

import httpx
import pytest
import yaml

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError, ConfigError
from local_ai_infra.webchat import oidc
from local_ai_infra.webchat.frontends import get_frontend
from local_ai_infra.webchat.frontends import librechat as lc
from local_ai_infra.webchat.gateway import gateway_token_file
from local_ai_infra.webchat.users import ChatUserStore
from tests.conftest import FakeRunner

PODMAN = "/usr/bin/podman"
CADDY_ROOT = "var/lib/local-ai-caddy/caddy/pki/authorities/local/root.crt"


def env_of(root: Path, name: str = lc.ENV_FILE) -> dict[str, str]:
    text = (root / name.lstrip("/")).read_text()
    return dict(line.split("=", 1) for line in text.splitlines() if not line.startswith("#"))


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def podman(fake_runner: FakeRunner, fake_root: Path) -> FakeRunner:
    fake_runner.available = {"podman"}
    root_crt = fake_root / CADDY_ROOT
    root_crt.parent.mkdir(parents=True)
    root_crt.write_text("-----BEGIN CERTIFICATE-----\nfake\n-----END CERTIFICATE-----\n")
    return fake_runner


def write_config(root: Path, text: str) -> None:
    path = root / "etc" / "local-ai" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def install(ctx: AppContext) -> None:
    frontend = lc.LibreChatFrontend()
    plan = frontend.plan(ctx)
    with ctx.transaction("install") as tx:
        frontend.install(ctx, tx, plan)


# -- plan ------------------------------------------------------------------------------------
def test_registered_and_planned(app_ctx: AppContext, podman: FakeRunner) -> None:
    assert get_frontend("librechat") is lc.FRONTEND
    plan = lc.FRONTEND.plan(app_ctx)
    assert plan.units == [lc.MONGO_UNIT, lc.UNIT]
    assert [ref.split("@")[0] for ref in plan.images] == [
        "ghcr.io/librechat-ai/librechat",
        "docker.io/library/mongo",
    ]
    assert plan.data_dirs == ["/var/lib/local-ai/chat/librechat"]
    assert any("https://localhost/_auth/oidc" in s.detail for s in plan.steps)
    assert any("127.0.0.1:8093" in s.detail for s in plan.steps)


def test_mongo_port_collision(app_ctx: AppContext, podman: FakeRunner, fake_root: Path) -> None:
    write_config(fake_root, "chat:\n  frontend_port: 8080\n")  # 8081 = api_front
    with pytest.raises(ConfigError, match=r"api_front\.internal_port"):
        lc.FRONTEND.plan(app_ctx)


def test_add_host_only_for_names() -> None:
    assert lc.add_host_option("chat.example.org") == "--add-host chat.example.org:127.0.0.1"
    assert lc.add_host_option("192.0.2.7") == ""
    assert lc.add_host_option("2001:db8::1") == ""


# -- install -----------------------------------------------------------------------------------
def test_install_env_yaml_and_oidc(  # noqa: PLR0915 - one install, many facts
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    install(app_ctx)
    env = env_of(fake_root)
    assert mode(fake_root / lc.ENV_FILE.lstrip("/")) == 0o600
    assert mode(fake_root / lc.MONGO_ENV_FILE.lstrip("/")) == 0o600
    assert env["HOST"] == "127.0.0.1"
    assert env["PORT"] == "8092"
    assert env["DOMAIN_SERVER"] == env["DOMAIN_CLIENT"] == "https://localhost"
    assert env["OPENID_ISSUER"] == "https://localhost/_auth/oidc"
    for key in ("ALLOW_EMAIL_LOGIN", "ALLOW_REGISTRATION", "ALLOW_PASSWORD_RESET", "SEARCH"):
        assert env[key] == "false"
    assert env["OPENID_AUTO_REDIRECT"] == env["OPENID_USE_END_SESSION_ENDPOINT"] == "true"
    assert env["OPENID_SCOPE"] == "openid profile email"  # literal: no quotes in --env-file
    assert len(env["CREDS_KEY"]) == 64
    assert len(env["CREDS_IV"]) == 32
    assert env["REFRESH_TOKEN_EXPIRY"] == str(12 * 3600 * 1000)
    assert env["NODE_EXTRA_CA_CERTS"] == lc.CONTAINER_CA
    assert "/_auth/account" in env["CUSTOM_FOOTER"]
    mongo_password = env_of(fake_root, lc.MONGO_ENV_FILE)["MONGO_INITDB_ROOT_PASSWORD"]
    assert env["MONGO_URI"] == (
        f"mongodb://localai:{mongo_password}@127.0.0.1:8093/LibreChat?authSource=admin"
    )
    token = gateway_token_file(app_ctx.paths, lc.GATEWAY_CLIENT).read_text().strip()
    assert env["LOCAL_AI_GATEWAY_TOKEN"] == token

    config_text = (fake_root / lc.CONFIG_FILE.lstrip("/")).read_text()
    assert token not in config_text
    config = yaml.safe_load(config_text)
    endpoint = config["endpoints"]["custom"][0]
    assert endpoint["apiKey"] == "${LOCAL_AI_GATEWAY_TOKEN}"
    assert endpoint["baseURL"] == "http://127.0.0.1:8081/v1"
    assert endpoint["headers"] == {"X-Local-AI-User": "{{LIBRECHAT_USER_USERNAME}}"}
    assert endpoint["models"]["fetch"] is True
    assert config["registration"]["socialLogins"] == ["openid"]

    provider = json.loads(oidc.provider_file(app_ctx.paths).read_text())
    assert provider["issuer"] == "https://localhost/_auth/oidc"
    client = provider["clients"][0]
    assert client["redirect_uris"] == ["https://localhost/oauth/openid/callback"]
    assert (
        client["secret_sha256"] == hashlib.sha256(env["OPENID_CLIENT_SECRET"].encode()).hexdigest()
    )
    assert env["OPENID_CLIENT_SECRET"] not in json.dumps(provider)
    assert mode(oidc.signing_key_file(app_ctx.paths)) == 0o600
    assert (fake_root / lc.DATA_DIR.lstrip("/") / "ca" / "ca.pem").read_text().startswith("---")

    unit = (fake_root / "etc/systemd/system" / lc.UNIT).read_text()
    mongo_unit = (fake_root / "etc/systemd/system" / lc.MONGO_UNIT).read_text()
    for text in (unit, mongo_unit):
        assert not re.search(r"@[A-Z_]+@", text)
    assert "--network host --add-host localhost:127.0.0.1" in unit
    assert "Requires=local-ai-librechat-mongodb.service" in unit
    assert "--publish 127.0.0.1:8093:27017" in mongo_unit
    assert "--network host" not in mongo_unit

    calls = " ".join(" ".join(c) for c in podman.calls)
    for secret in (mongo_password, token, env["OPENID_CLIENT_SECRET"], env["JWT_SECRET"]):
        assert secret not in calls
        assert secret not in unit
        assert secret not in mongo_unit
    for sub in lc.WRITABLE_DIRS:
        path = fake_root / lc.DATA_DIR.lstrip("/") / sub
        assert ("chown", lc.NODE_UID, str(path)) in podman.calls
    assert podman.calls.index(("systemctl", "enable", "--now", lc.MONGO_UNIT)) < (
        podman.calls.index(("systemctl", "enable", "--now", lc.UNIT))
    )


def test_install_idempotent(app_ctx: AppContext, podman: FakeRunner, fake_root: Path) -> None:
    install(app_ctx)
    before = env_of(fake_root)
    podman.calls.clear()
    install(app_ctx)
    assert env_of(fake_root) == before
    assert not any(c[:2] == ("systemctl", "restart") for c in podman.calls)


def test_install_rollback(app_ctx: AppContext, podman: FakeRunner, fake_root: Path) -> None:
    podman.script[("systemctl", "is-enabled")] = (1, "", "")  # fresh host
    podman.script[("systemctl", "enable", "--now", lc.UNIT)] = (1, "", "boom")
    with pytest.raises(CommandError):
        install(app_ctx)
    assert not oidc.provider_file(app_ctx.paths).exists()
    assert not oidc.signing_key_file(app_ctx.paths).exists()
    assert not (fake_root / lc.ENV_FILE.lstrip("/")).exists()
    assert not (fake_root / "etc/systemd/system" / lc.UNIT).exists()
    assert ("systemctl", "disable", "--now", lc.MONGO_UNIT) in podman.calls


def test_letsencrypt_needs_no_extra_ca(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    write_config(
        fake_root,
        "web:\n  tls_mode: letsencrypt\n  domain: chat.example.org\n  acme_email: a@b.org\n",
    )
    install(app_ctx)
    env = env_of(fake_root)
    assert "NODE_EXTRA_CA_CERTS" not in env
    assert env["OPENID_ISSUER"] == "https://chat.example.org/_auth/oidc"


# -- verify / uninstall / sync -------------------------------------------------------------------
def test_verify(app_ctx: AppContext, podman: FakeRunner) -> None:
    install(app_ctx)
    podman.script[(PODMAN, "container", "inspect")] = (0, "running\n", "")

    def api(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, text="OK")
        if path == "/api/config":
            return httpx.Response(
                200,
                json={
                    "emailLoginEnabled": False,
                    "registrationEnabled": False,
                    "openidLoginEnabled": True,
                    "openidAutoRedirect": True,
                },
            )
        if path.endswith("/openid-configuration"):
            return httpx.Response(200, json={"issuer": "https://localhost/_auth/oidc"})
        return httpx.Response(302, headers={"Location": "/_auth/login?next=%2F"})

    frontend = lc.LibreChatFrontend(httpx.MockTransport(api))
    checks = frontend.verify(app_ctx, frontend.plan(app_ctx))
    assert [c.name for c in checks if not c.ok] == []
    model_check = checks[-1]
    assert model_check.warning  # no chat user yet


def test_uninstall(app_ctx: AppContext, podman: FakeRunner, fake_root: Path) -> None:
    install(app_ctx)
    with app_ctx.transaction("uninstall") as tx:
        lc.FRONTEND.uninstall(app_ctx, tx, keep_data=True)
    for unit in (lc.UNIT, lc.MONGO_UNIT):
        assert not (fake_root / "etc/systemd/system" / unit).exists()
    assert not oidc.provider_file(app_ctx.paths).exists()
    assert not gateway_token_file(app_ctx.paths, lc.GATEWAY_CLIENT).exists()
    assert (fake_root / lc.DATA_DIR.lstrip("/") / "mongodb").is_dir()
    with app_ctx.transaction("uninstall") as tx:
        lc.FRONTEND.uninstall(app_ctx, tx, keep_data=False)
    assert not (fake_root / lc.DATA_DIR.lstrip("/")).exists()


def test_sync_user_is_informational(
    app_ctx: AppContext, podman: FakeRunner, console_stream: object
) -> None:
    lc.FRONTEND.sync_user(app_ctx, "alice", None)  # not installed: nothing
    install(app_ctx)
    podman.calls.clear()
    lc.FRONTEND.sync_user(app_ctx, "alice", None)
    assert podman.calls == []
    assert "delete-user" in console_stream.getvalue()  # type: ignore[attr-defined]
    store = ChatUserStore(app_ctx.paths)
    assert store.get("alice") is None
