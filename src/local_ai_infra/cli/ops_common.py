"""Option helpers shared by the operations commands (backup, uninstall, doctor, self-test).

The global options (``local-ai --json --dry-run ...``) remain the reference; these helpers
let the same switches also be given after the sub-command (``local-ai doctor --json``).
"""

from __future__ import annotations

from typing import Annotated

import typer

from local_ai_infra.core.context import AppContext

JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable result on stdout.")]
DryRunOpt = Annotated[
    bool, typer.Option("--dry-run", "-n", help="Show what would change; change nothing.")
]


def apply_local_flags(
    app_ctx: AppContext, *, json_out: bool = False, dry_run: bool = False
) -> None:
    """Merge sub-command ``--json`` / ``--dry-run`` into the application context."""
    if json_out:
        app_ctx.console.json_mode = True
        app_ctx.interactive = False
    if dry_run:
        app_ctx.dry_run = True
        app_ctx.cmd.dry_run = True
