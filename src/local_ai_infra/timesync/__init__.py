"""Time zone and time synchronization (NTP) of the host.

See ``docs/administration/time.md``. Public API::

    from local_ai_infra.timesync import (
        plan_time, apply_time, verify_time, time_status, display_timezone,
        PlannedTimeStep, TimeCheck,
    )

    plan = plan_time(ctx, ctx.settings.time)          # read-only
    with ctx.transaction("install") as tx:
        apply_time(ctx, tx, plan)                     # journaled, undoable
    checks = verify_time(ctx)                         # doctor
    status = time_status(ctx)                         # JSON: console, chat, CLI
    tz = display_timezone(ctx)                        # ZoneInfo for rendering timestamps
"""

from __future__ import annotations

from local_ai_infra.timesync.display import display_timezone, install_template_globals, time_badge
from local_ai_infra.timesync.model import HostTime, NtpSample, PlannedTimeStep, TimeCheck
from local_ai_infra.timesync.service import (
    apply_time,
    change_time,
    plan_time,
    sync_now,
    time_status,
    verify_time,
)

__all__ = [
    "HostTime",
    "NtpSample",
    "PlannedTimeStep",
    "TimeCheck",
    "apply_time",
    "change_time",
    "display_timezone",
    "install_template_globals",
    "plan_time",
    "sync_now",
    "time_badge",
    "time_status",
    "verify_time",
]
