"""Entry point of the ``local-ai`` command.

Global options are parsed once by :func:`main` and stored in an
:class:`~local_ai_infra.core.context.AppContext` that every sub-command receives.
Exit codes are documented in :mod:`local_ai_infra.core.errors`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from local_ai_infra import __version__
from local_ai_infra.cli import (
    api,
    backup,
    chat,
    clients,
    components,
    config,
    doctor,
    firewall,
    install,
    models,
    monitoring,
    runtime,
    security,
    selftest,
    system,
    time,
    tune,
    uninstall,
    updates,
    web,
)
from local_ai_infra.core.console import Console, Verbosity
from local_ai_infra.core.context import AppContext

app = typer.Typer(
    name="local-ai",
    help="Install, operate and monitor a local AI inference server on GNU/Linux.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)
app.add_typer(system.app, name="system")
app.add_typer(install.app, name="install")
app.add_typer(install.rollback_app, name="rollback")
app.add_typer(runtime.app, name="runtime")
app.add_typer(models.app, name="models")
app.add_typer(monitoring.app, name="monitoring")
app.add_typer(clients.app, name="clients")
app.add_typer(tune.app, name="tune")
app.add_typer(web.app, name="web")
app.add_typer(api.app, name="api")
app.add_typer(security.app, name="security")
app.add_typer(firewall.app, name="firewall")
app.add_typer(backup.app, name="backup")
app.add_typer(uninstall.app, name="uninstall")
app.add_typer(doctor.app, name="doctor")
app.add_typer(selftest.app, name="self-test")
app.add_typer(chat.app, name="chat")
app.add_typer(config.app, name="config")
app.add_typer(components.app, name="components")
app.add_typer(updates.app, name="updates")
app.add_typer(time.app, name="time")


def _version(value: bool) -> None:
    if value:
        from local_ai_infra.buildinfo import version_line  # noqa: PLC0415

        typer.echo(version_line(__version__))
        raise typer.Exit


@app.callback()
def main(  # noqa: PLR0917 - Typer maps each global option to a parameter
    ctx: typer.Context,
    verbose: Annotated[
        int, typer.Option("--verbose", "-v", count=True, help="-v verbose, -vv debug.")
    ] = 0,
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="Only warnings and errors.")] = False,
    debug: Annotated[bool, typer.Option("--debug", help="Same as -vv.")] = False,
    json_out: Annotated[
        bool, typer.Option("--json", help="Machine-readable result on stdout.")
    ] = False,
    no_color: Annotated[
        bool, typer.Option("--no-color", help="Disable colors (NO_COLOR is honored).")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Show what would change; change nothing.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Answer yes to confirmations (non-interactive).")
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Replace files not managed by local-ai (backup kept).")
    ] = False,
    no_rollback: Annotated[
        bool, typer.Option("--no-rollback", help="Keep partial changes on failure (debugging).")
    ] = False,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Configuration file.", exists=True, dir_okay=False),
    ] = None,
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show version.")
    ] = False,
) -> None:
    """Global options apply to every command."""
    if quiet:
        level = Verbosity.QUIET
    elif debug or verbose >= 2:
        level = Verbosity.DEBUG
    elif verbose == 1:
        level = Verbosity.VERBOSE
    else:
        level = Verbosity.NORMAL
    console = Console(verbosity=level, json_mode=json_out, no_color=no_color)
    ctx.obj = AppContext(
        console=console,
        config_file=config,
        dry_run=dry_run,
        assume_yes=yes,
        force=force,
        rollback=not no_rollback,
    )


def run() -> None:
    app()


if __name__ == "__main__":  # pragma: no cover
    run()
