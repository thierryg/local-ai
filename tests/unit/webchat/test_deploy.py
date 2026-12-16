"""Deployment of the web chat on a fake root: plan, install, idempotence, switch, verify,
uninstall, status, and the reference unit file."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.runtimes import systemd
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webadmin.stores import TokenStore
from local_ai_infra.webchat import deploy
from local_ai_infra.webchat.auth import session_key_file
from local_ai_infra.webchat.frontends import get_frontend
from local_ai_infra.webchat.frontends.base import CHAT_UNIT, ChatCheck, ChatPlan
from local_ai_infra.webchat.gateway import active_gateway_records, gateway_token_file
from local_ai_infra.webchat.history import History, history_file
from tests.conftest import FakeRunner

WEB = WebSettings(domain="ai.example.org")
CHAT = ChatSettings(enabled=True)


@dataclass
class FakeFrontend:
    name: str
    title: str = "fake"
    calls: list[str] = field(default_factory=list)
    site_at_install: bool = False
    caddy_reloaded_before: bool = False

    def plan(self, ctx: AppContext) -> ChatPlan:
        return ChatPlan(frontend=self.name, units=[f"local-ai-chat-{self.name}.service"],
                        images=[f"example.org/{self.name}@sha256:" + "0" * 64],
                        data_dirs=[str(ctx.paths.state / "chat" / self.name)])  # fmt: skip

    def install(self, ctx: AppContext, tx: Transaction, plan: ChatPlan) -> None:
        self.calls.append("install")
        self.site_at_install = (ctx.paths.etc / "caddy" / "conf.d" / "chat.caddy").exists()
        runner = ctx.runner
        self.caddy_reloaded_before = any(
            "reload-or-restart" in call for call in getattr(runner, "calls", [])
        )

    def verify(self, ctx: AppContext, plan: ChatPlan) -> list[ChatCheck]:
        return [ChatCheck("fake front end", True)]

    def uninstall(self, ctx: AppContext, tx: Transaction, *, keep_data: bool) -> None:
        self.calls.append(f"uninstall keep_data={keep_data}")

    def sync_user(self, ctx: AppContext, username: str, user: Any) -> None:
        self.calls.append("sync")


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    registry: dict[str, Any] = {
        "builtin": get_frontend("builtin"),
        "openwebui": FakeFrontend("openwebui"),
        "librechat": FakeFrontend("librechat"),
    }
    monkeypatch.setattr(deploy, "get_frontend", lambda name: registry[name])
    return registry


@pytest.fixture
def caddy_installed(app_ctx: AppContext) -> None:
    unit = systemd.unit_path(app_ctx, deploy.CADDY_UNIT)
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text("[Unit]\n")


def install(ctx: AppContext, chat: ChatSettings = CHAT) -> ChatPlan:
    plan = deploy.plan_chat(ctx, chat, WEB)
    with ctx.transaction("test-chat") as tx:
        deploy.install_chat(ctx, tx, plan, chat, WEB)
    return plan


def test_plan_requires_the_console(app_ctx: AppContext) -> None:
    with pytest.raises(UsageError, match="console"):
        deploy.plan_chat(app_ctx, CHAT, None)


def test_plan_lists_common_and_frontend_steps(app_ctx: AppContext, fakes: dict[str, Any]) -> None:
    plan = deploy.plan_chat(app_ctx, ChatSettings(enabled=True, frontend="openwebui"), WEB)
    text = " ".join(f"{s.description} {s.detail}" for s in plan.steps)
    for fragment in (CHAT_UNIT, "session key", "chat.caddy",
                     "https://ai.example.org/"):  # fmt: skip
        assert fragment in text
    assert plan.units == [CHAT_UNIT, "local-ai-chat-openwebui.service"]
    assert plan.images
    assert plan.images[0].startswith("example.org/openwebui@sha256:")
    assert str(app_ctx.paths.state / "chat") in plan.data_dirs


def test_install_builtin(
    app_ctx: AppContext, fake_runner: FakeRunner, fakes: dict[str, Any], caddy_installed: None
) -> None:
    fake_runner.script[("systemctl", "is-active")] = (3, "inactive", "")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "disabled", "")
    install(app_ctx)
    unit = systemd.unit_path(app_ctx, CHAT_UNIT).read_text()
    assert "LoadCredential=chat-gateway-token:/etc/local-ai/tokens/chat-gateway.token" in unit
    assert "chat serve" in unit
    site = (app_ctx.paths.etc / "caddy" / "conf.d" / "chat.caddy").read_text()
    assert "reverse_proxy 127.0.0.1:8091" in site
    assert session_key_file(app_ctx.paths).stat().st_mode & 0o777 == 0o600
    assert gateway_token_file(app_ctx.paths).exists()
    marker = json.loads(deploy.marker_path(app_ctx).read_text())
    assert marker["frontend"] == "builtin"
    calls = [" ".join(c) for c in fake_runner.calls]
    assert f"systemctl enable --now {CHAT_UNIT}" in calls
    assert "systemctl daemon-reload" in calls
    assert f"systemctl reload-or-restart {deploy.CADDY_UNIT}" in calls
    assert any(c.startswith("chown local-ai:local-ai") for c in calls)


def test_second_install_changes_nothing(
    app_ctx: AppContext, fake_runner: FakeRunner, fakes: dict[str, Any], caddy_installed: None
) -> None:
    install(app_ctx)
    fake_runner.calls.clear()
    install(app_ctx)
    calls = [" ".join(c) for c in fake_runner.calls]
    assert not any("restart" in c or "daemon-reload" in c for c in calls), calls


def test_settings_change_restarts(
    app_ctx: AppContext, fake_runner: FakeRunner, fakes: dict[str, Any], caddy_installed: None
) -> None:
    install(app_ctx)
    fake_runner.calls.clear()
    install(app_ctx, ChatSettings(enabled=True, history_retention_days=7))
    calls = [" ".join(c) for c in fake_runner.calls]
    assert f"systemctl restart {CHAT_UNIT}" in calls


def test_switching_front_end_removes_the_previous_one(
    app_ctx: AppContext, fakes: dict[str, Any], caddy_installed: None
) -> None:
    install(app_ctx, ChatSettings(enabled=True, frontend="openwebui"))
    assert fakes["openwebui"].calls == ["install"]
    plan = deploy.plan_chat(app_ctx, ChatSettings(enabled=True, frontend="librechat"), WEB)
    assert any("switch front end openwebui -> librechat" in s.description for s in plan.steps)
    install(app_ctx, ChatSettings(enabled=True, frontend="librechat"))
    assert fakes["openwebui"].calls == ["install", "uninstall keep_data=True"]
    assert fakes["librechat"].calls == ["install"]
    site = (app_ctx.paths.etc / "caddy" / "conf.d" / "chat.caddy").read_text()
    assert "forward_auth" in site


def test_first_librechat_install_has_site_and_caddy_before_front_end(
    app_ctx: AppContext, fake_runner: FakeRunner, fakes: dict[str, Any], caddy_installed: None
) -> None:
    install(app_ctx, ChatSettings(enabled=True, frontend="librechat"))
    assert fakes["librechat"].site_at_install
    assert fakes["librechat"].caddy_reloaded_before


def test_gateway_client_follows_the_front_end(
    app_ctx: AppContext, fakes: dict[str, Any], caddy_installed: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(deploy, "probe_local", lambda *_a, **_k: (None, ""))
    install(app_ctx)
    builtin_file = gateway_token_file(app_ctx.paths)
    assert builtin_file.exists()
    status = deploy.chat_status(app_ctx)
    assert (status["gateway_client"], status["gateway_token"]) == ("chat-gateway", True)
    install(app_ctx, ChatSettings(enabled=True, frontend="openwebui"))
    assert not builtin_file.exists()  # switching away revokes the built-in client
    assert not active_gateway_records(TokenStore(app_ctx.paths))
    status = deploy.chat_status(app_ctx)
    assert status["gateway_client"] == "chat-gateway-openwebui"
    assert deploy.gateway_client("librechat") == "chat-gateway-librechat"
    plan = deploy.plan_chat(app_ctx, ChatSettings(enabled=True, frontend="openwebui"), WEB)
    assert not any(s.description == "chat gateway token" for s in plan.steps)


def test_install_rolls_back_on_failure(
    app_ctx: AppContext, fakes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise UsageError("front end failed")

    monkeypatch.setattr(fakes["openwebui"], "install", boom)
    with pytest.raises(UsageError):
        install(app_ctx, ChatSettings(enabled=True, frontend="openwebui"))
    assert not systemd.unit_path(app_ctx, CHAT_UNIT).exists()
    assert not session_key_file(app_ctx.paths).exists()


def test_without_caddy_unit_the_site_is_written_with_a_warning(
    app_ctx: AppContext, fakes: dict[str, Any], console_stream: Any
) -> None:
    install(app_ctx)
    assert (app_ctx.paths.etc / "caddy" / "conf.d" / "chat.caddy").exists()
    assert "not published yet" in console_stream.getvalue()


def test_verify(
    app_ctx: AppContext, fake_runner: FakeRunner, fakes: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    answers = {"/_auth/healthz": (200, ""), "/_auth/verify": (401, ""),
               "/": (303, "/_auth/login?next=%2F")}  # fmt: skip
    monkeypatch.setattr(deploy, "probe_local", lambda _c, path, **_k: answers[path])
    fake_runner.script[("systemctl", "is-active", CHAT_UNIT)] = (0, "active\n", "")
    plan = deploy.plan_chat(app_ctx, CHAT, WEB)
    checks = deploy.verify_chat(app_ctx, plan, CHAT, attempts=1)
    assert all(c.ok for c in checks), checks
    answers["/_auth/verify"] = (200, "")
    checks = deploy.verify_chat(app_ctx, plan, CHAT, attempts=1)
    assert not next(c for c in checks if c.name.startswith("login gate")).ok


def test_uninstall(
    app_ctx: AppContext, fake_runner: FakeRunner, fakes: dict[str, Any], caddy_installed: None
) -> None:
    install(app_ctx)
    history = History(history_file(app_ctx.paths))
    history.create("alice", "t", None)
    with app_ctx.transaction("test-chat-uninstall") as tx:
        deploy.uninstall_chat(app_ctx, tx, keep_data=True)
    assert not systemd.unit_path(app_ctx, CHAT_UNIT).exists()
    assert not (app_ctx.paths.etc / "caddy" / "conf.d" / "chat.caddy").exists()
    assert not gateway_token_file(app_ctx.paths).exists()
    assert history_file(app_ctx.paths).exists()
    assert f"systemctl disable --now {CHAT_UNIT}" in [" ".join(c) for c in fake_runner.calls]
    install(app_ctx)
    with app_ctx.transaction("test-chat-uninstall") as tx:
        deploy.uninstall_chat(app_ctx, tx, keep_data=False)
    assert not history_file(app_ctx.paths).exists()
    assert not session_key_file(app_ctx.paths).exists()


def test_status(app_ctx: AppContext, fake_runner: FakeRunner, fakes: dict[str, Any],
                monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.setattr(deploy, "probe_local", lambda *_a, **_k: (None, ""))
    install(app_ctx)
    status = deploy.chat_status(app_ctx)
    assert status["deployed_frontend"] == "builtin"
    assert status["caddy_site"]
    assert status["gateway_token"]
    assert status["session_key"]
    assert status["health"] is False
    assert status["users"]["total"] == 0
    assert "conversations" in status["history"]
    secret = gateway_token_file(app_ctx.paths).read_text().strip()
    assert secret not in json.dumps(status)
    assert "personal_tokens" in status


def test_reference_unit_is_hardened() -> None:
    text = (systemd.templates_dir() / CHAT_UNIT).read_text()
    for line in (
        "User=local-ai",
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "PrivateDevices=yes",
        "IPAddressDeny=any",
        "CapabilityBoundingSet=",
        "UMask=0077",
        "ReadWritePaths=/etc/local-ai/chat /etc/local-ai/tokens /var/lib/local-ai "
        "/var/backups/local-ai /var/log/local-ai",
    ):
        assert f"\n{line}\n" in text, line
    assert "/etc/local-ai " not in text.split("ReadWritePaths=")[1].split("\n")[0]


def test_unit_credential_only_for_builtin(app_ctx: AppContext) -> None:
    assert "LoadCredential=chat-gateway-token" in deploy.render_chat_unit(app_ctx)
    third = deploy.render_chat_unit(app_ctx, "openwebui")
    assert "LoadCredential" not in third
    assert "chat serve" in third
