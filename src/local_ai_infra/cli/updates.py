# ruff: noqa: PLC0415 - the subsystem is imported lazily (fast CLI start)
"""``local-ai updates``: daily automatic OS updates (docs/administration/updates.md).

The CLI and the console share one policy (``updates:`` of config.yaml, overridden by
``/etc/local-ai/updates.yaml``) and one execution path (:func:`local_ai_infra.updates.run_update`):
``local-ai-update.service`` runs ``local-ai updates run --unit``.
"""

from __future__ import annotations

from typing import Annotated, Any

import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import DryRunOpt, JsonOpt, apply_local_flags
from local_ai_infra.core.errors import ExitCode, UsageError

app = typer.Typer(
    help="Daily automatic OS updates (native mechanism, safety wrapper).", no_args_is_help=True
)


@app.command("status")
def status_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Mechanism, policy, holds, next and last run, reboot, pending updates."""
    from local_ai_infra.updates import get_status, updates_status

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        info = get_status(app_ctx)
        doctor = updates_status(app_ctx)
        s, last, pending = info["settings"], info.get("last") or {}, info["pending"]
        app_ctx.console.kv(
            "OS updates",
            {
                "distribution": f"{info['distribution']} ({info['tier']})",
                "mechanism": info["mechanism"]
                + ("" if info["tool_installed"] else " (NOT installed)"),
                "mode": s["mode"],
                "schedule": f"daily {s['schedule']} + up to {s['random_delay_minutes']} min",
                "holds": ", ".join(info["holds"]) or "none",
                "reboot policy": s["reboot"],
                "notify": s["notify"],
                "timer installed": info["installed"],
                "next run": info["next_run"] or "-",
                "last run": (f"{last.get('result')} ({last.get('finished')})" if last else "never"),
                "reboot required": info["reboot"].get("required"),
                "pending (last refresh)": (
                    f"{pending.get('total')} total, {pending.get('security')} security, "
                    f"{pending.get('held')} held ({pending.get('refreshed') or 'never'})"
                ),
            },
        )
        if info["note"]:
            app_ctx.console.info(info["note"])
        for warning in doctor["warnings"]:
            app_ctx.console.warn(warning)
        app_ctx.console.result({"ok": True, "status": info, "doctor": doctor})


@app.command("plan")
def plan_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """What 'configure' (and the installer) would change on this host (read-only)."""
    from local_ai_infra.updates import plan_updates

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        plan = plan_updates(app_ctx)
        app_ctx.console.table(
            "Planned changes",
            ("Kind", "Target", "Description"),
            [(c.kind, c.target, c.description) for c in plan],
        )
        app_ctx.console.result({"ok": True, "plan": [c.to_dict() for c in plan]})


def _print_report(app_ctx: Any, report: dict[str, Any]) -> None:
    pkgs = report.get("packages") or {}
    rows = [
        (p["name"], p.get("from", "-"), p.get("to", "-"))
        for k in ("upgraded", "installed", "removed")
        for p in pkgs.get(k) or []
    ]
    if rows:
        app_ctx.console.table("Packages changed", ("Package", "From", "To"), rows)
    reboot = report.get("reboot") or {}
    app_ctx.console.kv(
        f"Run {report.get('id')}",
        {
            "result": report.get("result"),
            "scope": report.get("scope"),
            "mode": report.get("mode"),
            "mechanism": report.get("mechanism"),
            "duration (s)": report.get("duration_s"),
            "pending": report.get("pending"),
            "advisories": ", ".join(report.get("advisories") or [])[:300] or "-",
            "reboot": (
                f"{reboot.get('required')} {reboot.get('reason') or ''} [{reboot.get('action')}]"
            ),
            "e-mail": (report.get("email") or {}).get("status"),
            "CVE re-scan": report.get("rescan"),
            "log": report.get("log"),
        },
    )
    for error in report.get("errors") or []:
        app_ctx.console.fail(error)


@app.command("run")
def run_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    dry_run: DryRunOpt = False,
    scope: Annotated[
        str, typer.Option("--scope", help="default (policy) | security | all | packages")
    ] = "default",
    package: Annotated[
        list[str] | None, typer.Option("--package", "-p", help="With --scope packages (repeat).")
    ] = None,
    allow_held: Annotated[
        bool, typer.Option("--allow-held", help="Allow held packages (GPU stack, kernel).")
    ] = False,
    unit: Annotated[
        bool, typer.Option("--unit", hidden=True, help="Started by local-ai-update.service.")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Run the updates now (pre-checks, native updater, post-checks, report, e-mail)."""
    from local_ai_infra.updates import bridge
    from local_ai_infra.updates.run import RunOptions, run_update

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        options: RunOptions | None = None
        if unit:
            app_ctx.require_root("the updates run")
            options = bridge.consume_run_request(app_ctx) or RunOptions(trigger="timer")
        else:
            if scope == "packages" and not package:
                raise UsageError("--scope packages needs --package NAME")
            options = RunOptions(
                dry_run=dry_run,
                trigger="cli",
                actor="cli",
                scope=scope,
                packages=tuple(package or ()),
                allow_held=allow_held,
            )
            if not dry_run:
                app_ctx.require_root("installing updates")
                app_ctx.start_operation_log("updates")
        report = run_update(app_ctx, options=options)
        if unit:
            bridge.finish_run_request(app_ctx, options, report)
        _print_report(app_ctx, report)
        ok = report.get("result") in (
            "ok",
            "no-change",
            "notify",
            "dry-run",
            "skipped",
            "unsupported",
        )
        app_ctx.console.result({"ok": ok, "report": report})
        if not ok:
            raise typer.Exit(
                int(
                    ExitCode.ABORTED
                    if report.get("result") in ("aborted", "refused")
                    else ExitCode.FAILURE
                )
            )


@app.command("history")
def history_cmd(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 20,
    json_out: JsonOpt = False,
) -> None:
    """Past runs (newest first)."""
    from local_ai_infra.updates import store

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        runs = store.list_reports(app_ctx.paths, limit)
        app_ctx.console.table(
            "Update runs",
            ("ID", "Started", "Trigger", "Scope", "Result", "Changed", "Reboot"),
            [
                (
                    r["id"],
                    r["started"],
                    r["trigger"],
                    r["scope"],
                    r["result"],
                    r["changed"],
                    r["reboot_required"],
                )
                for r in runs
            ],
        )
        app_ctx.console.result({"ok": True, "runs": runs})


@app.command("show")
def show_cmd(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(metavar="ID")],
    json_out: JsonOpt = False,
) -> None:
    """One run: what changed, checks, reboot, e-mail."""
    from local_ai_infra.updates import store

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        report = store.load_report(app_ctx.paths, run_id)
        if report is None:
            raise UsageError(f"no run {run_id!r}", hint="local-ai updates history")
        _print_report(app_ctx, report)
        app_ctx.console.result({"ok": True, "report": report})


@app.command("pending")
def pending_cmd(
    ctx: typer.Context,
    refresh: Annotated[
        bool, typer.Option("--refresh", help="Refresh the metadata first (root).")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Pending OS package updates (cached list; --refresh as root updates it)."""
    from local_ai_infra.updates import bridge, store

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        if refresh:
            app_ctx.require_root("refreshing the package metadata")
            bridge.refresh(app_ctx, log=app_ctx.console.info)
        data = store.read_json(store.pending_file(app_ctx.paths)) or {}
        rows = [
            (
                p["name"],
                p.get("installed") or "-",
                p.get("candidate"),
                {True: "yes", False: "no"}.get(p.get("security"), "?"),
                ", ".join(p.get("advisories") or []) or "-",
                p.get("hold_reason") or "-",
                p.get("reboot_hint") or "-",
            )
            for p in data.get("packages") or []
        ]
        app_ctx.console.table(
            f"Pending updates (refreshed {data.get('refreshed') or 'never'})",
            ("Package", "Installed", "Candidate", "Security", "Advisories", "Held", "Reboot"),
            rows,
        )
        app_ctx.console.result({"ok": True, **data})


@app.command("changelog")
def changelog_cmd(
    ctx: typer.Context, package: Annotated[str, typer.Argument()], json_out: JsonOpt = False
) -> None:
    """Changelog of a pending update (fetched as root, then cached)."""
    from local_ai_infra.updates import bridge, store

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        if package not in bridge.pending_names(app_ctx):
            raise UsageError(
                f"{package} is not in the pending updates list",
                hint="local-ai updates pending --refresh",
            )
        path = bridge.changelog_file(app_ctx, package)
        if app_ctx.is_root() or app_ctx.paths.root.as_posix() != "/":
            bridge.changelog(app_ctx, package, log=app_ctx.console.verbose)
        data = store.read_json(path)
        if data is None:
            raise UsageError("no cached changelog", hint="run this command as root")
        if data.get("error"):
            app_ctx.console.warn(data["error"])
        if not app_ctx.console.json_mode:
            app_ctx.console.print(data.get("text") or "")
        app_ctx.console.result({"ok": True, **data})


@app.command("configure")
def configure_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    mode: Annotated[
        str | None, typer.Option("--mode", help="security | all | notify | off")
    ] = None,
    schedule: Annotated[
        str | None, typer.Option("--schedule", help="Daily start time HH:MM.")
    ] = None,
    random_delay: Annotated[
        int | None, typer.Option("--random-delay", min=0, max=360, help="Minutes.")
    ] = None,
    hold_gpu_stack: Annotated[
        bool | None, typer.Option("--hold-gpu-stack/--no-hold-gpu-stack")
    ] = None,
    hold_kernel: Annotated[bool | None, typer.Option("--hold-kernel/--no-hold-kernel")] = None,
    hold: Annotated[
        list[str] | None, typer.Option("--hold", help="Extra package glob (repeat).")
    ] = None,
    clear_holds: Annotated[
        bool, typer.Option("--clear-holds", help="Remove the extra globs first.")
    ] = False,
    reboot: Annotated[str | None, typer.Option("--reboot", help="never | when-required")] = None,
    reboot_window: Annotated[
        str | None, typer.Option("--reboot-window", help="HH:MM-HH:MM")
    ] = None,
    notify: Annotated[
        str | None, typer.Option("--notify", help="on-change | always | errors")
    ] = None,
    max_runtime: Annotated[
        int | None, typer.Option("--max-runtime", min=10, max=720, help="Minutes.")
    ] = None,
    dry_run: DryRunOpt = False,
) -> None:
    """Change the policy (written to /etc/local-ai/updates.yaml) and apply it."""
    from pydantic import ValidationError

    from local_ai_infra.settings.updates import UpdatesSettings, validation_text
    from local_ai_infra.updates import apply_updates_config, effective_settings, plan_updates
    from local_ai_infra.updates.config import save_overlay

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, dry_run=dry_run)
    with handle_errors(app_ctx):
        data = effective_settings(app_ctx).model_dump()
        holds = [] if clear_holds else list(data["hold"])
        data["hold"] = holds + list(hold or [])
        for key, value in (
            ("mode", mode),
            ("schedule", schedule),
            ("random_delay_minutes", random_delay),
            ("hold_gpu_stack", hold_gpu_stack),
            ("hold_kernel", hold_kernel),
            ("reboot", reboot),
            ("reboot_window", reboot_window),
            ("notify", notify),
            ("max_runtime_minutes", max_runtime),
        ):
            if value is not None:
                data[key] = value
        try:
            settings = UpdatesSettings.model_validate(data)
        except ValidationError as exc:
            raise UsageError(validation_text(exc)) from exc
        app_ctx.require_root("changing the update policy")
        plan = plan_updates(app_ctx, settings)
        if not app_ctx.dry_run:
            app_ctx.start_operation_log("updates-configure")
        with app_ctx.transaction("updates-configure") as tx:
            save_overlay(app_ctx, tx, settings)
            done = apply_updates_config(app_ctx, tx, plan)
        for line in done:
            app_ctx.console.ok(line)
        app_ctx.console.result(
            {"ok": True, "settings": settings.model_dump(mode="json"), "changes": done}
        )


@app.command("apply-request", hidden=True)
def apply_request_cmd(ctx: typer.Context) -> None:
    """Run the pending console request (local-ai-update-config.service, root)."""
    from local_ai_infra.updates.bridge import apply_request

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("a console updates request")
        result = apply_request(app_ctx)
        app_ctx.console.result(result)
        if not result.get("ok"):
            raise typer.Exit(int(ExitCode.FAILURE))
