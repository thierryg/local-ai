"""``local-ai runtime``: list, start/stop/restart, status and logs of inference runtimes."""

from __future__ import annotations

from typing import Annotated

import typer
from rich.text import Text

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, UnsupportedError
from local_ai_infra.runtimes import Runtime, get_runtime, runtime_names

app = typer.Typer(help="Manage inference runtimes.", no_args_is_help=True)

NameArg = Annotated[str, typer.Argument(help="Runtime: llama.cpp, vllm or ollama.")]


def _units(app_ctx: AppContext, runtime: Runtime) -> list[str]:
    units = runtime.units(app_ctx)
    if not units:
        raise UnsupportedError(
            f"{runtime.name} has no managed unit on this host",
            hint=f"install it first: local-ai install --runtime {runtime.name}",
        )
    return units


@app.command("list")
def list_runtimes(ctx: typer.Context) -> None:
    """Supported runtimes and what is detected on this host."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        rows = []
        statuses = []
        for name in runtime_names():
            runtime = get_runtime(name)
            status = runtime.detect(app_ctx)
            statuses.append(status.to_dict())
            rows.append(
                (
                    name,
                    runtime.description,
                    status.version or "-",
                    runtime.min_version,
                    "yes" if status.running else "no",
                    f"{status.port}" + (" (listening)" if status.listening else ""),
                    status.detail,
                )
            )
        app_ctx.console.table(
            "Runtimes",
            ("Name", "Description", "Installed", "Minimum", "Running", "Port", "Detail"),
            rows,
        )
        app_ctx.console.result(statuses)


def _control(ctx: typer.Context, name: str, action: str) -> None:
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root(f"runtime {action}")
        runtime = get_runtime(name)
        _units(app_ctx, runtime)
        app_ctx.start_operation_log(f"runtime-{action}")
        getattr(runtime, action)(app_ctx)
        app_ctx.console.result({"ok": True, "runtime": runtime.name, "action": action})


@app.command()
def start(ctx: typer.Context, name: NameArg) -> None:
    """Start the runtime's systemd unit(s)."""
    _control(ctx, name, "start")


@app.command()
def stop(ctx: typer.Context, name: NameArg) -> None:
    """Stop the runtime's systemd unit(s)."""
    _control(ctx, name, "stop")


@app.command()
def restart(ctx: typer.Context, name: NameArg) -> None:
    """Restart the runtime's systemd unit(s)."""
    _control(ctx, name, "restart")


@app.command()
def status(ctx: typer.Context, name: NameArg) -> None:
    """Installation, unit, port and health status (exit 14 when degraded)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        runtime = get_runtime(name)
        st = runtime.status(app_ctx)
        health = runtime.health(app_ctx) if st.running else []
        app_ctx.console.kv(
            f"Runtime {runtime.name}",
            {
                "installed": st.installed,
                "version": st.version,
                "minimum version": runtime.min_version,
                "units": list(st.units),
                "running": st.running,
                "port": st.port,
                "listening": st.listening,
                "detail": st.detail,
            },
        )
        for result in health:
            if result.ok:
                app_ctx.console.ok(f"health {result.url}: {result.status}")
            else:
                app_ctx.console.warn(f"health {result.url}: {result.status or result.detail}")
        payload = st.to_dict() | {"health": [h.__dict__ for h in health]}
        app_ctx.console.result(payload)
    healthy = st.installed and st.running and all(h.ok for h in health)
    exit_with(ExitCode.OK if healthy else ExitCode.DEGRADED)


@app.command()
def logs(
    ctx: typer.Context,
    name: NameArg,
    lines: Annotated[int, typer.Option("--lines", "-n", min=1, max=100000)] = 200,
) -> None:
    """Show the journal of the runtime's unit(s) (journalctl)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        runtime = get_runtime(name)
        argv = ["journalctl", "--no-pager", "--output=short-iso", "-n", str(lines)]
        for unit in _units(app_ctx, runtime):
            argv += ["-u", unit]
        result = app_ctx.cmd.run(argv, mutating=False, check=False)
        if not result.ok:
            app_ctx.console.fail(
                f"journalctl exited {result.returncode}",
                hint="reading other units' logs needs root or the systemd-journal group",
            )
            exit_with(ExitCode.PERMISSION)
        app_ctx.console.print(Text(result.stdout))
        app_ctx.console.result({"runtime": runtime.name, "lines": result.stdout.splitlines()})
