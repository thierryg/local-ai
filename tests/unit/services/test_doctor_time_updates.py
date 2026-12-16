"""``local-ai doctor`` sections ``time`` (timesync.time_status) and ``updates``
(updates.status.updates_status). Probes faked, read-only."""

from __future__ import annotations

from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.services.doctor import FAIL, OK, SKIP, WARN, run_doctor
from tests.unit.services.test_doctor import by, probes, write_config


def _run(app_ctx: AppContext, section: str, **over: Any) -> list[Any]:
    write_config(app_ctx.paths.root)
    report = run_doctor(app_ctx, sections=[section], probes=probes(**over))
    return by(report, section)


def _time(*checks: dict[str, Any]) -> dict[str, Any]:
    return {"timezone": {"name": "Europe/Paris"}, "checks": list(checks), "warnings": []}


def test_time_checks_map_to_doctor_levels(app_ctx: AppContext) -> None:
    status = _time(
        {"name": "timezone", "status": "ok", "message": "time zone Europe/Paris"},
        {"name": "sync", "status": "warn", "message": "the clock is not synchronized",
         "hint": "timedatectl timesync-status"},
        {"name": "offset", "status": "warn", "message": "clock offset +250 ms above 100 ms"},
        {"name": "rtc", "status": "warn", "message": "the RTC is in local time"},
        {"name": "ntp-client", "status": "fail", "message": "no NTP client"},
        {"name": "leap", "status": "info", "message": "synchronization state unknown"},
    )  # fmt: skip
    checks = {c.name: c for c in _run(app_ctx, "time", time_status=lambda ctx: status)}
    assert checks["timezone"].status == OK
    assert checks["sync"].status == WARN
    assert checks["sync"].remediation == "timedatectl timesync-status"
    assert checks["offset"].status == WARN
    assert checks["rtc"].status == WARN
    assert checks["ntp-client"].status == FAIL
    assert checks["leap"].status == SKIP


def test_time_without_checks_reports_the_zone(app_ctx: AppContext) -> None:
    checks = _run(app_ctx, "time", time_status=lambda ctx: _time())
    assert [(c.name, c.status, c.detail) for c in checks] == [
        ("timezone", OK, "time zone Europe/Paris")
    ]


def test_time_module_absent_is_skipped(app_ctx: AppContext) -> None:
    checks = _run(app_ctx, "time", time_status=lambda ctx: None)
    assert [(c.status, c.detail) for c in checks] == [(SKIP, "time module not installed")]


def test_updates_checks_map_to_doctor_levels(app_ctx: AppContext) -> None:
    status = {
        "enabled": True,
        "mode": "security",
        "checks": [
            {"name": "mode", "status": "ok", "detail": "security via unattended-upgrades",
             "remediation": ""},
            {"name": "reboot", "status": "warn", "detail": "reboot required for 9 days",
             "remediation": "reboot in a maintenance window"},
            {"name": "last run", "status": "fail", "detail": "run x failed",
             "remediation": "console /admin/updates"},
            {"name": "mechanism", "status": "skip", "detail": "detect only", "remediation": ""},
        ],
        "warnings": [],
    }  # fmt: skip
    checks = {c.name: c for c in _run(app_ctx, "updates", updates_status=lambda ctx: status)}
    assert checks["mode"].status == OK
    assert checks["reboot"].status == WARN
    assert checks["reboot"].remediation == "reboot in a maintenance window"
    assert checks["last run"].status == FAIL
    assert checks["mechanism"].status == SKIP


def test_updates_module_absent_is_skipped(app_ctx: AppContext) -> None:
    checks = _run(app_ctx, "updates", updates_status=lambda ctx: None)
    assert [(c.status, c.detail) for c in checks] == [(SKIP, "updates module not installed")]
