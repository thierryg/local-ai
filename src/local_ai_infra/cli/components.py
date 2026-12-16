"""`local-ai components`: updates of models and managed components.

Same use cases as the console page "Models & components" (``/admin/components``):
:mod:`local_ai_infra.components.updates`. ``check`` is read-only (service account);
``update`` and ``rollback`` change the host (root), go through the safe-apply workflow and
are recorded in the configuration history with ``source: cli``.
"""

from __future__ import annotations

import getpass
import os
from typing import TYPE_CHECKING, Annotated, Any

import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import JsonOpt, apply_local_flags
from local_ai_infra.core.errors import UsageError

if TYPE_CHECKING:
    from local_ai_infra.components.model import Status, UpdatePlan
    from local_ai_infra.core.context import AppContext

app = typer.Typer(
    help="Updates of models, runtimes, chat front ends, monitoring and the tool.",
    no_args_is_help=True,
)

IdArg = Annotated[str, typer.Argument(help="Component id (see 'local-ai components list').")]
ReasonOpt = Annotated[str, typer.Option("--reason", help="Why (configuration history).")]


def _actor() -> str:
    return os.environ.get("SUDO_USER") or getpass.getuser() or "-"


def _short(value: str | None) -> str:
    if not value:
        return "-"
    if len(value) == 40 and all(c in "0123456789abcdef" for c in value):
        return value[:12]
    if value.startswith("sha256:"):
        return value[:19]
    return value


def _rows(items: list[Status]) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    for s in items:
        latest = s.latest
        state = (
            "unknown"
            if s.error and not s.checked_at
            else ("up to date" if latest is None else "update")
        )
        if s.error:
            state += f" (last check failed, last ok {s.checked_at or 'never'})"
        rows.append((s.component, s.name, _short(s.current.version),
                     _short(latest.version) if latest else "-",
                     "yes" if any(c.security for c in s.candidates) else "",
                     "advisory" if s.apply_mode == "advisory" else "", state))  # fmt: skip
    return rows


@app.command("check")
def check_cmd(
    ctx: typer.Context,
    json_out: JsonOpt = False,
    force: Annotated[bool, typer.Option("--force", help="Ignore the cache.")] = True,
    notify: Annotated[
        bool, typer.Option("--notify", help="E-mail security-relevant updates (timer).")
    ] = False,
    component: Annotated[
        list[str] | None, typer.Option("--id", help="Only these components (repeat).")
    ] = None,
) -> None:
    """Query the official sources (read-only) and refresh the cache."""
    from local_ai_infra.components import updates  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        items = updates.check(app_ctx, force=force, ids=component or None)
        statuses = [items[k] for k in sorted(items)]
        app_ctx.console.table("Models & components", ("Id", "Name", "Current", "Latest",
                              "Security", "Mode", "State"), _rows(statuses))  # fmt: skip
        outcome = None
        if notify:
            from local_ai_infra.components.notify import notify_security_updates  # noqa: PLC0415

            outcome = notify_security_updates(app_ctx, statuses).to_dict()
        summary = updates.component_updates_summary(app_ctx)
        app_ctx.console.result({"ok": True, "summary": summary, "notify": outcome,
                                "components": [s.to_dict() for s in statuses]})  # fmt: skip


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    json_out: JsonOpt = False,
    kind: Annotated[
        str | None, typer.Option("--kind", help="models | runtimes | chat | monitoring | tool")
    ] = None,
) -> None:
    """Show the cached state (no network)."""
    from local_ai_infra.components import updates  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        items = [s for s in updates.statuses(app_ctx) if kind is None or s.kind == kind]
        app_ctx.console.table("Models & components", ("Id", "Name", "Current", "Latest",
                              "Security", "Mode", "State"), _rows(items))  # fmt: skip
        app_ctx.console.result({"ok": True, "components": [s.to_dict() for s in items]})


def _show_plan(app_ctx: AppContext, plan: UpdatePlan) -> None:
    c = plan.candidate
    con = app_ctx.console
    con.kv(f"{plan.name}: {_short(plan.current.version)} -> {_short(c.version)}", {
        "published": c.published or "-",
        "integrity": f"{c.integrity.kind} ({'verified' if c.integrity.verified else 'MISSING'})",
        "provenance": ", ".join(c.provenance) or "-",
        "restarts": ", ".join(plan.restarts) or "none",
        "disk": plan.disk or "-",
        "rollback": plan.rollback or "-",
        "license": (f"{c.license_old or '-'} -> {c.license_new or '-'}"
                    if c.license_changed else "unchanged"),
        "security": ", ".join(c.cves) or ("yes" if c.security else "no"),
        "config": f"config.yaml:{plan.config_key}" if plan.config_key else "-",
    })  # fmt: skip
    for name, digest in list(c.integrity.values.items())[:20]:
        con.info(f"  {name}: {digest}")
    for step in plan.steps:
        con.info(f"step: {step}")
    for warning in plan.warnings:
        con.warn(warning)
    for blocker in plan.blockers:
        con.fail(blocker)


@app.command("show")
def show_cmd(
    ctx: typer.Context,
    component_id: IdArg,
    json_out: JsonOpt = False,
    version: Annotated[str | None, typer.Option("--version", help="Candidate version.")] = None,
    changelog: Annotated[bool, typer.Option("--changelog", help="Print the notes.")] = False,
) -> None:
    """Current pin, candidates, changelog and the update plan of one component."""
    from local_ai_infra.components import updates  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        status = next((s for s in updates.statuses(app_ctx) if s.component == component_id), None)
        if status is None:
            updates.get_component(app_ctx, component_id)  # raises a clear error
            raise UsageError(f"unknown component {component_id}")
        payload: dict[str, Any] = {"ok": True, "component": status.to_dict(), "plan": None}
        app_ctx.console.kv(status.name, {"current": status.current.version or "-",
                                         "source": status.current.source,
                                         "detail": status.current.detail,
                                         "checked": status.checked_at or "never",
                                         "error": status.error or "-"})  # fmt: skip
        if status.candidates:
            plan = updates.plan_update(app_ctx, component_id, version)
            _show_plan(app_ctx, plan)
            if changelog:
                app_ctx.console.print(plan.candidate.changelog or "(no notes)")
            payload["plan"] = plan.to_dict()
        app_ctx.console.result(payload)


@app.command("update")
def update_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    component_id: IdArg,
    version: Annotated[str | None, typer.Option("--version", help="Candidate version.")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")] = False,
    reason: ReasonOpt = "",
    accept_license: Annotated[
        bool, typer.Option("--accept-license", help="Accept a changed model license.")
    ] = False,
    allow_unverified: Annotated[
        bool,
        typer.Option(
            "--allow-unverified-download",
            help="Allow a candidate without integrity data (NOT recommended).",
        ),
    ] = False,
    health_timeout: Annotated[float, typer.Option("--health-timeout", min=5.0)] = 180.0,
    json_out: JsonOpt = False,
) -> None:
    """Update one component to a reviewed candidate (root; automatic rollback)."""
    from local_ai_infra.components import updates  # noqa: PLC0415
    from local_ai_infra.configstore import CliJob  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    if yes:
        app_ctx.assume_yes = True
    with handle_errors(app_ctx):
        plan = updates.plan_update(app_ctx, component_id, version,
                                   allow_unverified=allow_unverified)  # fmt: skip
        _show_plan(app_ctx, plan)
        if not plan.allowed:
            raise UsageError(f"{plan.name}: update refused", hint="; ".join(plan.blockers))
        app_ctx.require_root(f"updating {plan.name}")
        app_ctx.start_operation_log("components-update")
        app_ctx.confirm(f"Update {plan.name} to {_short(plan.candidate.version)}?",
                        critical=plan.needs_license_acceptance or allow_unverified)  # fmt: skip
        job = CliJob(app_ctx)
        result = updates.apply_update(app_ctx, plan, job, actor=_actor(), reason=reason,
                                      source="cli", accept_license=accept_license,
                                      health_timeout=health_timeout)  # fmt: skip
        if not app_ctx.dry_run:
            app_ctx.console.ok(f"{plan.name} updated (configuration version "
                               f"{result['config_version']})")  # fmt: skip
        app_ctx.console.result(result)


@app.command("rollback")
def rollback_cmd(
    ctx: typer.Context,
    component_id: IdArg,
    reason: ReasonOpt = "",
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")] = False,
    json_out: JsonOpt = False,
) -> None:
    """Restore the pin used before the last applied update (same safe apply)."""
    from local_ai_infra.components import updates  # noqa: PLC0415
    from local_ai_infra.configstore import CliJob  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    if yes:
        app_ctx.assume_yes = True
    with handle_errors(app_ctx):
        plan = updates.plan_rollback(app_ctx, component_id)
        _show_plan(app_ctx, plan)
        if not plan.allowed:
            raise UsageError(f"{plan.name}: rollback refused", hint="; ".join(plan.blockers))
        app_ctx.require_root(f"rolling back {plan.name}")
        app_ctx.start_operation_log("components-rollback")
        app_ctx.confirm(f"Roll {plan.name} back to {_short(plan.candidate.version)}?")
        result = updates.apply_update(app_ctx, plan, CliJob(app_ctx), actor=_actor(),
                                      reason=reason, source="cli")  # fmt: skip
        app_ctx.console.result(result)


@app.command("apply-request", hidden=True)
def apply_request_cmd(ctx: typer.Context) -> None:
    """Run the pending console request (what local-ai-component-update.service executes)."""
    from local_ai_infra.components import bridge  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("applying a component update")
        result = bridge.apply_request(app_ctx)
        app_ctx.console.result(result)
        if not result.get("ok"):
            raise typer.Exit(1)


__all__ = ["app"]
