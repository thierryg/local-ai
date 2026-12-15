"""`local-ai system` commands: hardware inventory and prerequisite checks (read-only)."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.hardware import collect_inventory, run_system_check
from local_ai_infra.hardware.model import GIB, SECTIONS, AcceleratorKind
from local_ai_infra.hardware.model import to_jsonable as _jsonable
from local_ai_infra.hardware.report import detect_distro, render_section

app = typer.Typer(help="Hardware inventory and prerequisite checks.", no_args_is_help=True)


class Section(StrEnum):
    PLATFORM = "platform"
    OS = "os"
    CPU = "cpu"
    MEMORY = "memory"
    ACCELERATORS = "accelerators"
    STORAGE = "storage"
    NETWORK = "network"
    SOFTWARE = "software"
    CONFIG = "config"


@app.command()
def detect(ctx: typer.Context) -> None:
    """Show the distribution and a one-screen hardware summary."""
    app_ctx = get_ctx(ctx)
    console = app_ctx.console
    with handle_errors(app_ctx):
        distro = detect_distro(app_ctx)
        inv = collect_inventory(app_ctx)
        accelerators = [
            f"{a.kind.value.upper()}: {a.vendor} {a.model}"
            + (f" ({a.memory_bytes / GIB:.0f} GiB)" if a.memory_bytes else "")
            for a in inv.accelerators
            if a.kind is not AcceleratorKind.CPU
        ]
        summary = {
            "distribution": distro.pretty_name if distro else "unknown",
            "tier": distro.tier.value if distro else "unknown",
            "family": distro.family.value if distro else "unknown",
            "arch": inv.cpu.arch,
            "cpu": inv.cpu.model,
            "cores/threads": f"{inv.cpu.physical_cores or '?'}/{inv.cpu.threads or '?'}",
            "memory": f"{(inv.memory.total_bytes or 0) / GIB:.1f} GiB",
            "accelerators": accelerators or ["none (CPU only)"],
            "virtualization": inv.cpu.hypervisor or inv.cpu.container or "none detected",
        }
        console.kv("System", summary)
        console.result(
            {
                "ok": True,
                "distribution": _jsonable(distro) if distro else None,
                "summary": summary,
            }
        )


@app.command()
def inventory(
    ctx: typer.Context,
    section: Annotated[
        Section | None,
        typer.Option("--section", "-s", help="Only one section.", case_sensitive=False),
    ] = None,
) -> None:
    """Full hardware and software inventory (never needs root)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        inv = collect_inventory(app_ctx)
        names = [section.value] if section is not None else list(SECTIONS)
        for name in names:
            render_section(app_ctx.console, inv, name)
        if section is not None:
            app_ctx.console.result({"ok": True, section.value: inv.section(section.value)})
        else:
            app_ctx.console.result({"ok": True, **inv.to_dict()})


@app.command()
def check(ctx: typer.Context) -> None:
    """Readiness report and recommendations. Exit 0 ready, 14 warnings, 4 failures."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        report = run_system_check(app_ctx)
    exit_with(report.exit_code)
