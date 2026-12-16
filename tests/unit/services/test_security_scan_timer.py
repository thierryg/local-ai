"""Scheduled vulnerability scan: unit rendering, installer (install, opt-out, module absent,
schedule off), uninstall component ``security``, status read by the doctor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.services import scantimer
from local_ai_infra.services.scantimer import SCAN_TIMER, SCAN_UNIT
from local_ai_infra.services.uninstall import Uninstaller
from local_ai_infra.settings.security import SecuritySettings
from tests.conftest import FakeRunner
from tests.unit.services.conftest import Harness

UNITS = "etc/systemd/system"


def _tx(ctx: AppContext) -> Transaction:
    return Transaction(ctx.paths, ctx.console, ctx.cmd, name="test", dry_run=ctx.dry_run)


def test_service_runs_the_scan_as_the_service_account(app_ctx: AppContext) -> None:
    text = scantimer.render_service(app_ctx, python="/opt/venv/bin/python")
    assert "\nUser=local-ai\nGroup=local-ai\n" in text
    assert (
        "ExecStart=/opt/venv/bin/python -m local_ai_infra.cli.main --no-color security scan" in text
    )
    assert "SuccessExitStatus=14" in text  # findings above --fail-on: run succeeded
    assert "ProtectSystem=strict" in text
    assert "CapabilityBoundingSet=\n" in text
    assert "ReadWritePaths=/var/lib/local-ai/security" in text


@pytest.mark.parametrize(
    ("schedule", "calendar"), [("daily", "*-*-* 03:30:00"), ("weekly", "Sun *-*-* 03:30:00")]
)
def test_timer_schedule(schedule: str, calendar: str) -> None:
    text = scantimer.render_timer(schedule)
    assert f"\nOnCalendar={calendar}\n" in text
    assert "Persistent=true" in text
    assert "RandomizedDelaySec=" in text
    assert f"({schedule})" in text


def test_timer_off_has_no_unit() -> None:
    with pytest.raises(ValueError, match="off"):
        scantimer.render_timer("off")


def test_installer_installs_and_enables_the_timer(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",))
    assert (harness.root / UNITS / SCAN_UNIT).exists()
    timer = harness.root / UNITS / SCAN_TIMER
    assert "OnCalendar=*-*-* 03:30:00" in timer.read_text()
    assert ("systemctl", "enable", "--now", SCAN_TIMER) in harness.runner.calls
    assert report.components["security-scan"] == "daily"
    plan = [s for s in report.plan if s.item == SCAN_TIMER]
    assert [s.action for s in plan] == ["write+enable"]
    for rel in ("var/lib/local-ai/security", "var/cache/local-ai/security"):
        assert (harness.root / rel).stat().st_mode & 0o777 == 0o750


def test_installer_option_skips_the_timer(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",), no_security_scan_timer=True)
    assert not (harness.root / UNITS / SCAN_TIMER).exists()
    assert "security-scan" not in report.components


def test_installer_without_security_module(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scantimer, "security_module_present", lambda: False)
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    assert not (harness.root / UNITS / SCAN_TIMER).exists()


def test_installer_weekly_then_off(harness: Harness) -> None:
    config = harness.root / "etc/local-ai/config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("security:\n  scan_schedule: weekly\n")
    harness.first_run_script()
    harness.run(harness.make_ctx(force=True), models=("org/tiny-model",))
    timer = harness.root / UNITS / SCAN_TIMER
    assert "OnCalendar=Sun *-*-* 03:30:00" in timer.read_text()
    config.write_text(config.read_text().replace("weekly", "off"))
    harness.installed_script()
    harness.run(harness.make_ctx(force=True), models=("org/tiny-model",))
    assert not timer.exists()
    assert not (harness.root / UNITS / SCAN_UNIT).exists()
    assert ("systemctl", "disable", "--now", SCAN_TIMER) in harness.runner.calls


def test_remove_is_journaled(app_ctx: AppContext) -> None:
    with _tx(app_ctx) as tx:
        scantimer.install_scan_timer(app_ctx, tx, "daily")
    timer = app_ctx.paths.root / UNITS / SCAN_TIMER
    assert timer.exists()
    tx = _tx(app_ctx)
    with tx:
        assert scantimer.remove_scan_timer(app_ctx, tx)
        assert not timer.exists()
        tx.rollback()
    assert timer.exists()  # rolled back
    with _tx(app_ctx) as tx:
        assert scantimer.remove_scan_timer(app_ctx, tx)
    with _tx(app_ctx) as tx:
        assert not scantimer.remove_scan_timer(app_ctx, tx)


def test_uninstall_security_component(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    state = harness.root / "var/lib/local-ai/security/cve-alerts.json"
    state.write_text("{}\n")
    report = Uninstaller(harness.make_ctx(), tuning_revert=lambda ctx, tx: []).run(["security"])
    assert not (harness.root / UNITS / SCAN_TIMER).exists()
    assert not (harness.root / UNITS / SCAN_UNIT).exists()
    assert state.exists()  # reports and alert state are kept
    kept = [s.target for s in report.steps if s.component == "security" and s.kind == "keep"]
    assert any("cve-alerts" in k or "/var/lib/local-ai/security" in k for k in kept)


def test_timer_status(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    assert scantimer.timer_status(app_ctx)["installed"] is False
    with _tx(app_ctx) as tx:
        scantimer.install_scan_timer(app_ctx, tx, "daily")
    shown = "ActiveState=active\nNextElapseUSecRealtime=Wed 2026-12-16 03:47:00 UTC\n"
    fake_runner.script[("systemctl", "show", SCAN_TIMER)] = (0, shown, "")
    fake_runner.script[("systemctl", "show", SCAN_UNIT)] = (
        0, "Result=success\nExecMainStatus=14\n", "")  # fmt: skip
    pointers = app_ctx.paths.state / "security" / "latest.json"
    pointers.parent.mkdir(parents=True)
    scan = {"created_at": "2026-12-15T03:40:00Z", "status": "warn", "totals": {"high": 1}}
    pointers.write_text(json.dumps({"scan": scan}))
    status = scantimer.timer_status(app_ctx)
    assert status["installed"] is True
    assert status["schedule"] == "daily"
    assert status["timer"]["ActiveState"] == "active"
    assert status["service"] == {"Result": "success", "ExecMainStatus": "14"}
    assert status["last_scan"]["totals"] == {"high": 1}


def test_units_are_packaged() -> None:
    root = Path(__file__).resolve().parents[3]
    for name in (SCAN_UNIT, SCAN_TIMER):
        assert (root / "systemd" / name).is_file()


def test_unquoted_yaml_off() -> None:
    assert SecuritySettings.model_validate({"scan_schedule": False}).scan_schedule == "off"
    assert SecuritySettings().scan_schedule == "daily"
