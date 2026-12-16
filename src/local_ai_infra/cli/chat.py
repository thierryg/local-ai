# ruff: noqa: PLC0415 - the web extra (FastAPI, argon2...) is imported only when needed
"""`local-ai chat` commands: the web chat ("prompt web") for end users.

``serve`` runs ``local-ai-chat.service``; ``setup`` enables the chat or switches its front end
after the installation; ``status`` and ``uninstall`` manage it; ``users`` manages the chat
accounts (same store as the console's ``/admin/chat-users``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any

import typer

from local_ai_infra.cli import chat_sso, chat_users
from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import DryRunOpt, JsonOpt, apply_local_flags
from local_ai_infra.core.errors import ExitCode, UsageError
from local_ai_infra.settings.chat import CHAT_FRONTENDS

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext

app = typer.Typer(help="Web chat for end users (login-protected, behind Caddy).",
                  no_args_is_help=True)  # fmt: skip

app.add_typer(chat_users.app, name="users", help="Chat user accounts (create, reset, disable...).")
app.add_typer(chat_users.groups_app, name="groups", help="Groups of chat users (models, 2FA).")
app.add_typer(chat_sso.app, name="sso", help="Single sign-on with an OpenID Connect IdP.")


@app.command("serve")
def serve_cmd(
    ctx: typer.Context,
    port: Annotated[
        int | None, typer.Option("--port", help="Loopback port (default chat.internal_port).")
    ] = None,
) -> None:
    """Run the chat service (what local-ai-chat.service starts)."""
    from local_ai_infra.webchat.server import serve

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        serve(app_ctx, port=port)


@app.command("status")
def status_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Show the chat configuration and state (read-only)."""
    from local_ai_infra.webchat.deploy import chat_status

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        data = chat_status(app_ctx)
        app_ctx.console.kv("Web chat", data)
        app_ctx.console.result(data)
        if data["enabled"] and (data["service"] != "active" or not data["health"]):
            raise typer.Exit(int(ExitCode.DEGRADED))


def _choose_frontend(app_ctx: AppContext, frontend: str | None) -> str:
    current = app_ctx.settings.chat.frontend
    if frontend is None and app_ctx.interactive:
        frontend = typer.prompt(f"Chat front end ({' | '.join(CHAT_FRONTENDS)})", default=current)
    frontend = (frontend or current).strip().lower()
    if frontend not in CHAT_FRONTENDS:
        raise UsageError(f"unknown chat front end: {frontend!r}",
                         hint=f"one of {', '.join(CHAT_FRONTENDS)}")  # fmt: skip
    return frontend


def _chat_config_change(app_ctx: AppContext, updates: dict[str, Any]) -> Any:
    """config.yaml with ``chat:`` updated (validated as a whole: port clashes...)."""
    from local_ai_infra.webadmin.operations import ConfigEditor

    editor = ConfigEditor(app_ctx)
    return editor, editor.propose(lambda data: data.setdefault("chat", {}).update(updates))


@app.command("setup")
def setup_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    frontend: Annotated[
        str | None,
        typer.Option("--frontend", help="builtin | openwebui | librechat (default: current)."),
    ] = None,
    port: Annotated[
        int | None, typer.Option("--port", help="HTTPS port of the chat (chat.public_port).")
    ] = None,
    skip_verify: Annotated[
        bool, typer.Option("--skip-verify", help="Do not run the checks afterwards.")
    ] = False,
    dry_run: DryRunOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Enable the chat, or switch its front end or port (one transaction, rolled back on error)."""
    from local_ai_infra.settings.chat import ChatSettings
    from local_ai_infra.webchat.deploy import install_chat, plan_chat, verify_chat
    from local_ai_infra.webchat.server import web_settings_or_none

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        app_ctx.require_root("web chat setup")
        app_ctx.start_operation_log("chat-setup")
        updates: dict[str, Any] = {"enabled": True, "frontend": _choose_frontend(app_ctx, frontend)}
        if port is not None:
            updates["public_port"] = port
        editor, change = _chat_config_change(app_ctx, updates)
        chat = ChatSettings.model_validate(
            {**app_ctx.settings.chat.model_dump(), **change.data.get("chat", {})}
        )
        web = web_settings_or_none(app_ctx)
        plan = plan_chat(app_ctx, chat, web)
        rows = [(s.description, s.detail) for s in plan.steps]
        if change.changed:
            rows.insert(
                0, (str(change.path), "chat: " + ", ".join(f"{k}={v}" for k, v in updates.items()))
            )
        app_ctx.console.table("Web chat plan", ("Step", "Detail"), rows)
        app_ctx.confirm("Apply this web chat configuration?")
        with app_ctx.transaction("chat-setup") as tx:
            editor.apply(tx, change)
            install_chat(app_ctx, tx, plan, chat, web)
        result: dict[str, Any] = {"ok": True, "frontend": chat.frontend}
        if web is not None:
            result["url"] = chat.public_url(web.server_names()[0])
        if not skip_verify and not app_ctx.dry_run:
            checks = verify_chat(app_ctx, plan, chat)
            for check in checks:
                line = f"{check.name}: {check.detail}"
                if check.ok:
                    app_ctx.console.ok(line)
                elif check.warning:
                    app_ctx.console.warn(line)
                else:
                    app_ctx.console.fail(line)
            result["checks"] = [c.__dict__ for c in checks]
            result["ok"] = all(c.ok or c.warning for c in checks)
        app_ctx.console.result(result)
        if not result["ok"]:
            raise typer.Exit(int(ExitCode.VERIFY))


@app.command("uninstall")
def uninstall_cmd(
    ctx: typer.Context,
    keep_data: Annotated[
        bool, typer.Option("--keep-data", help="Keep the history and front-end data.")
    ] = False,
    dry_run: DryRunOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Remove the chat (service, Caddy site, gateway token, front end). Accounts are kept."""
    from local_ai_infra.webchat.deploy import uninstall_chat

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        app_ctx.require_root("web chat uninstall")
        app_ctx.start_operation_log("chat-uninstall")
        what = "keeping the history" if keep_data else "DELETING the conversation history"
        app_ctx.confirm(f"Remove the web chat ({what})?")
        editor, change = _chat_config_change(app_ctx, {"enabled": False})
        with app_ctx.transaction("chat-uninstall") as tx:
            uninstall_chat(app_ctx, tx, keep_data=keep_data)
            editor.apply(tx, change)
        app_ctx.console.result({"ok": True, "keep_data": keep_data})
