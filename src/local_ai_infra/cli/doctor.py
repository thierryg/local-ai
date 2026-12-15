"""``local-ai doctor``: read-only end-to-end diagnosis (see services/doctor.py)."""

from __future__ import annotations

from typing import Annotated

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.cli.ops_common import JsonOpt, apply_local_flags
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.services.doctor import SECTIONS, render, run_doctor

app = typer.Typer(
    help="Read-only diagnosis of the installation. Exit 0 = OK, 14 = DEGRADED (warnings), "
    "1 = FAILED (at least one check failed).",
)

SectionOpt = Annotated[
    list[str] | None,
    typer.Option("--section", "-s", help=f"Only this section (repeatable): {', '.join(SECTIONS)}."),
]
SkipOpt = Annotated[list[str] | None, typer.Option("--skip", help="Skip a section (repeatable).")]


@app.callback(invoke_without_command=True)
def doctor(
    ctx: typer.Context,
    section: SectionOpt = None,
    skip: SkipOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Diagnose system, configuration, units, runtimes, API front, monitoring, web console,
    models, disk space and recent log errors. Never changes the host (no root needed; run as
    root to read every log). Exit codes: 0 OK, 14 DEGRADED, 1 FAILED."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    code = ExitCode.OK
    with handle_errors(app_ctx):
        report = run_doctor(app_ctx, sections=section or None, skip=skip or ())
        render(app_ctx, report)
        code = report.exit_code
    exit_with(code)
