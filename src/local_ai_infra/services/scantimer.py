"""Scheduled vulnerability scan: ``local-ai-security-scan.service`` + ``.timer``.

The timer runs ``local-ai security scan`` (``security.scan_schedule``: daily, weekly or off)
as the service account, like the console's on-demand scan. The scan sends the CVE alert
e-mails itself (:mod:`local_ai_infra.notify.cve`), so the timer is what makes them periodic.

Installed by ``local-ai install`` when the security module is present (``--no-security-scan-
timer`` to skip), removed by ``local-ai uninstall`` and by ``scan_schedule: off``; reported by
``local-ai doctor`` (section ``security``).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.runtimes import systemd

SCAN_UNIT = "local-ai-security-scan.service"
SCAN_TIMER = "local-ai-security-scan.timer"
SECURITY_MODULE = "local_ai_infra.security.scan"
SCHEDULES = ("daily", "weekly", "off")
# Night time, spread over 2 h by RandomizedDelaySec (feeds are not hit by every host at once).
ON_CALENDAR = {"daily": "*-*-* 03:30:00", "weekly": "Sun *-*-* 03:30:00"}
_TEMPLATE_PYTHON = "/opt/local-ai/venv/bin/python"
_TEMPLATE_CALENDAR = "OnCalendar=*-*-* 03:30:00"
_SHOW_TIMER = ("ActiveState", "UnitFileState", "NextElapseUSecRealtime", "LastTriggerUSec")
_SHOW_SERVICE = ("Result", "ExecMainStatus", "ExecMainExitTimestamp", "ActiveState")


def _unit_file(ctx: AppContext, name: str) -> Path:
    # Fixed names (runtimes.systemd.unit_path only accepts .service units).
    return ctx.paths.systemd_units / name


def security_module_present() -> bool:
    """The optional security module (scanner) is installed with this tool."""
    try:
        return importlib.util.find_spec(SECURITY_MODULE) is not None
    except (ImportError, ValueError):
        return False


def render_service(ctx: AppContext, *, python: str | None = None) -> str:
    server = ctx.settings.server
    text = (systemd.templates_dir() / SCAN_UNIT).read_text(encoding="utf-8")
    user = systemd.safe_token(server.service_user, "service user")
    group = systemd.safe_token(server.service_group, "service group")
    exe = systemd.safe_value(python or sys.executable, "python interpreter")
    return (
        text.replace(_TEMPLATE_PYTHON, exe)
        .replace("\nUser=local-ai\n", f"\nUser={user}\n")
        .replace("\nGroup=local-ai\n", f"\nGroup={group}\n")
    )


def render_timer(schedule: str) -> str:
    if schedule not in ON_CALENDAR:
        raise ValueError(f"no timer for scan_schedule {schedule!r}")
    text = (systemd.templates_dir() / SCAN_TIMER).read_text(encoding="utf-8")
    return text.replace(_TEMPLATE_CALENDAR, f"OnCalendar={ON_CALENDAR[schedule]}").replace(
        "vulnerability scan (daily)", f"vulnerability scan ({schedule})"
    )


def install_scan_timer(ctx: AppContext, tx: Transaction, schedule: str) -> str:
    """Write both units and enable the timer (journaled). Returns the activation result."""
    changed = False
    for name, text in ((SCAN_UNIT, render_service(ctx)), (SCAN_TIMER, render_timer(schedule))):
        changed |= tx.write_file(_unit_file(ctx, name), text.encode(), mode=0o644)
    if changed:
        systemd.daemon_reload(tx)
    result = systemd.activate(ctx, tx, SCAN_TIMER, changed=changed)
    systemd.report(ctx, SCAN_TIMER, result)
    return result


def remove_scan_timer(ctx: AppContext, tx: Transaction) -> bool:
    """Disable the timer and remove both units (``scan_schedule: off``). False: none present."""
    paths = [_unit_file(ctx, name) for name in (SCAN_TIMER, SCAN_UNIT)]
    if not any(p.exists() for p in paths):
        return False
    tx.run(
        ["systemctl", "disable", "--now", SCAN_TIMER],
        undo=["systemctl", "enable", "--now", SCAN_TIMER],
        description=f"disable {SCAN_TIMER}",
        check=False,
    )
    for path in paths:
        tx.remove_file(path)
    systemd.daemon_reload(tx)
    return True


def _show(ctx: AppContext, unit: str, props: tuple[str, ...]) -> dict[str, str]:
    argv = ["systemctl", "show", unit, *(f"--property={p}" for p in props)]
    result = ctx.cmd.run(argv, mutating=False, check=False)
    if not result.ok:
        return {}
    out: dict[str, str] = {}
    for line in result.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def timer_status(ctx: AppContext) -> dict[str, Any]:
    """Installed or not, schedule, next/last run, last result and the last stored scan."""
    from local_ai_infra.security.store import read_pointers  # noqa: PLC0415 - optional module

    installed = _unit_file(ctx, SCAN_TIMER).exists()
    status: dict[str, Any] = {
        "installed": installed,
        "schedule": ctx.settings.security.scan_schedule,
        "timer": _show(ctx, SCAN_TIMER, _SHOW_TIMER) if installed else {},
        "service": _show(ctx, SCAN_UNIT, _SHOW_SERVICE) if installed else {},
    }
    scan = read_pointers(ctx.paths).get("scan")
    status["last_scan"] = scan if isinstance(scan, dict) else None
    return status
