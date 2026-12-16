"""Status of the automatic updates (CLI, console, JSON API) and the doctor contribution.

Read-only and unprivileged: works as the console user (``local-ai``). The pending counts
come from the last refresh or run (``pending.json``); "reboot required" is probed live when
the native probe works without root, else taken from the last run.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n.catalog import N_
from local_ai_infra.updates import store
from local_ai_infra.updates.backends import Mechanism, backend_for
from local_ai_infra.updates.config import UPDATE_TIMER, UPDATE_UNIT, effective_settings

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext

NO_RUN_HOURS = 48
OK, WARN, FAIL = "ok", "warn", "fail"


def _show(ctx: AppContext, unit: str, props: tuple[str, ...]) -> dict[str, str]:
    argv = ["systemctl", "show", unit, *(f"--property={p}" for p in props)]
    result = ctx.cmd.run(argv, mutating=False, check=False, timeout=30)
    out: dict[str, str] = {}
    if result.ok:
        for line in result.stdout.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                out[key.strip()] = value.strip()
    return out


def status(ctx: AppContext, *, live: bool = True) -> dict[str, Any]:
    backend = backend_for(ctx)
    error = None
    try:
        settings = effective_settings(ctx)
    except LocalAIError as exc:
        from local_ai_infra.settings.updates import UpdatesSettings  # noqa: PLC0415

        settings, error = UpdatesSettings(), exc.message
    state = store.load_state(ctx.paths)
    pending = store.read_json(store.pending_file(ctx.paths)) or {}
    installed = ctx.paths.systemd_units.joinpath(UPDATE_TIMER).exists()
    timer = (
        _show(
            ctx,
            UPDATE_TIMER,
            ("ActiveState", "UnitFileState", "NextElapseUSecRealtime", "LastTriggerUSec"),
        )
        if installed
        else {}
    )
    service = _show(ctx, UPDATE_UNIT, ("ActiveState", "Result")) if installed else {}
    reboot: dict[str, Any] = {
        "required": None,
        "reason": "",
        "since": state.get("reboot_required_since"),
    }
    if live and backend.mechanism is not Mechanism.DETECT_ONLY:
        try:
            required, reason = backend.reboot_required()
            reboot.update(required=required, reason=reason)
        except LocalAIError as exc:
            reboot["reason"] = exc.message
    last = state.get("last")
    if reboot["required"] is None and isinstance(last, dict):
        reboot["required"] = last.get("reboot_required")
    return {
        "mechanism": backend.mechanism.value,
        "distribution": backend.distro.pretty_name,
        "tier": backend.distro.tier.value,
        "note": backend.note(),
        "tool_installed": backend.tool_installed(),
        "package": backend.package,
        "settings": settings.model_dump(mode="json"),
        "settings_error": error,
        "holds": backend.holds(settings),
        "installed": installed,
        "timer": timer,
        "next_run": timer.get("NextElapseUSecRealtime") or None,
        "running": service.get("ActiveState") in ("activating", "active"),
        "last": last,
        "last_success": state.get("last_success"),
        "alert": state.get("alert"),
        "reboot": reboot,
        "pending": {
            k: pending.get(k)
            for k in ("refreshed", "total", "security", "held", "security_held", "error")
        },
        "held_security": state.get("held_security") or [],
        "held_security_since": state.get("held_security_since"),
        "native_timers_disabled": state.get("native_timers_disabled") or [],
        "recovery": backend.recovery(),
    }


def _age_hours(text: Any, now: dt.datetime) -> float | None:
    moment = store.parse_iso(text)
    return None if moment is None else (now - moment).total_seconds() / 3600


def updates_status(ctx: AppContext, *, now: dt.datetime | None = None) -> dict[str, Any]:
    """Doctor contribution: ``{"enabled", "mode", "mechanism", "checks": [...], "warnings"}``.

    Each check is ``{"name", "status": ok|warn|fail|skip, "detail", "remediation"}``."""
    moment = now or dt.datetime.now(dt.UTC)
    info = status(ctx, live=False)
    settings = info["settings"]
    checks: list[dict[str, str]] = []

    def add(name: str, level: str, detail: str, fix: str = "") -> None:
        checks.append({"name": name, "status": level, "detail": detail, "remediation": fix})

    if info["mechanism"] == Mechanism.DETECT_ONLY.value:
        add("mechanism", "skip", info["note"] or "no supported mechanism")
        return {
            "enabled": False,
            "mode": settings["mode"],
            "mechanism": info["mechanism"],
            "checks": checks,
            "warnings": [],
        }
    if info["settings_error"]:
        add("settings", FAIL, info["settings_error"], "fix updates: in config.yaml or updates.yaml")
    if settings["mode"] == "off":
        add(
            "mode",
            WARN,
            "automatic updates are off (updates.mode: off)",
            "set updates.mode to security (console /admin/updates)",
        )
    else:
        add("mode", OK, f"{settings['mode']} via {info['mechanism']}")
    if not info["installed"]:
        add("timer", WARN, f"{UPDATE_TIMER} is not installed", "sudo local-ai install")
    alert = info.get("alert")
    last = info.get("last") or {}
    if alert:
        add(
            "last run",
            FAIL,
            f"run {alert.get('id')} failed: {alert.get('message')}",
            "console /admin/updates (what changed, recovery); journalctl -u local-ai-update",
        )
    elif last.get("result") == "aborted":
        add(
            "last run",
            WARN,
            f"run {last.get('id')} aborted by a pre-check: " + "; ".join(last.get("errors") or []),
            "local-ai updates show " + str(last.get("id")),
        )
    elif last:
        add("last run", OK, f"{last.get('result')} at {last.get('finished')}")
    if settings["mode"] != "off" and info["installed"]:
        age = _age_hours(info.get("last_success"), moment)
        if age is None or age > NO_RUN_HOURS:
            add(
                "schedule",
                WARN,
                "no successful run for more than 48 h" if age else "never run successfully",
                "systemctl list-timers local-ai-update.timer; journalctl -u local-ai-update",
            )
    since = _age_hours(info["reboot"].get("since"), moment)
    if since is not None and since > settings["reboot_warning_days"] * 24:
        add(
            "reboot",
            WARN,
            f"reboot required for {since / 24:.0f} days "
            f"({info['reboot'].get('reason') or 'updates installed'})",
            "reboot in a maintenance window (console: Reboot now)",
        )
    held_since = _age_hours(info.get("held_security_since"), moment)
    if held_since is not None and held_since > settings["hold_warning_days"] * 24:
        add(
            "holds",
            WARN,
            f"held packages have had security updates for {held_since / 24:.0f} "
            "days: " + ", ".join(info["held_security"][:10]),
            "update them in a maintenance window (console: Update held package)",
        )
    if not info["tool_installed"] and settings["mode"] in ("security", "all"):
        add("tool", FAIL, f"{info['package']} is not installed", "sudo local-ai install")
    warnings = [c["detail"] for c in checks if c["status"] in (WARN, FAIL)]
    return {
        "enabled": settings["mode"] != "off",
        "mode": settings["mode"],
        "mechanism": info["mechanism"],
        "checks": checks,
        "warnings": warnings,
    }


def banner(ctx: AppContext) -> dict[str, Any] | None:
    """Red banner while the last run failed (cleared by the next successful run)."""
    alert = store.load_state(ctx.paths).get("alert")
    if not isinstance(alert, dict):
        return None
    return {
        "level": "CRITICAL",
        "kind": "error",
        # Catalog key + params: the console translates it (webadmin.app.updates_banner).
        "message": N_("OS updates failed (run %(run)s): %(message)s"),
        "params": {"run": str(alert.get("id")), "message": str(alert.get("message"))},
        "href": f"/admin/updates/history/{alert.get('id')}",
    }


__all__ = ["banner", "status", "updates_status"]
