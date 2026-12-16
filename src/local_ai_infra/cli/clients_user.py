"""Workstation commands of ``local-ai clients``: login, logout, status, install, uninstall, setup.

They run as the invoking user on a Linux or macOS workstation (``uv tool install`` /
``pipx install`` of local-ai-infra, base dependencies only): no root, no server extras, no
hardware probing. The commands are registered on the ``clients`` Typer app by
:mod:`local_ai_infra.cli.clients`. User documentation: ``docs/users/cli-quickstart.md``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.text import Text

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.clients.base import ClientAdapter, Scope
from local_ai_infra.clients.install import Action, Installer, InstallPlan, Outcome, select_all
from local_ai_infra.clients.login import LoginRequest, LoginService, list_models
from local_ai_infra.clients.probe import Status
from local_ai_infra.clients.profile import ProfilePaths, load_profile
from local_ai_infra.clients.registry import all_adapters, get_adapter
from local_ai_infra.clients.service import ClientService, PlannedFile
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    AbortedError,
    ExitCode,
    LocalAIError,
    PrecheckError,
    UsageError,
)

#: Test hook: httpx transport used by login / setup / install (no network in unit tests).
TRANSPORT_OVERRIDE: httpx.BaseTransport | None = None

QUICKSTART = "docs/users/cli-quickstart.md"


def _service(app_ctx: AppContext) -> ClientService:
    return ClientService(app_ctx, home=Path.home())


# -- small interactive helpers --------------------------------------------------------------
def ask(app_ctx: AppContext, question: str) -> str:
    """One line from the user (interactive mode only)."""
    if not app_ctx.interactive:
        raise UsageError(f"input required in non-interactive mode: {question}")
    app_ctx.console.rich.print(f"[warn]?[/warn] {question} ", end="")
    return sys.stdin.readline().strip()


def choose_many(app_ctx: AppContext, title: str, options: Sequence[tuple[str, str]]) -> list[str]:
    """Numbered multi-select: ``1 3 4``, ``all`` or empty (cancel)."""
    console = app_ctx.console
    console.heading(title)
    for index, (_, label) in enumerate(options, 1):
        console.print(Text(f"  {index:>2}. {label}"))
    answer = ask(app_ctx, "Numbers separated by spaces, 'all', or Enter to cancel:")
    if not answer:
        raise AbortedError("nothing selected")
    if answer.lower() == "all":
        return [name for name, _ in options]
    chosen: list[str] = []
    for part in answer.replace(",", " ").split():
        if not part.isdigit() or not 1 <= int(part) <= len(options):
            raise UsageError(f"not a choice: {part!r}")
        name = options[int(part) - 1][0]
        if name not in chosen:
            chosen.append(name)
    return chosen


def choose_one(app_ctx: AppContext, title: str, options: Sequence[str]) -> str:
    console = app_ctx.console
    console.heading(title)
    for index, label in enumerate(options, 1):
        console.print(Text(f"  {index:>2}. {label}"))
    answer = ask(app_ctx, f"Number (1-{len(options)}):")
    if not answer.isdigit() or not 1 <= int(answer) <= len(options):
        raise UsageError(f"not a choice: {answer!r}")
    return options[int(answer) - 1]


# -- configuration shared by `configure`, `install --configure` and `setup` ----------------
def apply_configuration(
    app_ctx: AppContext,
    service: ClientService,
    adapter: ClientAdapter,
    model: str,
    *,
    scope: Scope = Scope.USER,
    project_dir: Path | None = None,
    url: str | None = None,
    token_file: Path | None = None,
    ca_file: Path | None = None,
    show_diff: bool = True,
) -> list[PlannedFile]:
    """Render, plan (diff), confirm and write one client's configuration."""
    console = app_ctx.console
    token_ref = service.token_ref(token_file)
    files = service.render(
        adapter,
        model,
        scope=scope,
        endpoint=service.endpoint(url),
        token_ref=token_ref,
        trust=service.trust(ca_file),
    )
    planned = service.plan(files, project_dir)
    for item in planned:
        console.step(f"{item.action}: {item.path} {item.note}".rstrip())
        if show_diff and item.action != "unchanged":
            console.print(Text(item.diff()))
    changes = [p for p in planned if p.action != "unchanged"]
    if changes:
        app_ctx.confirm(f"apply {len(changes)} change(s) for {adapter.name}?")
        service.apply(adapter, planned)
    else:
        console.ok(f"{adapter.name}: already configured, nothing to change")
    if not token_ref.path.exists():
        console.warn(
            f"token file {token_ref.path} does not exist yet: run `local-ai clients login` "
            "(or store your API token there, mode 0600) before running the client"
        )
    for step in adapter.manual_steps:
        console.info(f"manual step: {step}")
    if adapter.wrapper_relpath is not None:
        console.info(f"run the client with: ~/{adapter.wrapper_relpath} (reads the token file)")
    return planned


# -- login / logout / status -----------------------------------------------------------------
def login(
    ctx: typer.Context,
    *,
    server: Annotated[
        str | None,
        typer.Option(
            "--server",
            "-s",
            help="API front address: https://host[:port] (port 8443 by default).",
        ),
    ] = None,
    token_file: Annotated[
        Path | None,
        typer.Option(
            "--token-file",
            help="Use this token file (kept where it is; mode 0600) instead of the prompt.",
            dir_okay=False,
        ),
    ] = None,
    token_stdin: Annotated[
        bool, typer.Option("--token-stdin", help="Read the token from standard input.")
    ] = False,
    ca_file: Annotated[
        Path | None,
        typer.Option("--ca-file", help="PEM file of the server's private CA.", dir_okay=False),
    ] = None,
    fetch_ca: Annotated[
        bool,
        typer.Option(
            "--fetch-ca",
            help="Download the server's CA (TLS mode internal) and confirm its fingerprint.",
        ),
    ] = False,
    chat_url: Annotated[
        str | None,
        typer.Option(
            "--chat-url", help="Chat address serving /_auth/ca.pem (default https://<host>)."
        ),
    ] = None,
    ca_fingerprint: Annotated[
        str | None,
        typer.Option(
            "--ca-fingerprint",
            help="Expected SHA-256 of the CA (from your administrator): non-interactive TOFU.",
        ),
    ] = None,
    no_verify: Annotated[
        bool, typer.Option("--no-verify", help="Store without checking the token (offline).")
    ] = False,
) -> None:
    """Connect this workstation: store the server URL, your token and the CA (no root)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        payload, _ = run_login(
            app_ctx,
            server=server,
            token_file=token_file,
            token_stdin=token_stdin,
            ca_file=ca_file,
            fetch_ca=fetch_ca,
            chat_url=chat_url,
            ca_fingerprint=ca_fingerprint,
            verify=not no_verify,
        )
        app_ctx.console.result(payload)


def run_login(
    app_ctx: AppContext,
    *,
    server: str | None,
    token_file: Path | None = None,
    token_stdin: bool = False,
    ca_file: Path | None = None,
    fetch_ca: bool = False,
    chat_url: str | None = None,
    ca_fingerprint: str | None = None,
    verify: bool = True,
    next_steps: bool = True,
) -> tuple[dict[str, object], list[str]]:
    """Run the login flow; ``(JSON payload, models available to the account)``."""
    console = app_ctx.console
    home = Path.home()
    previous = load_profile(ProfilePaths(home))
    if server is None and previous is not None and previous.server:
        server = previous.server
    if server is None:
        server = ask(app_ctx, "Server address given by your administrator (https://host):")
    request = LoginRequest(
        server=server,
        token_file=token_file,
        token_stdin=sys.stdin.read() if token_stdin else None,
        ca_file=ca_file,
        fetch_ca=fetch_ca,
        chat_url=chat_url,
        ca_fingerprint=ca_fingerprint,
        verify=verify,
    )
    service = LoginService(app_ctx, home=home, environ=os.environ, transport=TRANSPORT_OVERRIDE)
    result = service.login(request, previous)
    for warning in result.warnings:
        console.warn(warning)
    profile = result.profile
    if result.models:
        console.table("Models available to your account", ("Model",), [(m,) for m in result.models])
    elif verify and not app_ctx.dry_run:
        console.warn("no model is allowed for your account yet: ask your administrator")
    console.kv(
        "Workstation profile",
        {
            "server": f"{profile.server}/v1",
            "token file": profile.token_file,
            "CA": profile.ca_file or "system trust store",
            "CA fingerprint": profile.ca_fingerprint or "-",
            "profile": str(ProfilePaths(home).profile),
        },
    )
    if next_steps:
        console.info(
            "next: `local-ai clients install --all` then `local-ai clients configure NAME`"
        )
        console.info("or everything at once: `local-ai clients setup` (guide: " + QUICKSTART + ")")
    payload: dict[str, object] = {
        "ok": True,
        "server": profile.server,
        "token_file": profile.token_file,
        "ca_file": profile.ca_file,
        "ca_fingerprint": profile.ca_fingerprint,
        "models": result.models,
        "written": [str(p) for p in result.written],
    }
    return payload, result.models


def logout(
    ctx: typer.Context,
    *,
    forget: Annotated[
        bool,
        typer.Option("--forget", help="Also remove client.toml, ca.pem and ca-bundle.pem."),
    ] = False,
) -> None:
    """Remove the stored token from this workstation (revoke it on 'My account' too)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        service = LoginService(app_ctx, home=Path.home(), environ=os.environ)
        done = service.logout(forget=forget)
        for line in done:
            app_ctx.console.ok(line)
        if not done:
            app_ctx.console.info("nothing stored: already logged out")
        app_ctx.console.warn(
            "the token itself stays VALID on the server until it expires: revoke it on the "
            "chat 'My account' page if this machine is lost or no longer used"
        )
        app_ctx.console.result({"ok": True, "actions": done})


def status(ctx: typer.Context) -> None:
    """Show the workstation profile and check the token (models available to you)."""
    app_ctx = get_ctx(ctx)
    console = app_ctx.console
    with handle_errors(app_ctx):
        service = _service(app_ctx)
        profile = service.profile
        if profile is None or not profile.server:
            raise PrecheckError(
                "not logged in on this workstation",
                hint="run `local-ai clients login --server https://<host>`",
            )
        token_ref = service.token_ref()
        trust = service.trust()
        models = list_models(
            profile.server,
            service.read_token(token_ref),
            ca_file=trust.ca_file if trust else None,
            transport=TRANSPORT_OVERRIDE,
        )
        console.kv(
            "Workstation profile",
            {
                "server": f"{profile.server}/v1",
                "token file": str(token_ref.path),
                "CA": profile.ca_file or "system trust store",
                "default model": profile.default_model or "-",
            },
        )
        console.ok(f"token accepted: {len(models)} model(s): {', '.join(models) or '-'}")
        console.result({"ok": True, "server": profile.server, "models": models})


# -- install / uninstall -----------------------------------------------------------------------
def _install_selection(
    app_ctx: AppContext, clients: list[str] | None, all_clients: bool
) -> tuple[list[ClientAdapter], dict[str, str]]:
    adapters = all_adapters()
    eligible, skipped = select_all(adapters)
    if clients:
        return [get_adapter(name) for name in clients], {}
    if all_clients:
        return eligible, skipped
    options = [
        (a.name, f"{a.name:<12} {a.display_name} ({a.support_level.value})") for a in eligible
    ]
    names = choose_many(app_ctx, "Which CLI clients do you want to install?", options)
    return [get_adapter(n) for n in names], {}


def _print_plans(app_ctx: AppContext, plans: list[InstallPlan]) -> None:
    console = app_ctx.console
    console.table(
        "Installation plan (official methods, current user only, no sudo)",
        ("Client", "Action", "Method", "Version", "Notes"),
        [
            (
                p.adapter.name,
                p.action.value,
                p.method.display() if p.method and p.action is Action.INSTALL else "-",
                (p.detection.version or "?")
                if p.action is Action.PRESENT and p.detection
                else p.version_label
                if p.action is Action.INSTALL
                else "-",
                p.reason if p.action is not Action.INSTALL else "",
            )
            for p in plans
        ],
    )
    for plan in plans:
        if plan.action is Action.BLOCKED:
            console.warn(f"{plan.adapter.name}: missing prerequisites (nothing installed for you):")
            for missing in plan.missing:
                console.info(f"  - {missing}")
            console.info(f"  {plan.reason}")


def run_install(
    app_ctx: AppContext,
    adapters: list[ClientAdapter],
    skipped: dict[str, str],
) -> list[Outcome]:
    installer = Installer(
        app_ctx, home=Path.home(), environ=os.environ, transport=TRANSPORT_OVERRIDE
    )
    installer.refuse_root()
    tc = installer.toolchain()
    plans = installer.plan(adapters, tc)
    _print_plans(app_ctx, plans)
    to_install = [p for p in plans if p.action is Action.INSTALL]
    non_script = [p for p in to_install if p.method and p.method.kind.value != "script"]
    if non_script:
        app_ctx.confirm(
            f"install {len(non_script)} client(s) with npm/uv/pipx/brew as your user? "
            "(vendor scripts are confirmed one by one)"
        )
    outcomes: list[Outcome] = []
    for plan in plans:
        try:
            outcomes.append(installer.execute(plan, tc))
        except AbortedError as exc:
            outcomes.append(Outcome(plan.adapter.name, "declined", detail=exc.message))
        except LocalAIError as exc:
            outcomes.append(Outcome(plan.adapter.name, "failed", detail=exc.message))
    outcomes += [Outcome(name, "skipped", detail=reason) for name, reason in skipped.items()]
    app_ctx.console.table(
        "Result",
        ("Client", "Version", "Result", "Details"),
        [(o.client, o.version, o.result, o.detail) for o in outcomes],
    )
    return outcomes


INSTALLED = ("installed", "already installed", "installed, not on PATH", "dry-run")


def install(
    ctx: typer.Context,
    clients: Annotated[
        list[str] | None, typer.Argument(help="Clients to install (default: interactive menu).")
    ] = None,
    *,
    all_clients: Annotated[
        bool,
        typer.Option("--all", help="Every native/experimental terminal CLI client."),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Show the plan; install nothing.")
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Confirm installs and vendor scripts.")
    ] = False,
    configure: Annotated[
        bool, typer.Option("--configure", help="Then run `configure` for the installed clients.")
    ] = False,
    model: Annotated[
        str | None, typer.Option("--model", "-m", help="Model for --configure.")
    ] = None,
) -> None:
    """Install CLI clients for your user with their official method (never sudo)."""
    app_ctx = get_ctx(ctx)
    _local_flags(app_ctx, dry_run=dry_run, yes=yes)
    with handle_errors(app_ctx):
        if clients and all_clients:
            raise UsageError("give client names or --all, not both")
        adapters, skipped = _install_selection(app_ctx, clients, all_clients)
        outcomes = run_install(app_ctx, adapters, skipped)
        configured: list[str] = []
        if configure:
            service = _service(app_ctx)
            chosen = service.resolve_model(model)
            for outcome in outcomes:
                adapter = get_adapter(outcome.client)
                if outcome.result in INSTALLED and adapter.supported:
                    app_ctx.console.heading(f"Configure {adapter.display_name}")
                    apply_configuration(app_ctx, service, adapter, chosen, show_diff=False)
                    configured.append(adapter.name)
            service.save_default_model(chosen)
        app_ctx.console.result(
            {
                "ok": not any(o.result == "failed" for o in outcomes),
                "results": [o.to_json() for o in outcomes],
                "configured": configured,
            }
        )
        if any(o.result == "failed" for o in outcomes):
            raise typer.Exit(int(ExitCode.FAILURE))
        if any(o.result == "missing prerequisites" for o in outcomes):
            raise typer.Exit(int(ExitCode.PRECHECK))


def _local_flags(app_ctx: AppContext, *, dry_run: bool, yes: bool) -> None:
    """``--dry-run`` / ``--yes`` given after the sub-command (same as the global flags)."""
    if dry_run:
        app_ctx.dry_run = True
        app_ctx.cmd.dry_run = True
    if yes:
        app_ctx.assume_yes = True


def uninstall(
    ctx: typer.Context,
    client: Annotated[str, typer.Argument(help="Client to uninstall.")],
    *,
    dry_run: Annotated[bool, typer.Option("--dry-run", "-n", help="Show; change nothing.")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
) -> None:
    """Uninstall a client when its official route has an uninstall command (npm, uv, pipx, brew)."""
    app_ctx = get_ctx(ctx)
    _local_flags(app_ctx, dry_run=dry_run, yes=yes)
    console = app_ctx.console
    with handle_errors(app_ctx):
        adapter = get_adapter(client)
        installer = Installer(app_ctx, home=Path.home(), environ=os.environ)
        installer.refuse_root()
        argv, manual = installer.uninstall_command(adapter)
        if argv is None:
            console.warn(f"{adapter.name}: no uninstall command for this install route")
            for step in manual:
                console.info(f"manual step: {step}")
            console.result({"ok": False, "client": adapter.name, "manual_steps": manual})
            raise typer.Exit(int(ExitCode.UNSUPPORTED))
        app_ctx.confirm(f"run `{' '.join(argv)}`?")
        app_ctx.cmd.run(argv, timeout=600)
        installer.forget(adapter)
        console.ok(f"{adapter.name}: uninstalled")
        console.info(
            f"its local-ai configuration is kept: `local-ai clients unconfigure {adapter.name}` "
            "removes it"
        )
        console.result({"ok": True, "client": adapter.name, "command": argv})


# -- setup ---------------------------------------------------------------------------------------
def setup(
    ctx: typer.Context,
    *,
    server: Annotated[
        str | None, typer.Option("--server", "-s", help="API front https://host[:port].")
    ] = None,
    client: Annotated[
        list[str] | None,
        typer.Option("--client", "-c", help="Client to set up (repeatable; default: menu)."),
    ] = None,
    all_clients: Annotated[
        bool, typer.Option("--all", help="Every native/experimental terminal CLI client.")
    ] = False,
    model: Annotated[
        str | None, typer.Option("--model", "-m", help="Model (default: menu of your models).")
    ] = None,
    fetch_ca: Annotated[
        bool, typer.Option("--fetch-ca", help="Download and confirm the server CA at login.")
    ] = False,
    ca_file: Annotated[
        Path | None, typer.Option("--ca-file", help="Server CA file for login.", dir_okay=False)
    ] = None,
    ca_fingerprint: Annotated[
        str | None, typer.Option("--ca-fingerprint", help="Expected CA SHA-256 (login).")
    ] = None,
    token_file: Annotated[
        Path | None,
        typer.Option("--token-file", help="Token file for login.", dir_okay=False),
    ] = None,
    no_install: Annotated[
        bool, typer.Option("--no-install", help="Configure installed clients only.")
    ] = False,
    no_test: Annotated[bool, typer.Option("--no-test", help="Skip the smoke tests.")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Confirm every step.")] = False,
) -> None:
    """Guided setup: login -> pick clients -> install -> configure -> test -> how to run."""
    app_ctx = get_ctx(ctx)
    _local_flags(app_ctx, dry_run=False, yes=yes)
    console = app_ctx.console
    with handle_errors(app_ctx):
        home = Path.home()
        # 1. login (reuse a working profile)
        console.heading("Step 1/6: sign in to the local AI server")
        service = _service(app_ctx)
        models = _existing_login(service) if server is None else None
        if models is None:
            _, models = run_login(
                app_ctx,
                server=server,
                token_file=token_file,
                ca_file=ca_file,
                fetch_ca=fetch_ca,
                ca_fingerprint=ca_fingerprint,
                next_steps=False,
            )
            service = _service(app_ctx)  # reload the fresh profile
        else:
            console.ok(f"already signed in: {len(models)} model(s) available")
        # 2. clients
        console.heading("Step 2/6: choose your CLI clients")
        adapters, skipped = _install_selection(app_ctx, client, all_clients)
        # 3. install
        console.heading("Step 3/6: install (official methods, your user only)")
        if no_install:
            outcomes = [
                Outcome(
                    a.name, "already installed" if a.detect(app_ctx.cmd).installed else "skipped"
                )
                for a in adapters
            ]
        else:
            outcomes = run_install(app_ctx, adapters, skipped)
        ready = [
            get_adapter(o.client)
            for o in outcomes
            if o.result in INSTALLED and get_adapter(o.client).supported
        ]
        if not ready:
            raise PrecheckError(
                "no client installed: nothing to configure",
                hint="install the missing prerequisites listed above, then run setup again",
            )
        # 4. model
        console.heading("Step 4/6: choose the model")
        chosen = _pick_model(app_ctx, service, model, models)
        service.save_default_model(chosen)
        # 5. configure
        console.heading("Step 5/6: configure")
        for adapter in ready:
            console.step(f"{adapter.display_name} ({adapter.support_level.value})")
            for note in adapter.unverified:
                console.warn(f"UNVERIFIED: {note}")
            apply_configuration(app_ctx, service, adapter, chosen, show_diff=False)
        # 6. test
        console.heading("Step 6/6: smoke tests")
        results: dict[str, str] = {}
        if no_test:
            console.skip("smoke tests skipped (--no-test)")
        else:
            for adapter in ready:
                smoke = service.smoke_test(
                    adapter,
                    chosen,
                    prompt="Reply with exactly: LOCAL-AI-OK",
                    endpoint=service.endpoint(),
                    token_ref=service.token_ref(),
                    trust=service.trust(),
                    timeout=300.0,
                )
                results[adapter.name] = smoke.status.value
                line = f"{adapter.name}: {smoke.status.value.upper()} - {smoke.detail}"
                if smoke.status is Status.PASS:
                    console.ok(line)
                elif smoke.status is Status.SKIP:
                    console.skip(line)
                else:
                    console.fail(line)
        _summary(app_ctx, service, ready=ready, model=chosen, results=results, home=home)
        console.result(
            {
                "ok": all(r != "fail" for r in results.values()),
                "model": chosen,
                "clients": [a.name for a in ready],
                "tests": results,
                "install": [o.to_json() for o in outcomes],
            }
        )


def _existing_login(service: ClientService) -> list[str] | None:
    """Models of a working stored login, ``None`` when a (new) login is needed."""
    profile = service.profile
    if profile is None or not profile.server:
        return None
    try:
        token = service.read_token(service.token_ref())
        trust = service.trust()
        return list_models(
            profile.server,
            token,
            ca_file=trust.ca_file if trust else None,
            transport=TRANSPORT_OVERRIDE,
        )
    except LocalAIError as exc:
        service.ctx.console.warn(f"stored login not usable ({exc.message}): signing in again")
        return None


def _pick_model(
    app_ctx: AppContext, service: ClientService, model: str | None, models: list[str]
) -> str:
    if model:
        if models and model not in models:
            raise UsageError(
                f"model {model!r} is not allowed for your account",
                hint="allowed: " + ", ".join(models),
            )
        return model
    previous = service.profile.default_model if service.profile else None
    if previous and previous in models and not app_ctx.interactive:
        return previous
    if len(models) == 1:
        app_ctx.console.ok(f"model: {models[0]} (the only one allowed for your account)")
        return models[0]
    if not models:
        raise PrecheckError(
            "no model is allowed for your account", hint="ask your administrator to allow one"
        )
    if not app_ctx.interactive:
        raise UsageError("several models are available: pass --model", hint=", ".join(models))
    return choose_one(app_ctx, "Which model should the clients use?", models)


def _summary(
    app_ctx: AppContext,
    service: ClientService,
    *,
    ready: list[ClientAdapter],
    model: str,
    results: dict[str, str],
    home: Path,
) -> None:
    console = app_ctx.console
    rows = []
    for adapter in ready:
        files = [
            p.replace(str(home), "~", 1)
            for p in service.configured_files(adapter)
            if not adapter.wrapper_relpath or not p.endswith(str(adapter.wrapper_relpath))
        ]
        rows.append(
            (
                adapter.name,
                f"~/{adapter.wrapper_relpath}" if adapter.wrapper_relpath else "-",
                ", ".join(files) or "(wrapper only)",
                results.get(adapter.name, "-"),
            )
        )
    console.table(
        f"Ready: model {model} (smoke tests are not full validations)",
        ("Client", "Run with", "Files written", "Test"),
        rows,
    )
    console.info(f"your API token stays in {service.token_ref().path} (mode 0600, never copied)")
    console.info("backups and journal: ~/.local/state/local-ai/ (`clients unconfigure` restores)")
    local_bin = str(home / ".local" / "bin")
    if local_bin not in os.environ.get("PATH", "").split(os.pathsep):
        console.warn(f"{local_bin} is not on PATH: add it to run the *-local wrappers by name")
    console.info(f"full guide: {QUICKSTART}")
