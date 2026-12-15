"""``local-ai backup``: create, list, verify and restore configuration/state archives.

Exit codes (``core/errors.py``):

==  ==========  ===============================================================================
0   OK          success
2   USAGE       invalid options, plaintext archive with secrets refused, unknown ``--only``
4   PRECHECK    ``age`` / ``gpg`` not installed
6   APPLY       a file changed while being archived, or a restore step failed (rolled back)
10  INTEGRITY   the archive does not match its manifest, or contains an unsafe member
11  RESOURCES   not enough disk space for the archive
12  PERMISSION  root needed (tokens and state are root-only)
13  CONFLICT    a restore target exists and is not a regular file
15  ABORTED     the operator declined a confirmation (restore)
==  ==========  ===============================================================================

See :mod:`local_ai_infra.services.backup` for the archive format and scope.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import DryRunOpt, JsonOpt, apply_local_flags
from local_ai_infra.services import backup as service

app = typer.Typer(
    help="Archive, verify and restore configuration and state (not the model weights by default).",
    no_args_is_help=True,
)

IdentityOpt = Annotated[
    Path | None,
    typer.Option(
        "--identity",
        help="age identity (private key) file to decrypt a .age archive.",
        exists=True,
        dir_okay=False,
    ),
]
ArchiveArg = Annotated[Path, typer.Argument(metavar="FILE", help="Backup archive.")]


@app.command()
def create(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output", "-o", help="Output directory (default /var/backups/local-ai/archives)."
        ),
    ] = None,
    include_models: Annotated[
        bool, typer.Option("--include-models", help="Also archive the model store (large).")
    ] = False,
    encrypt_to: Annotated[
        str | None,
        typer.Option("--encrypt-to", metavar="AGE_RECIPIENT", help="Encrypt with age."),
    ] = None,
    gpg_recipient: Annotated[
        str | None, typer.Option("--gpg-recipient", metavar="ID", help="Encrypt with gpg.")
    ] = None,
    exclude_secrets: Annotated[
        bool, typer.Option("--exclude-secrets", help="Leave tokens, keys and passwords out.")
    ] = False,
    plaintext_secrets: Annotated[
        bool,
        typer.Option(
            "--i-understand-plaintext-secrets",
            help="Allow secrets in an unencrypted archive (discouraged).",
        ),
    ] = False,
    keep: Annotated[
        int, typer.Option("--keep", min=1, help="Archives kept in the output directory.")
    ] = service.DEFAULT_KEEP,
    json_out: JsonOpt = False,
    dry_run: DryRunOpt = False,
) -> None:
    """Create a tar.gz archive with a SHA-256 manifest (mode 0600, retention --keep)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        report = service.create_backup(
            app_ctx,
            service.CreateOptions(
                output=output,
                include_models=include_models,
                encrypt_to=encrypt_to,
                gpg_recipient=gpg_recipient,
                plaintext_secrets=plaintext_secrets,
                exclude_secrets=exclude_secrets,
                keep=keep,
            ),
        )
        app_ctx.console.result(report.to_dict())


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    directory: Annotated[
        Path | None,
        typer.Option("--dir", help="Directory (default /var/backups/local-ai/archives)."),
    ] = None,
    json_out: JsonOpt = False,
) -> None:
    """Archives with size, date and encryption (oldest first)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        archives = service.list_archives(app_ctx, directory)
        app_ctx.console.table(
            "Backups",
            ("Name", "Size (MiB)", "Created (UTC)", "Encrypted"),
            [(a.name, f"{a.size / 2**20:.1f}", a.created, a.encrypted) for a in archives],
        )
        if not archives:
            app_ctx.console.info("no backup archive found")
        app_ctx.console.result({"ok": True, "archives": [a.to_dict() for a in archives]})


@app.command()
def verify(
    ctx: typer.Context,
    archive: ArchiveArg,
    identity: IdentityOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Check every member against the manifest and refuse unsafe members (exit 10)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        report = service.verify_archive(app_ctx, archive, identity)
        app_ctx.console.result(report.to_dict())


@app.command()
def restore(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    archive: ArchiveArg,
    only: Annotated[
        list[str] | None,
        typer.Option(
            "--only",
            help="Restore only: config, tokens, state, runtime, monitoring, web, models "
            "(repeatable).",
        ),
    ] = None,
    identity: IdentityOpt = None,
    json_out: JsonOpt = False,
    dry_run: DryRunOpt = False,
) -> None:
    """Verify, then restore through one journaled transaction (undo: local-ai rollback)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        report = service.restore_backup(app_ctx, archive, only=tuple(only or ()), identity=identity)
        app_ctx.console.result(report.to_dict())
