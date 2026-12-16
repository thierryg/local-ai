"""Open WebUI front end: plan, install (files, modes, secrets), idempotence, rollback,
verify, uninstall and sync_user, with FakeRunner, a fake root and httpx.MockTransport."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError, PrecheckError
from local_ai_infra.webchat.frontends import get_frontend
from local_ai_infra.webchat.frontends import openwebui as ow
from local_ai_infra.webchat.gateway import gateway_token_file
from local_ai_infra.webchat.users import ChatUserStore
from tests.conftest import FakeRunner

PODMAN = "/usr/bin/podman"


def env_of(root: Path) -> dict[str, str]:
    text = (root / ow.ENV_FILE.lstrip("/")).read_text()
    return dict(line.split("=", 1) for line in text.splitlines() if not line.startswith("#"))


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def podman(fake_runner: FakeRunner) -> FakeRunner:
    fake_runner.available = {"podman"}
    return fake_runner


def install(ctx: AppContext) -> None:
    frontend = ow.OpenWebUIFrontend()
    plan = frontend.plan(ctx)
    with ctx.transaction("install") as tx:
        frontend.install(ctx, tx, plan)


def add_user(ctx: AppContext, username: str, email: str, **kw: Any) -> None:
    store = ChatUserStore(ctx.paths)
    with ctx.transaction("user") as tx:
        for group in kw.get("groups", ()):
            if group not in store.load_groups():
                store.create_group(tx, group)
        store.create(
            tx, username, None, email=email, first_name="Al", last_name="Ice", actor="t", **kw
        )


# -- plan ------------------------------------------------------------------------------------
def test_registered_and_planned(app_ctx: AppContext, podman: FakeRunner) -> None:
    assert get_frontend("openwebui") is ow.FRONTEND
    plan = ow.FRONTEND.plan(app_ctx)
    assert plan.frontend == "openwebui"
    assert plan.units == [ow.UNIT]
    assert plan.images == [
        "ghcr.io/open-webui/open-webui@sha256:"
        "a1f53f3eef2c36ea9881940691eeed6a99fea48288485b78a8d3eba860814a1e"
    ]
    assert plan.data_dirs == ["/var/lib/local-ai/chat/openwebui"]
    assert any("trusted headers" in s.detail for s in plan.steps)
    assert plan.steps[0].description.startswith("use ")  # FakeRunner: image present


def test_plan_without_engine(app_ctx: AppContext) -> None:
    with pytest.raises(PrecheckError, match="container engine"):
        ow.FRONTEND.plan(app_ctx)


# -- install -----------------------------------------------------------------------------------
def test_install_files_modes_and_env(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    install(app_ctx)
    env_path = fake_root / ow.ENV_FILE.lstrip("/")
    assert mode(env_path) == 0o600
    env = env_of(fake_root)
    token = gateway_token_file(app_ctx.paths, ow.GATEWAY_CLIENT).read_text().strip()
    assert env["OPENAI_API_KEY"] == token
    assert env["OPENAI_API_BASE_URL"] == "http://127.0.0.1:8081/v1"
    assert env["HOST"] == "127.0.0.1"
    assert env["PORT"] == "8092"
    assert env["WEBUI_AUTH_TRUSTED_EMAIL_HEADER"] == "X-Local-AI-Email"
    assert env["WEBUI_AUTH_TRUSTED_NAME_HEADER"] == "X-Local-AI-Name"
    assert env["ENABLE_SIGNUP"] == env["ENABLE_LOGIN_FORM"] == "false"
    assert env["DEFAULT_USER_ROLE"] == "user"
    assert env["ENABLE_OLLAMA_API"] == "false"
    assert env["ENABLE_FORWARD_USER_INFO_HEADERS"] == "true"
    assert env["OFFLINE_MODE"] == "true"
    assert env["ENABLE_PERSISTENT_CONFIG"] == "false"
    assert env["WEBUI_AUTH_SIGNOUT_REDIRECT_URL"] == "/_auth/logout"
    assert env["WEBUI_URL"] == "https://localhost"
    assert "ENABLE_PASSWORD_AUTH" not in env  # trusted-header sign-in needs the default
    banner = json.loads(env["WEBUI_BANNERS"])[0]
    assert "/_auth/account" in banner["content"]
    assert "/_auth/guide" in banner["content"]
    assert env["WEBUI_ADMIN_EMAIL"].endswith("@openwebui-admin.local-ai.invalid")
    assert len(env["WEBUI_SECRET_KEY"]) == 64
    for secret in ("webui-secret-key", "admin-password"):
        path = fake_root / ow.ETC_DIR.lstrip("/") / "secrets" / secret
        assert mode(path) == 0o600
    assert mode(fake_root / ow.DATA_DIR.lstrip("/")) == 0o700

    unit = (fake_root / "etc/systemd/system" / ow.UNIT).read_text()
    assert f"{PODMAN} run --rm --name local-ai-openwebui --pull never --network host" in unit
    assert f"--env-file {ow.ENV_FILE}" in unit
    assert "--volume /var/lib/local-ai/chat/openwebui:/app/backend/data:Z" in unit
    assert "--cap-drop ALL" in unit
    assert "@sha256:a1f53f3e" in unit
    assert not re.search(r"@[A-Z_]+@", unit)  # every placeholder substituted


def test_secrets_never_on_a_command_line(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    install(app_ctx)
    env = env_of(fake_root)
    secrets = [env[k] for k in ("WEBUI_SECRET_KEY", "WEBUI_ADMIN_PASSWORD", "OPENAI_API_KEY")]
    argv = " ".join(" ".join(call) for call in podman.calls)
    unit = (fake_root / "etc/systemd/system" / ow.UNIT).read_text()
    for secret in secrets:
        assert secret not in argv
        assert secret not in unit
    assert ("systemctl", "enable", "--now", ow.UNIT) in podman.calls
    assert ("chown", "root:local-ai", str(fake_root / ow.ETC_DIR.lstrip("/"))) in podman.calls


def test_install_is_idempotent(app_ctx: AppContext, podman: FakeRunner, fake_root: Path) -> None:
    install(app_ctx)
    before = env_of(fake_root)
    podman.calls.clear()
    install(app_ctx)
    assert env_of(fake_root) == before
    assert ("systemctl", "restart", ow.UNIT) not in podman.calls
    assert not any(call[1:2] == ("pull",) for call in podman.calls)


def test_install_pulls_missing_image_and_rolls_back(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    ref = ow.FRONTEND.plan(app_ctx).images[0]
    podman.script[(PODMAN, "image", "inspect", ref)] = (1, "", "")
    podman.script[("systemctl", "enable", "--now", ow.UNIT)] = (1, "", "boom")
    with pytest.raises(CommandError):
        install(app_ctx)
    assert (PODMAN, "pull", ref) in podman.calls
    assert (PODMAN, "rmi", ref) in podman.calls  # undo of the pull
    assert not (fake_root / ow.ENV_FILE.lstrip("/")).exists()
    assert not (fake_root / "etc/systemd/system" / ow.UNIT).exists()
    assert not gateway_token_file(app_ctx.paths, ow.GATEWAY_CLIENT).exists()


def test_dry_run_changes_nothing(fake_root: Path, console: Any, fake_runner: FakeRunner) -> None:
    from local_ai_infra.core.paths import Paths  # noqa: PLC0415

    fake_runner.available = {"podman"}
    fake_runner.dry_run = True
    ctx = AppContext(console=console, paths=Paths(fake_root), runner=fake_runner, dry_run=True)
    install(ctx)
    assert not (fake_root / ow.ENV_FILE.lstrip("/")).exists()
    assert not (fake_root / "etc/systemd/system").exists()


# -- verify ----------------------------------------------------------------------------------
def _openwebui_ok(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/health":
        return httpx.Response(200, json={"status": True})
    if request.url.path == "/api/config":
        features = {"auth": True, "auth_trusted_header": True, "enable_signup": False}
        return httpx.Response(200, json={"features": features | {"enable_login_form": False}})
    if request.url.path == "/v1/models":
        assert request.headers[ow.FORWARD_EMAIL_HEADER] == "alice@example.org"
        return httpx.Response(200, json={"data": [{"id": "m"}]})
    return httpx.Response(302, headers={"Location": "/_auth/login?next=%2F"})


def test_verify_all_green(app_ctx: AppContext, podman: FakeRunner) -> None:
    install(app_ctx)
    add_user(app_ctx, "alice", "alice@example.org")
    podman.script[(PODMAN, "container", "inspect")] = (0, "running\n", "")
    frontend = ow.OpenWebUIFrontend(httpx.MockTransport(_openwebui_ok))
    checks = frontend.verify(app_ctx, frontend.plan(app_ctx))
    assert [c.name for c in checks if not c.ok] == []
    assert len(checks) == 5


def test_verify_reports_failures(app_ctx: AppContext, podman: FakeRunner) -> None:
    install(app_ctx)
    frontend = ow.OpenWebUIFrontend(httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    failed = {c.name for c in frontend.verify(app_ctx, frontend.plan(app_ctx)) if not c.ok}
    assert "container local-ai-openwebui" in failed
    assert "Open WebUI health (loopback)" in failed
    assert "login gate" in failed
    assert "Open WebUI sign-up and login form disabled" in failed


# -- uninstall ---------------------------------------------------------------------------------
def test_uninstall_keep_data(app_ctx: AppContext, podman: FakeRunner, fake_root: Path) -> None:
    install(app_ctx)
    podman.script[(PODMAN, "container", "inspect")] = (0, "exited\n", "")
    with app_ctx.transaction("uninstall") as tx:
        ow.FRONTEND.uninstall(app_ctx, tx, keep_data=True)
    assert ("systemctl", "disable", "--now", ow.UNIT) in podman.calls
    assert (PODMAN, "rm", "-f", ow.CONTAINER) in podman.calls
    assert not any(call[1:2] == ("rmi",) for call in podman.calls)  # image was not ours
    assert not (fake_root / "etc/systemd/system" / ow.UNIT).exists()
    assert not (fake_root / ow.ENV_FILE.lstrip("/")).exists()
    assert not gateway_token_file(app_ctx.paths, ow.GATEWAY_CLIENT).exists()
    assert (fake_root / ow.DATA_DIR.lstrip("/")).is_dir()
    assert (fake_root / ow.ETC_DIR.lstrip("/") / "secrets" / "webui-secret-key").exists()


def test_uninstall_removes_data_and_pulled_image(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    ref = ow.FRONTEND.plan(app_ctx).images[0]
    podman.script[(PODMAN, "image", "inspect", ref)] = (1, "", "")
    install(app_ctx)
    podman.script[(PODMAN, "image", "inspect", ref)] = (0, "", "")
    with app_ctx.transaction("uninstall") as tx:
        ow.FRONTEND.uninstall(app_ctx, tx, keep_data=False)
    assert (PODMAN, "rmi", ref) in podman.calls
    assert not (fake_root / ow.DATA_DIR.lstrip("/")).exists()
    assert not (fake_root / ow.ETC_DIR.lstrip("/")).exists()


# -- sync_user ---------------------------------------------------------------------------------
class FakeOpenWebUI:
    """Just enough of Open WebUI's admin API (v0.14.0 routes) to observe the mirror."""

    def __init__(self, admin_email: str) -> None:
        self.admin_email = admin_email
        self.users = [
            {"id": "a0", "email": admin_email, "role": "admin", "name": "admin"},
            {"id": "u1", "email": "alice@example.org", "role": "user", "name": "Al Ice"},
            {"id": "u2", "email": "gone@example.org", "role": "user", "name": "Gone"},
        ]
        self.groups = [{"id": "g0", "name": "staff", "description": "hand made"}]
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        path = request.url.path
        if path == "/api/v1/auths/signin":
            assert request.headers["x-local-ai-email"] == self.admin_email
            return httpx.Response(200, json={"token": "admintoken", "role": "admin"})
        assert request.headers["authorization"] == "Bearer admintoken"
        if path == "/api/v1/users/all":
            return httpx.Response(200, json={"users": self.users, "total": len(self.users)})
        if path == "/api/v1/groups/":
            return httpx.Response(200, json=self.groups)
        if path == "/api/v1/groups/create":
            group = {"id": f"g{len(self.groups)}", **body}
            self.groups.append(group)
            return httpx.Response(200, json=group)
        if request.method == "DELETE":
            return httpx.Response(200, json=True)
        return httpx.Response(200, json={})


def _installed_for_sync(ctx: AppContext, fake_root: Path) -> str:
    install(ctx)
    return (fake_root / ow.ETC_DIR.lstrip("/") / "admin-email").read_text().strip()


def test_sync_disable_rename_and_groups(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    api = FakeOpenWebUI(_installed_for_sync(app_ctx, fake_root))
    add_user(app_ctx, "alice", "alice@example.org", groups=("research", "staff"))
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("u") as tx:
        store.update(tx, "alice", first_name="Alicia", disabled=True)
    ow.OpenWebUIFrontend(httpx.MockTransport(api)).sync_user(app_ctx, "alice", store.get("alice"))
    update = next(c for c in api.calls if c[1] == "/api/v1/users/u1/update")
    assert update[2] == {"role": "pending", "name": "Alicia Ice"}
    assert ("POST", "/api/v1/users/u1/sessions/revoke", None) in api.calls
    created = [c[2] for c in api.calls if c[1] == "/api/v1/groups/create"]
    assert created == [{"name": "research", "description": ow.GROUP_MARK}]  # not "staff"
    assert ("POST", "/api/v1/groups/id/g1/users/add", {"user_ids": ["u1"]}) in api.calls
    assert not any("/groups/id/g0/" in c[1] for c in api.calls)  # hand-made group untouched


def test_sync_delete_reconciles_orphans(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path
) -> None:
    api = FakeOpenWebUI(_installed_for_sync(app_ctx, fake_root))
    add_user(app_ctx, "alice", "alice@example.org")
    ow.OpenWebUIFrontend(httpx.MockTransport(api)).sync_user(app_ctx, "gone", None)
    deleted = [c[1] for c in api.calls if c[0] == "DELETE"]
    assert deleted == ["/api/v1/users/u2"]  # never alice, never the admin


def test_sync_is_best_effort(
    app_ctx: AppContext, podman: FakeRunner, fake_root: Path, console_stream: Any
) -> None:
    ow.OpenWebUIFrontend(httpx.MockTransport(lambda r: httpx.Response(500))).sync_user(
        app_ctx, "alice", None
    )  # not installed: silently nothing
    _installed_for_sync(app_ctx, fake_root)

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    ow.OpenWebUIFrontend(httpx.MockTransport(down)).sync_user(app_ctx, "alice", None)
    assert "not mirrored" in console_stream.getvalue()
