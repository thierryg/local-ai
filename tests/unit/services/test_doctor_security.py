"""``local-ai doctor`` section ``security``: scheduled scan (timer, last run, last scan) and
CVE alert e-mails (notify.cve.status). Probes faked, read-only."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.notify.cve import NO_RECIPIENT_WARNING
from local_ai_infra.services.doctor import OK, SKIP, WARN, run_doctor
from tests.unit.services.test_doctor import by, probes, write_config

NOW = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.UTC).timestamp()
FRESH = "2026-12-15T03:40:00Z"
ALERTS_OK: dict[str, Any] = {"enabled": True, "smtp": True, "recipients": 2,
                             "min_severity": "high", "warnings": []}  # fmt: skip


def _timer(**over: Any) -> dict[str, Any]:
    status: dict[str, Any] = {
        "installed": True,
        "schedule": "daily",
        "timer": {"ActiveState": "active", "NextElapseUSecRealtime": "Wed 2026-12-16 03:47"},
        "service": {"Result": "success", "ExecMainStatus": "0"},
        "last_scan": {"created_at": FRESH, "status": "ok", "totals": {"critical": 0}},
    }
    status.update(over)
    return status


def _checks(app_ctx: AppContext, timer: Any, alerts: dict[str, Any] | None = None) -> list[Any]:
    write_config(app_ctx.paths.root)
    report = run_doctor(
        app_ctx,
        sections=["security"],
        probes=probes(scan_timer=lambda ctx: timer, cve_status=lambda ctx: alerts or ALERTS_OK,
                      now=lambda: NOW),
    )  # fmt: skip
    return by(report, "security")


def _one(checks: list[Any], name: str) -> Any:
    return next(c for c in checks if c.name == name)


def test_healthy(app_ctx: AppContext) -> None:
    checks = _checks(app_ctx, _timer())
    assert {c.status for c in checks} == {OK}
    assert "daily" in _one(checks, "scheduled scan").detail
    assert "2 recipient(s)" in _one(checks, "CVE alert e-mails").detail


def test_security_module_absent(app_ctx: AppContext) -> None:
    checks = _checks(app_ctx, None)
    assert [(c.name, c.status) for c in checks] == [("vulnerability scan", SKIP)]


@pytest.mark.parametrize(
    ("timer", "fragment"),
    [
        (_timer(installed=False), "timer not installed"),
        (_timer(timer={"ActiveState": "inactive"}), "inactive"),
        (_timer(service={"Result": "exit-code", "ExecMainStatus": "1"}), "last run failed"),
    ],
)
def test_timer_problems(app_ctx: AppContext, timer: dict[str, Any], fragment: str) -> None:
    check = _one(_checks(app_ctx, timer), "scheduled scan")
    assert check.status == WARN
    assert fragment in check.detail
    assert check.remediation


def test_schedule_off_is_ok(app_ctx: AppContext) -> None:
    check = _one(_checks(app_ctx, _timer(installed=False, schedule="off")), "scheduled scan")
    assert check.status == OK
    assert "off" in check.detail


def test_no_scan_and_stale_scan(app_ctx: AppContext) -> None:
    assert _one(_checks(app_ctx, _timer(last_scan=None)), "last scan").status == WARN
    old = {"created_at": "2026-12-01T03:40:00Z", "status": "ok", "totals": {}}
    check = _one(_checks(app_ctx, _timer(last_scan=old)), "last scan")
    assert check.status == WARN
    assert "days old" in check.detail
    weekly = _checks(
        app_ctx, _timer(schedule="weekly", last_scan={**old, "created_at": "2026-12-10T03:00:00Z"})
    )
    assert _one(weekly, "last scan").status == OK


def test_alerts_without_recipient_warn_with_hint(app_ctx: AppContext) -> None:
    alerts = {**ALERTS_OK, "recipients": 0, "warnings": [NO_RECIPIENT_WARNING]}
    checks = _checks(app_ctx, _timer(), alerts)
    check = _one(checks, "CVE alert e-mails")
    assert check.status == WARN
    assert check.detail == NO_RECIPIENT_WARNING
    assert "local-ai security alerts admin-email" in check.remediation
    assert not [c for c in checks if c.name == "CVE alert warning"]  # not listed twice


def test_alert_warnings_listed(app_ctx: AppContext) -> None:
    failed = "The last CVE alert e-mail failed (2026-12-15T03:41:00Z): timeout."
    checks = _checks(app_ctx, _timer(), {**ALERTS_OK, "warnings": [failed]})
    warning = _one(checks, "CVE alert warning")
    assert warning.status == WARN
    assert warning.detail == failed


def test_alerts_disabled_skip(app_ctx: AppContext) -> None:
    alerts = {"enabled": False, "smtp": False, "recipients": 0, "warnings": []}
    check = _one(_checks(app_ctx, _timer(), alerts), "CVE alert e-mails")
    assert check.status == SKIP
    assert "SMTP" in check.detail
