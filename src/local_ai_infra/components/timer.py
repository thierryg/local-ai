"""Daily read-only check: ``local-ai-component-check.service`` + ``.timer``, and the root unit
of the console's privilege bridge (``local-ai-component-update.service``).

Why a dedicated timer instead of the security scan timer: the scan can be ``weekly`` or
``off`` (``security.scan_schedule``) while update checks must stay daily; a source outage
(GitHub rate limit, Hugging Face down) must not turn the scan unit red; and the scan unit's
``ReadWritePaths`` deliberately exclude everything but the security state. Both run as the
service account with the same hardening.

Installation belongs to ``local-ai install`` (installer, ``components.check.enabled``):
:func:`install_units` / :func:`remove_check_timer` are the functions it calls.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.bridge import UPDATE_UNIT
from local_ai_infra.runtimes import systemd

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

CHECK_UNIT = "local-ai-component-check.service"
CHECK_TIMER = "local-ai-component-check.timer"
_TEMPLATE_PYTHON = "/opt/local-ai/venv/bin/python"
_SHOW = ("ActiveState", "UnitFileState", "NextElapseUSecRealtime", "LastTriggerUSec", "Result")


def _unit_file(ctx: AppContext, name: str) -> Path:
    return ctx.paths.systemd_units / name


def render(ctx: AppContext, name: str, *, python: str | None = None) -> str:
    text = (systemd.templates_dir() / name).read_text(encoding="utf-8")
    exe = systemd.safe_value(python or sys.executable, "python interpreter")
    if name == CHECK_UNIT:
        server = ctx.settings.server
        user = systemd.safe_token(server.service_user, "service user")
        group = systemd.safe_token(server.service_group, "service group")
        text = text.replace("\nUser=local-ai\n", f"\nUser={user}\n").replace(
            "\nGroup=local-ai\n", f"\nGroup={group}\n"
        )
    return text.replace(_TEMPLATE_PYTHON, exe)


def install_units(ctx: AppContext, tx: Transaction) -> str | None:
    """Write the three units; enable the timer when ``components.check.enabled``."""
    changed = False
    names = (UPDATE_UNIT, CHECK_UNIT, CHECK_TIMER)
    for name in names:
        changed |= tx.write_file(_unit_file(ctx, name), render(ctx, name).encode(), mode=0o644)
    if changed:
        systemd.daemon_reload(tx)
    if not ctx.settings.components.check.enabled:
        return None
    result = systemd.activate(ctx, tx, CHECK_TIMER, changed=changed)
    systemd.report(ctx, CHECK_TIMER, result)
    return result


def remove_check_timer(ctx: AppContext, tx: Transaction) -> bool:
    paths = [_unit_file(ctx, n) for n in (CHECK_TIMER, CHECK_UNIT, UPDATE_UNIT)]
    if not any(p.exists() for p in paths):
        return False
    tx.run(["systemctl", "disable", "--now", CHECK_TIMER],
           undo=["systemctl", "enable", "--now", CHECK_TIMER],
           description=f"disable {CHECK_TIMER}", check=False)  # fmt: skip
    for path in paths:
        tx.remove_file(path)
    systemd.daemon_reload(tx)
    return True


def timer_status(ctx: AppContext) -> dict[str, Any]:
    installed = _unit_file(ctx, CHECK_TIMER).exists()
    status: dict[str, Any] = {
        "installed": installed,
        "enabled": ctx.settings.components.check.enabled,
    }
    if installed:
        argv = ["systemctl", "show", CHECK_TIMER, *(f"--property={p}" for p in _SHOW)]
        result = ctx.cmd.run(argv, mutating=False, check=False)
        if result.ok:
            status["timer"] = dict(
                line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
            )
    return status


__all__ = [
    "CHECK_TIMER",
    "CHECK_UNIT",
    "install_units",
    "remove_check_timer",
    "render",
    "timer_status",
]
