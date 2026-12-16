"""Pins overlay (installer/IaC reproducibility), security e-mail, privilege bridge, timer, CLI."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import components as cli_components
from local_ai_infra.components import bridge, timer, updates
from local_ai_infra.components.notify import notify_security_updates
from local_ai_infra.components.pins import (
    configured_pins,
    overlay_chat_images,
    overlay_runtime_versions,
    overlay_web_versions,
)
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.notify.settings import AlertSettings, save_alert_settings
from local_ai_infra.runtimes.versions import default_versions_path, load_versions
from local_ai_infra.settings.components import ComponentPin
from local_ai_infra.webadmin.caddy import load_versions as caddy_versions
from local_ai_infra.webadmin.stores import audit_file
from local_ai_infra.webchat.frontends.containers import load_images
from tests.unit.components.conftest import SHA_NEW, FakeComponent, fake_candidate

DIGEST = "sha256:" + "d" * 64


def pin(**values: Any) -> ComponentPin:
    base = {"source": "https://github.com/acme/x/releases/tag/v1", "verified": "2026-12-15"}
    return ComponentPin.model_validate({**base, **values})


# -- pins ----------------------------------------------------------------------------------------
def test_pin_requires_integrity_unless_explicitly_unverified() -> None:
    with pytest.raises(ValueError, match="integrity data"):
        pin(version="1.0.0")
    assert pin(version="1.0.0", unverified=True).unverified
    with pytest.raises(ValueError, match="https"):
        pin(version="1.0.0", digest=DIGEST, source="http://example.org")


def test_overlays_follow_config_pins() -> None:
    web = overlay_web_versions(
        {"caddy": {"version": "2.0.0", "sha256": {}, "sha512": "x"}},
        {"caddy": pin(version="2.99.0", sha256={"amd64": SHA_NEW})},
    )
    assert web["caddy"]["version"] == "2.99.0"
    assert web["caddy"]["sha256"] == {"amd64": SHA_NEW}
    assert "sha512" not in web["caddy"]
    images = load_images(None)
    over = overlay_chat_images(
        images, {"openwebui": pin(version="9.0.0", digest=DIGEST, tag="v9.0.0-slim")}
    )
    assert over["openwebui"].digest == DIGEST
    assert over["openwebui"].tag == "v9.0.0-slim"
    with pytest.raises(ConfigError, match="digest"):
        overlay_chat_images(images, {"mongodb": pin(version="9.0.0", sha256={"amd64": SHA_NEW})})


def test_runtime_overlay_enforces_security_floor() -> None:
    versions = load_versions(default_versions_path())
    with pytest.raises(ConfigError):
        overlay_runtime_versions(
            versions, {"ollama": pin(version="0.0.1", sha256={"amd64": SHA_NEW})}
        )
    newer = overlay_runtime_versions(
        versions, {"ollama": pin(version="99.0.0", sha256={"amd64": SHA_NEW})}
    )
    assert newer.ollama.version == "99.0.0"


def test_loader_reads_pins_from_config(fake_root: Path) -> None:
    config = fake_root / "etc" / "local-ai" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        "components:\n  pins:\n    caddy:\n      version: 2.99.0\n"
        f"      sha256: {{amd64: '{SHA_NEW}'}}\n"
        "      source: https://github.com/caddyserver/caddy/releases/tag/v2.99.0\n"
        "      verified: '2026-12-15'\n"
    )
    assert configured_pins()["caddy"].version == "2.99.0"

    assert caddy_versions()["caddy"]["version"] == "2.99.0"


# -- security e-mail -------------------------------------------------------------------------------
class FakeMailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    def send(self, to: str, mail: Any) -> None:
        self.sent.append((to, mail))


def test_security_update_mail_sent_once(app_ctx: AppContext, fake_registry: FakeComponent) -> None:
    with app_ctx.transaction("t") as tx:
        save_alert_settings(
            tx, app_ctx.paths.etc, AlertSettings.model_validate({"recipients": ["sec@example.org"]})
        )
    fake_registry.candidates = [fake_candidate("2.0.1", security=True)]
    statuses = list(updates.check(app_ctx).values())
    mailer = FakeMailer()
    outcome = notify_security_updates(app_ctx, statuses, mailer=mailer)  # type: ignore[arg-type]
    assert outcome.status == "sent"
    ((to, mail),) = mailer.sent
    assert to == "sec@example.org"
    assert "security update" in mail.subject
    assert "CVE-2026-1234" in mail.text
    assert "<script" not in mail.html
    again = notify_security_updates(app_ctx, statuses, mailer=mailer)  # type: ignore[arg-type]
    assert again.status == "nothing-new"
    assert len(mailer.sent) == 1
    audit = audit_file(app_ctx.paths).read_text()
    assert '"components.alert"' in audit


def test_no_mail_for_non_security_or_without_smtp(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    statuses = list(updates.check(app_ctx).values())
    mailer = FakeMailer()
    assert notify_security_updates(app_ctx, statuses, mailer=mailer).status == "nothing-new"  # type: ignore[arg-type]
    fake_registry.candidates = [fake_candidate("2.0.1", security=True)]
    statuses = list(updates.check(app_ctx, force=True).values())
    assert notify_security_updates(app_ctx, statuses).status == "disabled"  # SMTP not set up

    with app_ctx.transaction("t") as tx:
        save_alert_settings(
            tx, app_ctx.paths.etc, AlertSettings.model_validate({"recipients": ["sec@example.org"]})
        )

    class Broken:
        def send(self, to: str, mail: Any) -> None:
            raise RuntimeError("boom")

    assert notify_security_updates(app_ctx, statuses, mailer=Broken()).status == "error"  # type: ignore[arg-type]


# -- privilege bridge -----------------------------------------------------------------------------
def _request(**values: Any) -> bytes:
    body = {
        "id": "0123456789abcdef",
        "action": "update",
        "component": "tls:fake",
        "version": "2.0.0",
        "fingerprint": "a" * 64,
        "created": time.time(),
        "actor": "admin",
        "reason": "r\nx",
    }
    body.update(values)
    return json.dumps(body).encode()


def test_bridge_request_validation() -> None:
    now = time.time()
    req = bridge.parse_request(_request(), now=now)
    assert req["reason"] == "r x"
    assert req["accept_license"] is False
    for bad in (
        {"id": "../x"},
        {"action": "exec"},
        {"component": "../../etc"},
        {"fingerprint": "zz"},
        {"version": "1;rm -rf /"},
        {"created": now - 3600},
    ):
        with pytest.raises(UsageError):
            bridge.parse_request(_request(**bad), now=now)


def test_bridge_refuses_changed_fingerprint(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    updates.check(app_ctx)
    requests = bridge.ComponentRequests(app_ctx)
    rid = requests.submit(
        "update", "admin", "tls:fake", version="2.0.0", fingerprint="a" * 64, reason=""
    )
    result = bridge.apply_request(app_ctx)
    assert not result["ok"]
    assert "fingerprint mismatch" in result["error"]
    out = bridge.out_dir(app_ctx)
    assert json.loads((out / f"request-{rid}.json").read_text())["ok"] is False
    assert not (bridge.request_dir(app_ctx) / "request.json").exists()
    assert fake_registry.calls == []  # nothing applied


def test_bridge_applies_reviewed_candidate(
    app_ctx: AppContext, fake_registry: FakeComponent, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(updates, "default_post_update", lambda *_a: None)
    updates.check(app_ctx)
    fingerprint = fake_candidate().fingerprint
    requests = bridge.ComponentRequests(app_ctx, sleep=lambda _s: None, timeout=5)
    rid = requests.submit(
        "update", "admin", "tls:fake", version="2.0.0", fingerprint=fingerprint, reason="console"
    )
    with pytest.raises(UsageError, match="pending"):
        requests.submit("rollback", "admin", "tls:fake")

    def runner(ctx: AppContext, request: dict[str, Any], job: Any) -> dict[str, Any]:
        monkeypatch.setattr(
            updates,
            "apply_update",
            lambda *a, **k: _real_apply(
                *a, **{**k, "health_timeout": 0.05, "sleep": lambda _s: None, "post_update": None}
            ),
        )
        return bridge.run_request(ctx, request, job)

    result = bridge.apply_request(app_ctx, runner=runner)
    assert result["ok"], result
    assert fake_registry.calls[-1] == "healthy"
    lines: list[str] = []
    followed = requests.follow(rid, lines.append, lambda: False)
    assert followed["ok"]
    assert any("request" in line for line in lines)
    record = updates.records(app_ctx)[-1]
    assert record["source"] == "console"
    assert record["actor"] == "admin"


_real_apply = updates.apply_update


# -- timer ----------------------------------------------------------------------------------------
def test_timer_units_render(app_ctx: AppContext) -> None:
    service = timer.render(app_ctx, timer.CHECK_UNIT, python="/opt/venv/bin/python")
    assert "User=local-ai" in service
    assert "components check --notify" in service
    assert "/opt/venv/bin/python -m local_ai_infra.cli.main" in service
    assert "OnCalendar=" in timer.render(app_ctx, timer.CHECK_TIMER)
    root = timer.render(app_ctx, bridge.UPDATE_UNIT, python="/opt/venv/bin/python")
    assert "User=root" in root
    assert "components apply-request" in root
    with app_ctx.transaction("t") as tx:
        timer.install_units(app_ctx, tx)
    assert (app_ctx.paths.systemd_units / timer.CHECK_TIMER).exists()
    assert timer.timer_status(app_ctx)["installed"]


# -- CLI ------------------------------------------------------------------------------------------
@pytest.fixture
def cli(app_ctx: AppContext, fake_registry: FakeComponent, monkeypatch: pytest.MonkeyPatch) -> Any:

    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = app_ctx

    root.add_typer(cli_components.app, name="components")
    monkeypatch.setattr(updates, "default_post_update", lambda *_a: None)
    return root


def test_cli_check_list_show_update(cli: Any, app_ctx: AppContext, console_stream: Any) -> None:
    runner = CliRunner()
    out = runner.invoke(cli, ["components", "check", "--json"])
    assert out.exit_code == 0, out.output
    assert updates.component_updates_summary(app_ctx)["total"] == 1
    out = runner.invoke(cli, ["components", "list"])
    assert out.exit_code == 0, out.output
    assert "tls:fake" in console_stream.getvalue()
    out = runner.invoke(cli, ["components", "show", "tls:fake", "--changelog"])
    assert out.exit_code == 0, out.output
    assert "fake_linux_amd64.tar.gz" in console_stream.getvalue()
    out = runner.invoke(
        cli,
        [
            "components",
            "update",
            "tls:fake",
            "--yes",
            "--reason",
            "cli test",
            "--health-timeout",
            "5",
        ],
    )
    assert out.exit_code == 0, out.output
    assert updates.records(app_ctx)[-1]["reason"] == "cli test"
    out = runner.invoke(cli, ["components", "rollback", "tls:fake", "--yes"])
    assert out.exit_code == 0, out.output


def test_cli_unverified_needs_flag(
    cli: Any, fake_registry: FakeComponent, console_stream: Any
) -> None:
    fake_registry.candidates = [fake_candidate(verified=False)]
    runner = CliRunner()
    runner.invoke(cli, ["components", "check"])
    out = runner.invoke(cli, ["components", "update", "tls:fake", "--yes"])
    assert out.exit_code == 2
    assert "allow-unverified-download" in console_stream.getvalue()
