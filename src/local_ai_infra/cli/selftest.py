"""``local-ai self-test``: tests of the tool on this host, without side effects."""

from __future__ import annotations

from typing import Annotated

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.cli.ops_common import JsonOpt, apply_local_flags
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.services.selftest import TESTS, render, run_selftest

app = typer.Typer(
    help="Self-test of local-ai on this host (no side effects). Exit 0 = no failure, 1 = failure."
)

OnlyOpt = Annotated[
    list[str] | None,
    typer.Option("--only", help=f"Run only this test (repeatable): {', '.join(TESTS)}."),
]


@app.callback(invoke_without_command=True)
def self_test(ctx: typer.Context, only: OnlyOpt = None, json_out: JsonOpt = False) -> None:
    """Imports, configuration, transaction/rollback cycle in a temporary root, console
    redaction, package manager detection, command runner, loopback HTTP client and GPU
    bindings. Reports PASS, FAIL or SKIP per test. Exit codes: 0 no failure, 1 failure."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    code = ExitCode.OK
    with handle_errors(app_ctx):
        report = run_selftest(app_ctx, only=only or None)
        render(app_ctx, report)
        code = report.exit_code
    exit_with(code)
