"""``local-ai time``: time zone and time synchronization (NTP) of the host.

* ``status``          time zone, NTP client, synchronization, warnings (read-only)
* ``list-timezones``  IANA zone names (``--filter``, ``--all`` with legacy aliases)
* ``plan``            what ``apply`` would change for the ``time:`` settings (read-only)
* ``apply``           apply the ``time:`` settings (root; what the installer runs)
* ``set-timezone``    change the time zone now (root; recorded in config.yaml)
* ``set-ntp``         set the NTP servers (``--server`` repeated) or ``--default`` (root)
* ``sync-now``        step the clock now (chrony ``makestep``; root, confirmation)

Exit codes: core/errors.py (0 OK, 2 usage, 3 unsupported, 4 precheck, 6 change rolled back,
12 permission, 13 conflict, 14 degraded: ``status`` found warnings).
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.timesync import bridge
from local_ai_infra.timesync.service import (
    apply_time,
    change_time,
    plan_time,
    sync_now,
    time_settings,
    time_status,
)
from local_ai_infra.timesync.zones import list_zones

app = typer.Typer(help="Time zone and time synchronization (NTP).", no_args_is_help=True)

JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable result on stdout.")]


def _json(app_ctx: AppContext, json_out: bool) -> None:
    if json_out:
        app_ctx.console.json_mode = True


def _when(epoch: Any) -> str:
    if not isinstance(epoch, int | float):
        return "-"
    return dt.datetime.fromtimestamp(float(epoch), dt.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _yes(value: Any) -> str:
    return "unknown" if value is None else ("yes" if value else "no")


@app.command()
def status(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Time zone, NTP client and synchronization state (read-only)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        data = time_status(app_ctx)
        tz, ntp = data["timezone"], data["ntp"]
        offset = ntp["offset_ms"]
        app_ctx.console.kv(
            "Date & time",
            {
                "local time": f"{tz['local_time']} {tz['abbreviation']} (UTC{tz['utc_offset']})",
                "time zone": f"{tz['name']}" + (" (DST)" if tz["dst"] else ""),
                "configured": data["configured_timezone"] or "keep the host's",
                "NTP client": ntp["client_label"] or "none",
                "synchronized": _yes(ntp["synchronized"]),
                "offset": "-" if offset is None else f"{offset:+.3f} ms",
                "source": ntp["source"] or "-",
                "stratum": ntp["stratum"] or "-",
                "last sync": _when(ntp["last_sync"]),
                "servers (local-ai)": ", ".join(ntp["servers"]) or "distribution defaults",
                "RTC in local time": _yes(data["rtc_local"]),
            },
        )
        for message in data["warnings"]:
            app_ctx.console.warn(message)
        app_ctx.console.result(data)
        exit_with(ExitCode.DEGRADED if data["warnings"] else ExitCode.OK)


@app.command("list-timezones")
def list_timezones(
    ctx: typer.Context,
    filter_text: Annotated[
        str | None, typer.Option("--filter", "-f", help="Case-insensitive substring.")
    ] = None,
    include_all: Annotated[
        bool, typer.Option("--all", help="Include legacy aliases (US/Eastern, Etc/GMT+1...).")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """IANA time zone names accepted by set-timezone."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    zones = list_zones(filter_text, include_all=include_all)
    if not app_ctx.console.json_mode:
        for zone in zones:
            typer.echo(zone)
    app_ctx.console.result({"timezones": zones})


@app.command()
def plan(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Steps that 'apply' would run for the time: settings (read-only)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        steps = plan_time(app_ctx, time_settings(app_ctx))
        for step in steps:
            (app_ctx.console.step if step.changes else app_ctx.console.skip)(step.description)
            if step.warning:
                app_ctx.console.warn(step.warning)
        app_ctx.console.result({"steps": [s.to_dict() for s in steps]})


@app.command()
def apply(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Apply the time: settings (time zone, NTP client and servers). Root."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        app_ctx.require_root("changing the time configuration")
        app_ctx.start_operation_log("time")
        steps = plan_time(app_ctx, time_settings(app_ctx))
        with app_ctx.transaction("time") as tx:
            apply_time(app_ctx, tx, steps)
        app_ctx.console.result({"ok": True, "op_id": tx.op_id,
                                "steps": [s.to_dict() for s in steps]})  # fmt: skip


@app.command("set-timezone")
def set_timezone(
    ctx: typer.Context,
    zone: Annotated[str, typer.Argument(help="IANA name, e.g. Europe/Paris (list-timezones).")],
    json_out: JsonOpt = False,
) -> None:
    """Change the time zone now (root). Recorded as time.timezone in config.yaml."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        app_ctx.require_root("changing the time zone")
        app_ctx.start_operation_log("time")
        app_ctx.console.result(change_time(app_ctx, timezone=zone))


@app.command("set-ntp")
def set_ntp(
    ctx: typer.Context,
    server: Annotated[
        list[str] | None,
        typer.Option("--server", "-s", help="NTP server host name or address (repeat)."),
    ] = None,
    default: Annotated[
        bool, typer.Option("--default", help="Use the distribution's default servers.")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Set the NTP servers of chrony / systemd-timesyncd (root)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        if not server and not default:
            from local_ai_infra.core.errors import UsageError  # noqa: PLC0415

            raise UsageError("give --server NAME (repeat) or --default")
        app_ctx.require_root("changing the NTP servers")
        app_ctx.start_operation_log("time")
        servers = [s for v in server or [] for s in v.split(",") if s.strip()]
        app_ctx.console.result(
            change_time(app_ctx, servers=servers or None, default_servers=default)
        )


@app.command("sync-now")
def sync_now_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Synchronize the clock now (chrony: makestep; timesyncd: restart). Root."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        app_ctx.require_root("stepping the clock")
        app_ctx.console.result(sync_now(app_ctx))


@app.command("apply-request", hidden=True)
def apply_request_cmd(ctx: typer.Context) -> None:
    """Run the pending console request (what local-ai-time-apply.service executes)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("applying a date & time request")
        result = bridge.apply_request(app_ctx)
        app_ctx.console.result(result)
        if not result.get("ok"):
            raise typer.Exit(int(ExitCode.FAILURE))
