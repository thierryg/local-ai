"""``local-ai uninstall``: remove installed components (managed files only, journaled).

Exit codes (core/errors.py): 0 OK (or nothing to do), 2 USAGE (unknown component),
6 APPLY (failed and rolled back), 7 ROLLBACK (rollback failed too), 12 PERMISSION (not root),
15 ABORTED (confirmation declined; non-interactive without --yes).
"""

from __future__ import annotations

from typing import Annotated

import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import DryRunOpt, JsonOpt, apply_local_flags
from local_ai_infra.services.uninstall import COMPONENTS, run_uninstall

app = typer.Typer(help="Remove local-ai components (managed files only; undo: local-ai rollback).")


@app.callback(invoke_without_command=True)
def uninstall(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    component: Annotated[
        list[str] | None,
        typer.Option(
            "--component",
            help=f"{' | '.join((*COMPONENTS, 'all'))} (repeatable; default all).",
        ),
    ] = None,
    purge_models: Annotated[
        bool, typer.Option("--purge-models", help="Also delete installed models (critical).")
    ] = False,
    purge_config: Annotated[
        bool,
        typer.Option(
            "--purge-config", help="Also delete configuration, tokens and state (critical)."
        ),
    ] = False,
    keep_data: Annotated[
        bool,
        typer.Option(
            "--keep-data", help="Web chat: keep its history and front-end data (chat component)."
        ),
    ] = False,
    json_out: JsonOpt = False,
    dry_run: DryRunOpt = False,
) -> None:
    """Stop, disable and remove components in reverse installation order.

    Only files listed in managed-files.json with an unchanged SHA-256 are removed. Models,
    configuration, tokens, backups, journal, logs and /opt binaries are kept by default.
    The web chat's data (history, front-end databases) is deleted unless --keep-data.
    Preview with --dry-run; undo with 'local-ai rollback OP-ID'.
    """
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        run_uninstall(
            app_ctx,
            component or ["all"],
            purge_models=purge_models,
            purge_config=purge_config,
            keep_data=keep_data,
        )
