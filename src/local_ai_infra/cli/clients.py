"""`local-ai clients` commands: configure and test CLI/IDE clients against the local server.

These commands run as the invoking user (no root) and write only under ``$HOME`` or the
project directory. Tokens are referenced by file path and never printed. The workstation
commands (login, logout, status, install, uninstall, setup) live in
:mod:`local_ai_infra.cli.clients_user` and are registered here. Values stored by
``clients login`` (``~/.config/local-ai/client.toml``) are the defaults of every command;
the flags below override them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.text import Text

from local_ai_infra.cli import clients_user
from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.clients.base import SMOKE_PROMPT, Scope
from local_ai_infra.clients.probe import (
    API_CHECKS,
    DISCLAIMER,
    BackendProbe,
    CheckResult,
    Status,
    derive_compatibility,
)
from local_ai_infra.clients.registry import all_adapters, get_adapter
from local_ai_infra.clients.service import DEFAULT_SMOKE_TIMEOUT, ClientService
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, UnsupportedError

app = typer.Typer(
    help="Configure and test CLI/IDE clients (Claude Code, OpenCode, Codex...).",
    no_args_is_help=True,
)
app.command("login")(clients_user.login)
app.command("logout")(clients_user.logout)
app.command("status")(clients_user.status)
app.command("install")(clients_user.install)
app.command("uninstall")(clients_user.uninstall)
app.command("setup")(clients_user.setup)

#: Test hook: an httpx transport used by `check-backend` instead of the network.
TRANSPORT_OVERRIDE: httpx.BaseTransport | None = None

ClientArg = Annotated[str, typer.Argument(help="Client name (see `local-ai clients list`).")]
ModelOpt = Annotated[
    str | None,
    typer.Option(
        "--model",
        "-m",
        help="Served model ID (default: the login profile, then clients.default_model).",
    ),
]
UrlOpt = Annotated[
    str | None,
    typer.Option(
        "--url", help="Server URL (default: `clients login`, clients.base_url or bind:port)."
    ),
]
TokenOpt = Annotated[
    Path | None,
    typer.Option(
        "--token-file",
        help="File holding the API token (default: $LOCAL_AI_TOKEN_FILE, the login profile, "
        "~/.config/local-ai/token).",
        dir_okay=False,
    ),
]
CaOpt = Annotated[
    Path | None,
    typer.Option(
        "--ca-file",
        help="CA bundle for the server certificate (default: the CA stored by `clients login`).",
        dir_okay=False,
    ),
]


def _service(app_ctx: AppContext) -> ClientService:
    return ClientService(app_ctx, home=Path.home())


@app.command("list")
def list_clients(ctx: typer.Context) -> None:
    """Show known clients: installed?, version, protocol, support level, compatibility."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        service = _service(app_ctx)
        rows = service.inventory()
        app_ctx.console.table(
            "Clients (support levels from docs/research/clients.md, 2026-12-15)",
            ("Client", "Installed", "Version", "Protocol", "Support", "Backend"),
            [
                (
                    r["client"],
                    "yes" if r["installed"] else ("n/a" if r["binary"] is None else "no"),
                    r["version"] or "-",
                    r["protocol"] if r["support_level"] != "not-supported" else "-",
                    r["support_level"],
                    r["backend_compatibility"],
                )
                for r in rows
            ],
        )
        if service.load_capabilities() is None:
            app_ctx.console.info(
                "backend compatibility unknown: run `local-ai clients check-backend`"
            )
        app_ctx.console.result({"ok": True, "clients": rows})


@app.command("configure")
def configure(
    ctx: typer.Context,
    client: ClientArg,
    *,
    model: ModelOpt = None,
    scope: Annotated[
        Scope, typer.Option("--scope", help="user (~) or project directory.")
    ] = Scope.USER,
    project_dir: Annotated[
        Path | None,
        typer.Option("--project-dir", help="Project directory (default: cwd).", file_okay=False),
    ] = None,
    print_only: Annotated[
        bool, typer.Option("--print", help="Print the files; write nothing.")
    ] = False,
    url: UrlOpt = None,
    token_file: TokenOpt = None,
    ca_file: CaOpt = None,
) -> None:
    """Generate (or merge) the client configuration and its wrapper script."""
    app_ctx = get_ctx(ctx)
    console = app_ctx.console
    with handle_errors(app_ctx):
        adapter = get_adapter(client)
        service = _service(app_ctx)
        if not adapter.supported:
            raise UnsupportedError(adapter.explain())
        chosen = service.resolve_model(model)
        console.heading(f"{adapter.display_name}: support level {adapter.support_level.value}")
        for note in adapter.unverified:
            console.warn(f"UNVERIFIED: {note}")
        if print_only:
            files = service.render(
                adapter,
                chosen,
                scope=scope,
                endpoint=service.endpoint(url),
                token_ref=service.token_ref(token_file),
                trust=service.trust(ca_file),
            )
            for generated in files:
                console.info(
                    f"--- {generated.base.value}:{generated.relpath} "
                    f"(mode {generated.mode:o}) {generated.description}"
                )
                console.print(Text(generated.content))
            for step in adapter.manual_steps:
                console.info(f"manual step: {step}")
            console.result(
                {
                    "ok": True,
                    "files": [
                        {
                            "path": str(g.relpath),
                            "base": g.base.value,
                            "mode": oct(g.mode),
                            "content": g.content,
                        }
                        for g in files
                    ],
                }
            )
            return
        planned = clients_user.apply_configuration(
            app_ctx,
            service,
            adapter,
            chosen,
            scope=scope,
            project_dir=project_dir,
            url=url,
            token_file=token_file,
            ca_file=ca_file,
        )
        if not app_ctx.dry_run:
            service.save_default_model(chosen)
        console.result(
            {
                "ok": True,
                "client": adapter.name,
                "dry_run": app_ctx.dry_run,
                "changes": [{"path": str(p.path), "action": p.action} for p in planned],
            }
        )


@app.command("env")
def env(
    ctx: typer.Context,
    client: ClientArg,
    *,
    model: ModelOpt = None,
    url: UrlOpt = None,
    token_file: TokenOpt = None,
    ca_file: CaOpt = None,
) -> None:
    """Print shell export lines (the token as $(cat FILE), never its value)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        adapter = get_adapter(client)
        if not adapter.supported:
            raise UnsupportedError(adapter.explain())
        service = _service(app_ctx)
        endpoint = service.endpoint(url)
        chosen = service.resolve_model(model)
        lines = [
            f"# {adapter.display_name} -> local AI server ({adapter.support_level.value})",
            f"# OpenAI base URL: {endpoint.openai_base}",
            f"# Anthropic base URL: {endpoint.anthropic_base}",
            *adapter.env_lines(
                endpoint, chosen, service.token_ref(token_file), service.trust(ca_file)
            ),
        ]
        if app_ctx.console.json_mode:
            app_ctx.console.result({"ok": True, "client": adapter.name, "lines": lines})
        else:
            typer.echo("\n".join(lines))


@app.command("test")
def smoke(
    ctx: typer.Context,
    client: ClientArg,
    *,
    model: ModelOpt = None,
    prompt: Annotated[
        str, typer.Option("--prompt", help="Prompt sent to the client.")
    ] = SMOKE_PROMPT,
    expect: Annotated[
        str, typer.Option("--expect", help="Text the answer must contain.")
    ] = "LOCAL-AI-OK",
    timeout: Annotated[float, typer.Option("--timeout", help="Seconds.")] = DEFAULT_SMOKE_TIMEOUT,
    url: UrlOpt = None,
    token_file: TokenOpt = None,
    ca_file: CaOpt = None,
) -> None:
    """Run the client non-interactively; PASS / FAIL / SKIP (smoke test, not a validation)."""
    app_ctx = get_ctx(ctx)
    console = app_ctx.console
    with handle_errors(app_ctx):
        adapter = get_adapter(client)
        service = _service(app_ctx)
        chosen = service.resolve_model(model) if adapter.supported else ""
        result = service.smoke_test(
            adapter,
            chosen,
            prompt=prompt,
            endpoint=service.endpoint(url),
            token_ref=service.token_ref(token_file),
            timeout=timeout,
            expect=expect,
            trust=service.trust(ca_file),
        )
        message = f"{adapter.name}: {result.status.value.upper()} - {result.detail}"
        if result.status is Status.PASS:
            console.ok(message + " (smoke test, not a full client validation)")
        elif result.status is Status.SKIP:
            console.skip(message)
        else:
            console.fail(message)
        console.result({"ok": result.status is Status.PASS, **result.to_json()})
        if result.status is Status.FAIL:
            raise typer.Exit(int(ExitCode.VERIFY))
        if result.status is Status.SKIP:
            raise typer.Exit(int(ExitCode.PRECHECK))


@app.command("unconfigure")
def unconfigure(ctx: typer.Context, client: ClientArg) -> None:
    """Restore the backups / remove the files written by `clients configure`."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        adapter = get_adapter(client)
        service = _service(app_ctx)
        if service.state_file(adapter).exists():
            app_ctx.confirm(f"revert the local-ai configuration of {adapter.name}?")
        done = service.unconfigure(adapter)
        app_ctx.console.result({"ok": True, "client": adapter.name, "actions": done})


_MARK = {Status.PASS: "ok", Status.WARN: "warn", Status.FAIL: "fail", Status.SKIP: "skip"}


@app.command("check-backend")
def check_backend(
    ctx: typer.Context,
    *,
    url: UrlOpt = None,
    token_file: TokenOpt = None,
    model: ModelOpt = None,
    ca_file: Annotated[
        Path | None,
        typer.Option(
            "--ca-file",
            help="CA bundle for the server certificate (default: the CA of `clients login`).",
            exists=True,
        ),
    ] = None,
    insecure: Annotated[
        bool, typer.Option("--insecure", help="Do not verify TLS (testing only).")
    ] = False,
    timeout: Annotated[float, typer.Option("--timeout", help="Per-request seconds.")] = 120.0,
) -> None:
    """Probe the server's OpenAI / Anthropic / Responses APIs (API conformance only)."""
    app_ctx = get_ctx(ctx)
    console = app_ctx.console
    with handle_errors(app_ctx):
        service = _service(app_ctx)
        endpoint = service.endpoint(url)
        token = service.read_token(service.token_ref(token_file))
        if insecure:
            console.warn("TLS verification disabled (--insecure)")
        trust = service.trust(ca_file)
        verify: bool | str = False if insecure else (str(trust.ca_file) if trust else True)
        console.heading(f"Backend capability probe: {endpoint.base_url}")
        console.warn(DISCLAIMER)

        def report(check: CheckResult) -> None:
            getattr(console, _MARK[check.status])(f"{check.name}: {check.detail}")

        with BackendProbe(
            endpoint.base_url,
            token,
            model=model,
            transport=TRANSPORT_OVERRIDE,
            verify=verify,
            timeout=timeout,
        ) as probe:
            caps = probe.run(progress=report)
        saved = service.save_capabilities(caps)
        rows = []
        for adapter in all_adapters():
            compat, reasons = derive_compatibility(adapter, caps)
            rows.append(
                (adapter.name, adapter.required_api.value, compat.value, "; ".join(reasons))
            )
        console.table(
            f"Client compatibility with this backend ({DISCLAIMER})",
            ("Client", "Needs", "Compatibility", "Notes"),
            rows,
        )
        if saved is not None:
            console.verbose(f"capabilities saved to {saved}")
        console.result(
            {
                "ok": True,
                "capabilities": caps.to_json(),
                "clients": {name: {"compatibility": c, "notes": n} for name, _, c, n in rows},
            }
        )
        # A protocol that is simply not served is information, not a failure; a broken
        # check on a served protocol (or missing auth) is.
        main_checks = {names[0] for names in API_CHECKS.values()}
        if not any(caps.api_available(api) for api in API_CHECKS):
            raise typer.Exit(int(ExitCode.VERIFY))
        if any(c.status is Status.FAIL and c.name not in main_checks for c in caps.checks):
            raise typer.Exit(int(ExitCode.DEGRADED))
