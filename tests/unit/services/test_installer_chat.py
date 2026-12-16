"""Installer web chat stage: options, defaults, plan, apply order, rollback, verify, summary.

``webchat.deploy`` is replaced by ``FakeModules`` (conftest); one test runs the real
``plan_chat`` for ``builtin`` when the module is available.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from local_ai_infra.core.errors import ExitCode, UsageError, VerificationError
from local_ai_infra.services.installer import CHAT_MODULE, Installer, InstallOptions
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webchat.frontends.base import ChatCheck
from tests.unit.services.conftest import Harness


def _config(h: Harness) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((h.root / "etc/local-ai/config.yaml").read_text())
    return data


def _output(h: Harness) -> str:
    text: str = h.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    return text


def _interactive(h: Harness, answers: list[str], **options: Any) -> Any:
    replies = iter(answers)
    ctx = h.make_ctx(interactive=True)
    options.setdefault("health_timeout", 0.0)
    return Installer(
        ctx, InstallOptions(**options), sleep=lambda _s: None, ask=lambda _q: next(replies, "")
    ).run()


# -- options -----------------------------------------------------------------------------------


def test_options_validation() -> None:
    with pytest.raises(UsageError, match="--chat must be one of"):
        InstallOptions(chat="chatgpt")
    with pytest.raises(UsageError, match="--no-chat cannot be combined"):
        InstallOptions(chat="builtin", no_chat=True)
    with pytest.raises(UsageError, match="--no-chat cannot be combined"):
        InstallOptions(chat_port=8444, no_chat=True)


# -- non-interactive defaults ------------------------------------------------------------------


def test_default_builtin_when_the_console_is_installed(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK, report.warnings
    assert "plan_chat:builtin:443" in harness.fakes.calls
    chat = _config(harness)["chat"]
    # written explicitly, even the values equal to the defaults
    assert chat == {"enabled": True, "frontend": "builtin", "public_port": 443}
    assert report.components["chat"] == "builtin"
    assert (harness.root / "etc/local-ai/chat.marker").read_text() == "builtin\n"


def test_no_console_skips_the_chat_with_a_message(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(no_web=True)
    assert not any(c.startswith("plan_chat") for c in harness.fakes.calls)
    assert "chat" not in _config(harness)
    assert "it needs the web console" in _output(harness)
    assert all(s.category != "chat" for s in report.plan)
    assert report.exit_code is ExitCode.OK, report.warnings


def test_explicit_chat_without_console_is_a_usage_error(harness: Harness) -> None:
    harness.first_run_script()
    with pytest.raises(UsageError, match="needs the web console"):
        harness.run(no_web=True, chat="builtin")
    assert not (harness.root / "etc/local-ai/config.yaml").exists()


def test_existing_console_is_enough(harness: Harness) -> None:
    """--no-web on a host where the console (Caddy) is already installed."""
    harness.first_run_script()
    units = harness.root / "etc/systemd/system"
    units.mkdir(parents=True)
    (units / "local-ai-caddy.service").write_text("[Unit]\n")
    existing = WebSettings(domain="ai.example.org", public_port=9443)
    # FakeModules.lazy looks up "_" + name: webadmin.setup._existing -> "__existing"
    setattr(harness.fakes, "__existing", lambda ctx: existing)
    harness.run(no_web=True, chat="librechat", chat_port=8444)
    assert "plan_chat:librechat:8444" in harness.fakes.calls
    assert "https://ai.example.org:8444/" in _output(harness)
    assert "https://ai.example.org:9443/admin/chat-users" in _output(harness)


def test_chosen_front_end_and_port(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(chat="openwebui", chat_port=8444)
    assert "plan_chat:openwebui:8444" in harness.fakes.calls
    assert _config(harness)["chat"] == {
        "enabled": True,
        "frontend": "openwebui",
        "public_port": 8444,
    }


@pytest.mark.parametrize("port", [9443, 80, 8443])
def test_port_clash_is_refused_before_any_change(harness: Harness, port: int) -> None:
    harness.first_run_script()
    with pytest.raises(UsageError, match=f"chat port {port} is already"):
        harness.run(chat="builtin", chat_port=port)
    assert not (harness.root / "etc/local-ai/config.yaml").exists()


def test_second_run_keeps_the_configured_front_end(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(chat="librechat")
    harness.installed_script()
    harness.fakes.calls.clear()
    report = harness.run()
    assert "plan_chat:librechat:443" in harness.fakes.calls
    assert not report.changed


def test_no_chat_leaves_an_installed_chat_alone(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(chat="builtin")
    harness.installed_script()
    harness.fakes.calls.clear()
    harness.run(no_chat=True)
    assert not any("chat" in c for c in harness.fakes.calls)
    assert _config(harness)["chat"]["enabled"] is True
    assert "uninstall --component chat" in _output(harness)


def test_missing_chat_module_degrades(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.missing.add(CHAT_MODULE)
    report = harness.run()
    assert report.exit_code is ExitCode.DEGRADED
    assert any("web chat module unavailable" in w for w in report.warnings)
    assert "chat" not in _config(harness)


# -- interactive question ----------------------------------------------------------------------


def test_interactive_question_explains_the_choices(harness: Harness) -> None:
    harness.first_run_script()
    _interactive(harness, ["7", "openwebui", "8445"])
    output = _output(harness)
    assert "branding" in output
    assert output.count("podman or docker") == 2
    assert "answer 1-4" in output  # "7" was refused
    assert "plan_chat:openwebui:8445" in harness.fakes.calls


def test_interactive_default_and_none(harness: Harness) -> None:
    harness.first_run_script()
    _interactive(harness, ["", ""])
    assert "plan_chat:builtin:443" in harness.fakes.calls
    harness.fakes.calls.clear()
    (harness.root / "etc/local-ai/config.yaml").unlink()
    _interactive(harness, ["4"])
    assert not any(c.startswith("plan_chat") for c in harness.fakes.calls)


def test_interactive_option_skips_the_question(harness: Harness) -> None:
    harness.first_run_script()
    _interactive(harness, [], chat="librechat", chat_port=8446)  # no answer needed
    assert "plan_chat:librechat:8446" in harness.fakes.calls


# -- plan, apply order, rollback ---------------------------------------------------------------


def test_plan_shows_the_chat_steps(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(chat="openwebui")
    chat = [s for s in report.plan if s.category == "chat"]
    assert chat[0].item == "openwebui"
    assert "https port 443 via Caddy" in chat[0].detail
    assert any(s.item == "unit local-ai-chat.service" for s in chat)


def test_apply_order_console_chat_firewall(harness: Harness) -> None:
    harness.first_run_script()
    seen: dict[str, Any] = {}

    def plan_firewall(ctx: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return SimpleNamespace(
            rows=lambda: [], backend="nftables", skipped=None, summary=lambda: "planned"
        )

    def apply_firewall(ctx: Any, plan: Any, **kwargs: Any) -> Any:
        harness.fakes.calls.append("apply_firewall")
        return SimpleNamespace(applied=False)

    harness.fakes._plan_firewall = plan_firewall  # type: ignore[attr-defined]
    harness.fakes._apply_firewall = apply_firewall  # type: ignore[attr-defined]
    harness.run(chat="builtin", chat_port=8444)
    calls = harness.fakes.calls
    assert calls.index("install_web_console") < calls.index("install_chat:builtin")
    assert calls.index("install_chat:builtin") < calls.index("apply_firewall")
    assert calls.index("apply_firewall") < calls.index("verify_chat")
    assert seen["chat_settings"].public_port == 8444  # the firewall opens the chat port


def test_chat_rolled_back_with_the_install(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/health"] = 503
    with pytest.raises(VerificationError):
        harness.run(chat="builtin")
    assert "install_chat:builtin" in harness.fakes.calls
    assert not (harness.root / "etc/local-ai/chat.marker").exists()
    assert not (harness.root / "etc/local-ai/config.yaml").exists()


def test_dry_run_plans_without_installing(harness: Harness) -> None:
    harness.first_run_script()
    harness.runner.dry_run = True
    report = harness.run(ctx=harness.make_ctx(dry_run=True), chat="builtin")
    assert any(s.category == "chat" for s in report.plan)
    assert "verify_chat" not in harness.fakes.calls
    assert not (harness.root / "etc/local-ai/chat.marker").exists()


# -- verify and summary ------------------------------------------------------------------------


def test_verify_warning_does_not_degrade(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.chat_checks = [
        ChatCheck("login page", ok=True, detail="HTTP 200"),
        ChatCheck("chat users", ok=False, detail="no chat user yet", warning=True),
    ]
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK
    assert any("chat chat users: no chat user yet" in w for w in report.warnings)


def test_verify_failure_degrades_without_rollback(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.chat_checks = [ChatCheck("forward-auth", ok=False, detail="HTTP 500")]
    report = harness.run()
    assert report.exit_code is ExitCode.DEGRADED
    assert (harness.root / "etc/local-ai/chat.marker").exists()


def test_summary_prints_url_and_next_step(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(chat="builtin", chat_port=8444)
    output = _output(harness)
    assert "https://localhost:8444/" in output
    assert "https://localhost:9443/admin/chat-users" in output
    assert "local-ai chat users add" in output


def test_summary_without_chat(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(no_chat=True)
    assert "chat" not in report.components
    assert "chat-users" not in _output(harness)


# -- real webchat.deploy -----------------------------------------------------------------------


@pytest.mark.skipif(
    importlib.util.find_spec(CHAT_MODULE) is None, reason="webchat.deploy not available yet"
)
def test_real_plan_chat_builtin(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real ``plan_chat`` (read-only) for ``builtin``; installation stays faked."""
    harness.first_run_script()
    monkeypatch.delattr(type(harness.fakes), "_plan_chat")
    harness.runner.dry_run = True
    report = harness.run(ctx=harness.make_ctx(dry_run=True), chat="builtin")
    chat = [s for s in report.plan if s.category == "chat"]
    assert chat[0].item == "builtin"
    assert len(chat) > 1, "the real plan lists its steps"


# -- two-factor policies and SMTP ----------------------------------------------------------------


def test_chat_mfa_written_to_the_chat_section(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(chat="builtin", chat_mfa="required")
    assert _config(harness)["chat"]["mfa"] == "required"
    assert "chat two-factor policy: required" in _output(harness)


def test_mfa_option_validation() -> None:
    with pytest.raises(UsageError, match="--chat-mfa must be one of"):
        InstallOptions(chat_mfa="always")
    with pytest.raises(UsageError, match="--admin-mfa must be one of"):
        InstallOptions(admin_mfa="sometimes")
    with pytest.raises(UsageError, match="--smtp-security"):
        InstallOptions(smtp_host="mail", smtp_security="ssl3")
    with pytest.raises(UsageError, match="--smtp-host is required"):
        InstallOptions(smtp_from="ai@example.org")


def test_admin_mfa_passed_to_the_console_setup(harness: Harness) -> None:
    seen: dict[str, Any] = {}
    original = harness.fakes._collect_web_setup

    def collect(ctx: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return original(ctx, **kwargs)

    harness.fakes._collect_web_setup = collect  # type: ignore[method-assign]
    harness.first_run_script()
    harness.run(admin_mfa="required")
    assert seen["admin_mfa"] == "required"


def test_mfa_ignored_without_the_component(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(no_web=True, no_chat=True, chat_mfa="required", admin_mfa="off")
    assert any("--chat-mfa ignored" in w for w in report.warnings)
    assert any("--admin-mfa ignored" in w for w in report.warnings)
    assert report.exit_code is ExitCode.OK  # informational


def test_smtp_options_written(harness: Harness, tmp_path: Path) -> None:
    harness.first_run_script()
    secret = tmp_path / "smtp-pw"
    secret.write_text("Relay-Secret-9f1e\n")
    report = harness.run(
        smtp_host="mail.example.org",
        smtp_security="tls",
        smtp_user="relay",
        smtp_password_file=secret,
        smtp_from="ai@example.org",
    )
    data = yaml.safe_load((harness.root / "etc/local-ai/smtp.yaml").read_text())["smtp"]
    assert (data["host"], data["port"], data["security"]) == ("mail.example.org", 465, "tls")
    assert data["enabled"]
    assert data["username"] == "relay"
    password = harness.root / "etc/local-ai/secrets/smtp.password"
    assert password.read_text() == "Relay-Secret-9f1e\n"
    assert password.stat().st_mode & 0o777 == 0o600
    step = next(s for s in report.plan if s.category == "smtp")
    assert step.item == "mail.example.org:465"
    assert "Relay-Secret" not in _output(harness)
    assert "invitations and resets are e-mailed" in _output(harness)


def test_smtp_rolled_back_with_the_install(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/health"] = 503
    with pytest.raises(VerificationError):
        harness.run(smtp_host="mail.example.org", smtp_from="ai@example.org")
    assert not (harness.root / "etc/local-ai/smtp.yaml").exists()


def test_smtp_invalid_or_without_console(harness: Harness) -> None:
    harness.first_run_script()
    with pytest.raises(UsageError, match="loopback"):
        harness.run(smtp_host="mail.example.org", smtp_security="none", smtp_from="a@b.org")
    with pytest.raises(UsageError, match="console is not installed"):
        harness.run(no_web=True, no_chat=True, smtp_host="mail.example.org")


def test_smtp_interactive_question(harness: Harness) -> None:
    harness.first_run_script()
    # chat front end (default), chat port (default), default language (default), then
    # SMTP: host, security, port, from, user
    _interactive(harness, ["", "", "", "mail.example.org", "", "", "ai@example.org", ""])
    data = yaml.safe_load((harness.root / "etc/local-ai/smtp.yaml").read_text())["smtp"]
    assert (data["host"], data["port"], data["from_address"]) == (
        "mail.example.org",
        587,
        "ai@example.org",
    )


def test_no_smtp_hint(harness: Harness) -> None:
    harness.first_run_script()
    harness.run()
    assert not (harness.root / "etc/local-ai/smtp.yaml").exists()
    assert "links are shown to the admin" in _output(harness)


def test_firewall_planned_from_the_configuration_being_written(harness: Harness) -> None:
    """--expose-lan writes server.allow_lan: the firewall must open the API port in the same
    run (on a real host it stayed closed until a second run)."""
    harness.first_run_script()
    seen: dict[str, Any] = {}

    def plan_firewall(ctx: Any, **kwargs: Any) -> Any:
        seen["allow_lan"] = ctx.settings.server.allow_lan
        return SimpleNamespace(
            rows=lambda: [], backend="ufw", skipped=None, summary=lambda: "planned"
        )

    harness.fakes._plan_firewall = plan_firewall  # type: ignore[attr-defined]
    harness.fakes._apply_firewall = lambda ctx, plan, **kw: SimpleNamespace(applied=False)  # type: ignore[attr-defined]
    harness.run(expose_lan=True)
    assert seen["allow_lan"] is True
