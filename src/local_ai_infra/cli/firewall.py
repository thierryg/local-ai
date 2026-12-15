"""``local-ai firewall``: host firewall rules adapted to the distribution's manager.

* ``detect``    active manager(s), distribution default, local-ai objects (read-only)
* ``plan``      policy table + exact backend commands/files, validated (read-only)
* ``apply``     apply with a timed automatic rollback (root); prints the confirm command
* ``confirm``   keep a pending change (run it from a NEW SSH connection)
* ``rollback``  restore the state saved before an operation
* ``status``    backend objects, pending and recent operations
* ``verify``    read-only post-checks
* ``remove``    remove every local-ai firewall object (root)

Exit codes: core/errors.py (0 OK, 3 unsupported, 5 config, 6 apply rolled back, 7 rollback
failed, 8 verify, 12 permission, 13 conflict: several managers or a pending operation,
14 degraded, 15 aborted).
"""

from __future__ import annotations

import time
from typing import Annotated

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.firewall import (
    apply_firewall,
    confirm_firewall,
    detect_firewall,
    firewall_status,
    plan_firewall,
    remove_firewall,
    render_plan,
    rollback_firewall,
    verify_firewall,
)
from local_ai_infra.firewall.detect import default_manager
from local_ai_infra.firewall.service import watchdog

app = typer.Typer(
    help="Host firewall rules for local-ai (nftables, firewalld, ufw, iptables).",
    no_args_is_help=True,
)

JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable result on stdout.")]
SourcesOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--source",
        "-s",
        help="CIDR allowed to reach the exposed TLS ports (repeat or comma list); "
        "overrides firewall.allowed_sources.",
    ),
]
EnableOpt = Annotated[
    bool,
    typer.Option(
        "--enable-manager",
        help="When no firewall is active: enable the distribution's default manager with a "
        "default-deny inbound policy (critical confirmation).",
    ),
]


def _json(app_ctx: AppContext, json_out: bool) -> None:
    if json_out:
        app_ctx.console.json_mode = True


def _sources(values: list[str] | None) -> tuple[str, ...] | None:
    if not values:
        return None
    return tuple(s.strip() for v in values for s in v.split(",") if s.strip())


@app.command()
def detect(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Show which firewall manager is active and what local-ai would use (read-only)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        facts = detect_firewall(app_ctx)
        manager, support = default_manager(facts)
        rows = [
            (
                m.name,
                "yes" if m.installed else "no",
                ("ACTIVE" if m.active else "inactive") + ("" if m.certain else " (uncertain)"),
                "; ".join(m.evidence) or "-",
            )
            for m in facts.managers.values()
        ]
        app_ctx.console.table(
            "Firewall managers", ("Manager", "Installed", "State", "Evidence"), rows
        )
        app_ctx.console.kv(
            "Firewall detection",
            {
                "distribution": facts.distro.pretty_name if facts.distro else "unknown",
                "active": facts.active or "none",
                "default manager (none active)": manager or "-",
                "support": support,
                "local-ai objects": facts.ours,
                "container engines": facts.containers,
                "root": facts.root,
            },
        )
        if not facts.root:
            app_ctx.console.info("not root: kernel rulesets not read, detection is partial")
        if len(facts.active) > 1:
            app_ctx.console.warn(
                f"several managers active ({', '.join(facts.active)}): apply will refuse"
            )
        app_ctx.console.result(facts.to_dict())


@app.command()
def plan(
    ctx: typer.Context,
    source: SourcesOpt = None,
    enable_manager: EnableOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Show the policy table and the exact backend changes (read-only)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        result = plan_firewall(app_ctx, sources=_sources(source), enable_manager=enable_manager)
        render_plan(app_ctx, result)
        app_ctx.console.result(result.to_dict())


@app.command()
def apply(
    ctx: typer.Context,
    source: SourcesOpt = None,
    enable_manager: EnableOpt = False,
    confirm_timeout: Annotated[
        int | None,
        typer.Option(
            "--confirm-timeout",
            min=30,
            max=3600,
            help="Seconds before an unconfirmed change is rolled back.",
        ),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Apply the rules (root) with a timed automatic rollback; print the confirm command."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        app_ctx.start_operation_log("firewall")
        result = plan_firewall(
            app_ctx,
            sources=_sources(source),
            enable_manager=enable_manager,
            timeout=confirm_timeout,
        )
        render_plan(app_ctx, result)
        applied = apply_firewall(app_ctx, result, enable_manager=enable_manager)
        app_ctx.console.result({"plan": result.to_dict(), "apply": applied.to_dict()})


@app.command()
def confirm(
    ctx: typer.Context,
    op_id: Annotated[str, typer.Argument(help="Operation id printed by 'apply'.")],
    json_out: JsonOpt = False,
) -> None:
    """Keep a pending change (run it from a NEW SSH connection)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        app_ctx.console.result(confirm_firewall(app_ctx, op_id))


@app.command()
def rollback(
    ctx: typer.Context,
    op_id: Annotated[
        str | None, typer.Argument(help="Operation id (default: the latest).", show_default=False)
    ] = None,
    auto: Annotated[
        bool, typer.Option("--auto", hidden=True, help="Called by the rollback timer.")
    ] = False,
    json_out: JsonOpt = False,
) -> None:
    """Restore the firewall state saved before an operation."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        if auto:
            app_ctx.start_operation_log("firewall-rollback")
        app_ctx.console.result(rollback_firewall(app_ctx, op_id, auto=auto))


@app.command("watchdog", hidden=True)
def watchdog_cmd(
    ctx: typer.Context,
    op_id: Annotated[str, typer.Argument()],
    seconds: Annotated[int, typer.Argument()],
) -> None:
    """Detached rollback watchdog (fallback when systemd-run is unavailable)."""
    app_ctx = get_ctx(ctx)
    app_ctx.interactive = False
    with handle_errors(app_ctx):
        app_ctx.start_operation_log("firewall-watchdog")
        watchdog(app_ctx, op_id, seconds)


@app.command()
def status(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Backend objects, pending and recent operations (read-only)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        data = firewall_status(app_ctx)
        console = app_ctx.console
        console.kv(
            "Firewall status",
            {
                "active manager(s)": data["detection"]["active"] or "none",
                "backend": data.get("backend", "-"),
                "local-ai objects": data.get("objects", data["detection"]["local_ai_objects"]),
                "boot persistence": data.get("persistent"),
                "pending confirmation": data.get("pending", []),
            },
        )
        if "error" in data:
            console.warn(data["error"])
        ops = data["operations"]
        console.table(
            "Recent firewall operations",
            ("Operation id", "Backend", "Status", "Created (UTC)"),
            [(o["op_id"], o["backend"], o["status"], o.get("created", "-")) for o in ops],
        )
        for op in ops:
            if op.get("status") == "pending":
                left = int(float(op.get("deadline_epoch", 0)) - time.time())
                console.warn(f"{op['op_id']}: rollback in {max(left, 0)}s unless confirmed: "
                             f"sudo local-ai firewall confirm {op['op_id']}")  # fmt: skip
        console.result(data)


@app.command()
def verify(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Read-only post-checks (rules present, SSH kept, listeners, containers)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        checks = verify_firewall(app_ctx)
        app_ctx.console.table(
            "Firewall checks", ("Check", "Status", "Detail"),
            [(c.name, c.status, c.detail) for c in checks],
        )  # fmt: skip
        app_ctx.console.result([c.to_dict() for c in checks])
    statuses = {c.status for c in checks}
    exit_with(
        ExitCode.VERIFY if "FAIL" in statuses
        else ExitCode.DEGRADED if "WARN" in statuses else ExitCode.OK
    )  # fmt: skip


@app.command()
def remove(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Remove every local-ai firewall object (other rules are left untouched)."""
    app_ctx = get_ctx(ctx)
    _json(app_ctx, json_out)
    with handle_errors(app_ctx):
        app_ctx.start_operation_log("firewall-remove")
        app_ctx.console.result(remove_firewall(app_ctx))
