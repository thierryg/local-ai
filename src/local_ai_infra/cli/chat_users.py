# ruff: noqa: PLC0415 - the web extra (argon2) is imported only by the commands that need it
"""`local-ai chat users` and `local-ai chat groups`: chat accounts from the command line.

Mirror of the console pages ``/admin/chat-users`` and ``/admin/chat-groups``. Every
mutation needs root (or a relocated ``LOCAL_AI_ROOT``), is written through a transaction
(atomic, backed up, journaled, rolled back on error), mirrored to the operation log, and
leaves the files owned by the service user so the console and the chat service can keep
writing them. Passwords are read from a file, prompted twice (never echoed) or generated
and printed once; they never appear in logs or ``--json`` output except the one-time
generated value.
"""

from __future__ import annotations

import getpass
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import DryRunOpt, JsonOpt, apply_local_flags
from local_ai_infra.core.errors import AbortedError, UsageError

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webchat.users import ChatUser, ChatUserStore

app = typer.Typer(help="Chat user accounts of the web chat.", no_args_is_help=True)
groups_app = typer.Typer(help="Groups of chat users (allowed models, 2FA).", no_args_is_help=True)

UserArg = Annotated[str, typer.Argument(help="Chat user name.")]
YesOpt = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")]
PasswordFileOpt = Annotated[
    Path | None,
    typer.Option("--password-file", help="Read the temporary password from this file."),
]
GenerateOpt = Annotated[
    bool, typer.Option("--generate", help="Generate a temporary password (printed once).")
]
ModelsOpt = Annotated[
    list[str] | None,
    typer.Option("--models", "-m", help="Allowed model or fnmatch pattern (repeat)."),
]
AllModelsOpt = Annotated[
    bool, typer.Option("--all-models", help="No user-level model restriction.")
]


# -- helpers -------------------------------------------------------------------------------------
def _store(app_ctx: AppContext) -> ChatUserStore:
    from local_ai_infra.webchat.users import ChatUserStore

    return ChatUserStore(app_ctx.paths)


@contextmanager
def _mutation(app_ctx: AppContext, name: str, what: str) -> Iterator[Transaction | None]:
    """Root check, operation log and a transaction; ``None`` in dry-run (nothing written:
    the stores need their lock files, which a dry run must not create)."""
    app_ctx.require_root(what)
    if app_ctx.dry_run:
        app_ctx.console.dry(f"would {what}")
        yield None
        return
    app_ctx.start_operation_log("chat-users")
    with app_ctx.transaction(name) as tx:
        yield tx
        _own(app_ctx, tx)


def _own(app_ctx: AppContext, tx: Transaction) -> None:
    """Files written as root stay usable by the console and the chat service."""
    from local_ai_infra.webadmin.stores import tokens_file
    from local_ai_infra.webchat.users import chat_dir

    if app_ctx.paths.root != Path("/") and not app_ctx.is_root():
        app_ctx.console.debug("chown skipped (relocated root, not root)")
        return
    server = app_ctx.settings.server
    owner = f"{server.service_user}:{server.service_group}"
    targets = [str(chat_dir(app_ctx.paths))] if chat_dir(app_ctx.paths).exists() else []
    if targets:
        tx.run(["chown", "-R", owner, *targets], description="chat store owned by the service user")
    tokens = tokens_file(app_ctx.paths)
    files = [str(p) for p in (tokens, tokens.with_name(tokens.name + ".lock")) if p.exists()]
    if files:
        tx.run(["chown", owner, *files], description="token store owned by the service user")


def _require_user(app_ctx: AppContext, name: str) -> ChatUser:
    user = _store(app_ctx).get(name)
    if user is None:
        raise UsageError(f"no chat user named {name!r}", hint="local-ai chat users list")
    return user


def _password(
    app_ctx: AppContext, user: str, password_file: Path | None, generate: bool
) -> tuple[str, bool]:
    """(password, generated)."""
    from local_ai_infra.webadmin.setup import read_password_file
    from local_ai_infra.webchat.admin import generate_password

    if generate:
        return generate_password(user), True
    if password_file is not None:
        return read_password_file(password_file, app_ctx.console), False
    if not app_ctx.interactive:
        raise AbortedError(
            "no password source in non-interactive mode",
            hint="use --password-file FILE, --generate, or --invite",
        )
    password = getpass.getpass(f"Temporary password for '{user}': ")
    if getpass.getpass("Repeat the password: ") != password:
        raise UsageError("the two passwords differ")
    return password, False


def _models(models: list[str] | None, all_models: bool) -> list[str] | None:
    from local_ai_infra.webchat.admin import parse_models

    return parse_models(" ".join(models or []), all_models=all_models)


def _sync(app_ctx: AppContext, name: str, user: ChatUser | None) -> str:
    from local_ai_infra.webchat.admin import sync_user

    result = sync_user(app_ctx, name, user)
    if result.status == "error":
        app_ctx.console.warn(
            f"the {result.frontend} front end was not updated: {result.detail} "
            "(access rules apply anyway at the next request)"
        )
    return result.status


def _row(user: ChatUser, groups: dict[str, Any]) -> dict[str, Any]:
    from local_ai_infra.webchat.users import effective_models

    data = user.public()
    data["effective_models"] = effective_models(user, groups)
    return data


def _mail(
    app_ctx: AppContext, kind: str, user: ChatUser, secret: str | None, print_link: bool
) -> dict[str, Any]:
    """Send an e-mail; with ``--print-link`` (or when sending fails) report the link."""
    from local_ai_infra.notify import chat as notify_chat

    if secret is not None and print_link:
        link = notify_chat.chat_link_url(app_ctx, secret)
        app_ctx.console.warn("one-time link (deliver it through a trusted channel):")
        typer.echo(link)
        return {"mail": "not-sent", "link": link}
    senders: dict[str, Callable[..., None]] = {
        "invitation": notify_chat.send_invitation,
        "password-reset": notify_chat.send_password_reset,
    }
    if secret is not None:
        senders[kind](app_ctx, user, secret)
    elif kind == "mfa-reset":
        notify_chat.send_mfa_reset(app_ctx, user)
    else:
        notify_chat.send_account_disabled(app_ctx, user)
    app_ctx.console.ok(f"{kind} e-mail sent to {user.email}")
    return {"mail": "sent"}


# -- users ---------------------------------------------------------------------------------------
@app.command("list")
def list_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """List chat users (never the password hashes)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        store = _store(app_ctx)
        groups = store.load_groups()
        users = [_row(u, groups) for u in store.all()]
        app_ctx.console.table(
            "Chat users",
            ("User", "Name", "E-mail", "State", "Groups", "Models", "2FA", "Updated"),
            [
                (
                    u["username"],
                    u["display_name"],
                    u["email"],
                    "disabled" if u["disabled"] else (
                        "invited" if u["invitation_pending"] else (
                            "must change password" if u["must_change_password"] else "enabled")),
                    ", ".join(u["groups"]) or "-",
                    "all" if u["effective_models"] is None else ", ".join(u["effective_models"]),
                    "enrolled" if u["mfa_enabled"] else ("required" if u["mfa_required"] else "-"),
                    u["updated"],
                )
                for u in users
            ],
        )  # fmt: skip
        app_ctx.console.result({"ok": True, "users": users, "groups": sorted(groups)})


@app.command("add")
def add_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    user: UserArg,
    email: Annotated[str, typer.Option("--email", help="E-mail address (the account key).")],
    first_name: Annotated[str, typer.Option("--first-name", help="First name.")] = "",
    last_name: Annotated[str, typer.Option("--last-name", help="Last name.")] = "",
    group: Annotated[
        list[str] | None, typer.Option("--group", "-g", help="Group membership (repeat).")
    ] = None,
    models: ModelsOpt = None,
    all_models: AllModelsOpt = False,
    mfa_required: Annotated[
        bool, typer.Option("--mfa-required", help="Require a second factor.")
    ] = False,
    password_file: PasswordFileOpt = None,
    generate: GenerateOpt = False,
    invite: Annotated[
        bool, typer.Option("--invite", help="No password: e-mail an invitation link.")
    ] = False,
    print_link: Annotated[
        bool, typer.Option("--print-link", help="With --invite: print the link, send nothing.")
    ] = False,
    json_out: JsonOpt = False,
    dry_run: DryRunOpt = False,
) -> None:
    """Create a chat user (temporary password, generated password, or invitation)."""
    from local_ai_infra.webchat.admin import default_models

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        if sum((invite, generate, password_file is not None)) > 1:
            raise UsageError("choose one of --invite, --generate, --password-file")
        password, generated = (None, False) if invite else _password(
            app_ctx, user, password_file, generate)  # fmt: skip
        allowed = _models(models, all_models)
        if not models and not all_models:
            allowed = default_models(app_ctx)
        result: dict[str, Any] = {"ok": True, "user": user}
        with _mutation(app_ctx, "chat-user-create", f"create chat user {user}") as tx:
            if tx is None:
                app_ctx.console.result({**result, "dry_run": True})
                return
            store = _store(app_ctx)
            created = store.create(
                tx, user, password, email=email, first_name=first_name, last_name=last_name,
                actor="cli", groups=group or (), allowed_models=allowed,
                mfa_required=mfa_required,
            )  # fmt: skip
            secret = None
            if invite:
                ttl = app_ctx.settings.chat.link_ttl_hours
                secret = store.create_link(tx, user, "invite", actor="cli", ttl_hours=ttl)
        app_ctx.console.ok(f"chat user '{user}' created")
        result["sync"] = _sync(app_ctx, user, created)
        if secret is not None:
            result.update(_mail(app_ctx, "invitation", created, secret, print_link))
        elif generated:
            app_ctx.console.warn("temporary password (shown once; must be changed at first login):")
            typer.echo(password)
            result["password"] = password
        app_ctx.console.result(result)


@app.command("show")
def show_cmd(ctx: typer.Context, user: UserArg, json_out: JsonOpt = False) -> None:
    """Show one chat user and its personal tokens."""
    from local_ai_infra.webchat.personal_tokens import list_personal_tokens

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        record = _require_user(app_ctx, user)
        data = _row(record, _store(app_ctx).load_groups())
        tokens = [t.public() for t in list_personal_tokens(app_ctx.paths, user)]
        app_ctx.console.kv(f"Chat user {user}", {k: v for k, v in data.items() if k != "extra"})
        app_ctx.console.result({"ok": True, "user": data, "tokens": tokens})


@app.command("passwd")
def passwd_cmd(
    ctx: typer.Context,
    user: UserArg,
    password_file: PasswordFileOpt = None,
    generate: GenerateOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Admin reset: set a temporary password the user must change at next login."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        _require_user(app_ctx, user)
        password, generated = _password(app_ctx, user, password_file, generate)
        with _mutation(app_ctx, "chat-user-password", f"reset the password of {user}") as tx:
            if tx is None:
                return
            updated = _store(app_ctx).set_password(tx, user, password, must_change=True)
        app_ctx.console.ok(f"password of '{user}' reset (must be changed at next login)")
        result: dict[str, Any] = {"ok": True, "user": user, "sync": _sync(app_ctx, user, updated)}
        if generated:
            app_ctx.console.warn("temporary password (shown once):")
            typer.echo(password)
            result["password"] = password
        app_ctx.console.result(result)


def _link_cmd(ctx: typer.Context, user: str, purpose: str, print_link: bool) -> None:
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        record = _require_user(app_ctx, user)
        if purpose == "invite" and record.has_password:
            raise UsageError(f"{user} already has a password", hint="use send-reset")
        if record.disabled:
            raise UsageError(f"{user} is disabled", hint=f"local-ai chat users enable {user}")
        with _mutation(
            app_ctx, f"chat-user-{purpose}", f"create a {purpose} link for {user}"
        ) as tx:
            if tx is None:
                return
            ttl = app_ctx.settings.chat.link_ttl_hours
            link_purpose: Any = purpose
            secret = _store(app_ctx).create_link(tx, user, link_purpose, actor="cli", ttl_hours=ttl)
        kind = "invitation" if purpose == "invite" else "password-reset"
        app_ctx.console.result({"ok": True, "user": user,
                                **_mail(app_ctx, kind, record, secret, print_link)})  # fmt: skip


PrintLinkOpt = Annotated[
    bool, typer.Option("--print-link", help="Print the one-time link instead of e-mailing it.")
]


@app.command("invite")
def invite_cmd(ctx: typer.Context, user: UserArg, print_link: PrintLinkOpt = False) -> None:
    """(Re)send the invitation e-mail of a user without a password."""
    _link_cmd(ctx, user, "invite", print_link)


@app.command("send-reset")
def send_reset_cmd(ctx: typer.Context, user: UserArg, print_link: PrintLinkOpt = False) -> None:
    """E-mail a one-time password-reset link."""
    _link_cmd(ctx, user, "reset", print_link)


@app.command("reset-mfa")
def reset_mfa_cmd(ctx: typer.Context, user: UserArg, yes: YesOpt = False) -> None:
    """Remove the user's authenticator (lost device); a notice e-mail is sent best effort."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        _require_user(app_ctx, user)
        if not yes:
            app_ctx.confirm(f"Remove the second factor of chat user '{user}'?")
        with _mutation(app_ctx, "chat-user-reset-mfa", f"reset the 2FA of {user}") as tx:
            if tx is None:
                return
            updated = _store(app_ctx).reset_mfa(tx, user)
        app_ctx.console.ok(f"second factor of '{user}' removed")
        result: dict[str, Any] = {"ok": True, "user": user}
        try:
            result.update(_mail(app_ctx, "mfa-reset", updated, None, False))
        except Exception as exc:  # noqa: BLE001 - the reset is done; report the notice failure
            app_ctx.console.warn(f"notice e-mail not sent: {exc}")
            result["mail"] = "failed"
        app_ctx.console.result(result)


def _set_disabled(ctx: typer.Context, user: str, disabled: bool) -> None:
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        _require_user(app_ctx, user)
        verb = "disable" if disabled else "enable"
        with _mutation(app_ctx, f"chat-user-{verb}", f"{verb} chat user {user}") as tx:
            if tx is None:
                return
            updated = _store(app_ctx).update(tx, user, disabled=disabled)
        app_ctx.console.ok(f"chat user '{user}' {verb}d")
        app_ctx.console.result({"ok": True, "user": user, "disabled": disabled,
                                "sync": _sync(app_ctx, user, updated)})  # fmt: skip


@app.command("disable")
def disable_cmd(ctx: typer.Context, user: UserArg) -> None:
    """Disable an account: sessions and personal tokens stop at the next request."""
    _set_disabled(ctx, user, True)


@app.command("enable")
def enable_cmd(ctx: typer.Context, user: UserArg) -> None:
    """Enable a disabled account."""
    _set_disabled(ctx, user, False)


def _update(ctx: typer.Context, user: str, what: str, **fields: Any) -> None:
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        _require_user(app_ctx, user)
        with _mutation(app_ctx, "chat-user-update", f"update chat user {user} ({what})") as tx:
            if tx is None:
                return
            updated = _store(app_ctx).update(tx, user, **fields)
        app_ctx.console.ok(f"chat user '{user}' updated")
        app_ctx.console.result({"ok": True, "user": updated.public(),
                                "sync": _sync(app_ctx, user, updated)})  # fmt: skip


@app.command("set-models")
def set_models_cmd(
    ctx: typer.Context,
    user: UserArg,
    patterns: Annotated[list[str] | None, typer.Argument(help="Models or patterns.")] = None,
    all_models: Annotated[
        bool, typer.Option("--all", help="Remove the user-level list (the groups decide).")
    ] = False,
) -> None:
    """Set the user-level allowed models."""
    if not patterns and not all_models:
        raise typer.BadParameter("give patterns or --all")
    _update(ctx, user, "models", allowed_models=_models(patterns, all_models))


@app.command("set-groups")
def set_groups_cmd(
    ctx: typer.Context,
    user: UserArg,
    groups: Annotated[list[str] | None, typer.Argument(help="Groups (none = no group).")] = None,
) -> None:
    """Replace the user's group memberships."""
    _update(ctx, user, "groups", groups=groups or [])


@app.command("update")
def update_cmd(
    ctx: typer.Context,
    user: UserArg,
    first_name: Annotated[str | None, typer.Option("--first-name")] = None,
    last_name: Annotated[str | None, typer.Option("--last-name")] = None,
    mfa_required: Annotated[
        bool | None, typer.Option("--mfa-required/--no-mfa-required", help="Require 2FA.")
    ] = None,
) -> None:
    """Change names or the second-factor requirement."""
    _update(ctx, user, "profile", first_name=first_name, last_name=last_name,
            mfa_required=mfa_required)  # fmt: skip


@app.command("delete")
def delete_cmd(ctx: typer.Context, user: UserArg, yes: YesOpt = False) -> None:
    """Delete an account and revoke its personal API tokens."""
    from local_ai_infra.webchat.admin import delete_user

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        _require_user(app_ctx, user)
        if not yes:
            app_ctx.confirm(f"Delete chat user '{user}' and revoke its personal tokens?")
        with _mutation(app_ctx, "chat-user-delete", f"delete chat user {user}") as tx:
            if tx is None:
                return
            _, revoked = delete_user(tx, app_ctx.paths, user, "cli")
        app_ctx.console.ok(f"chat user '{user}' deleted ({revoked} personal token(s) revoked)")
        app_ctx.console.result({"ok": True, "deleted": user, "tokens_revoked": revoked,
                                "sync": _sync(app_ctx, user, None)})  # fmt: skip


# -- personal tokens -------------------------------------------------------------------------------
@app.command("tokens")
def tokens_cmd(ctx: typer.Context, user: UserArg, json_out: JsonOpt = False) -> None:
    """List the personal API tokens of a user (never the secrets)."""
    from local_ai_infra.webchat.personal_tokens import expired, list_personal_tokens

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        _require_user(app_ctx, user)
        records = list_personal_tokens(app_ctx.paths, user)
        rows = []
        for record in records:
            state = "revoked" if not record.active else ("expired" if expired(record) else "active")
            rows.append((record.id, record.extra.get("label", ""), record.hint, record.created,
                         record.extra.get("expires", "-"), state))  # fmt: skip
        columns = ("Id", "Label", "Token", "Created", "Expires", "State")
        app_ctx.console.table(f"Personal tokens of {user}", columns, rows)
        app_ctx.console.result({"ok": True, "tokens": [r.public() for r in records]})


@app.command("token-create")
def token_create_cmd(
    ctx: typer.Context,
    user: UserArg,
    label: Annotated[str, typer.Option("--label", help="Where the token is used (laptop...).")],
    days: Annotated[
        int | None, typer.Option("--days", help="Validity (default: chat.personal_token_max_days).")
    ] = None,
) -> None:
    """Create a personal API token on behalf of a user (secret printed once)."""
    from local_ai_infra.webchat.personal_tokens import create_personal_token

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        with _mutation(app_ctx, "personal-token-create", f"create a token for {user}") as tx:
            if tx is None:
                return
            record, secret = create_personal_token(
                tx, app_ctx.paths, app_ctx.settings.chat, user, label, expires_days=days,
                actor="cli",
            )  # fmt: skip
        app_ctx.console.ok(
            f"token {record.id} created for '{user}', expires {record.extra['expires']}"
        )
        app_ctx.console.warn("secret (shown once; only its digest is stored):")
        typer.echo(secret)
        app_ctx.console.result({"ok": True, "token": record.public(), "secret": secret})


@app.command("token-revoke")
def token_revoke_cmd(
    ctx: typer.Context,
    user: UserArg,
    token_id: Annotated[str, typer.Argument(help="Token id (tok_...).")],
) -> None:
    """Revoke one personal API token of a user."""
    from local_ai_infra.webchat.personal_tokens import revoke_personal_token

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        with _mutation(app_ctx, "personal-token-revoke", f"revoke token {token_id}") as tx:
            if tx is None:
                return
            record = revoke_personal_token(tx, app_ctx.paths, user, token_id, "cli")
        app_ctx.console.ok(f"token {record.id} of '{user}' revoked")
        app_ctx.console.result({"ok": True, "token": record.public()})


# -- groups ----------------------------------------------------------------------------------------
GroupArg = Annotated[str, typer.Argument(help="Group name.")]


@groups_app.command("list")
def groups_list_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """List groups with their members."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        store = _store(app_ctx)
        users = store.all()
        groups = []
        for group in sorted(store.load_groups().values(), key=lambda g: g.name):
            members = [u.username for u in users if group.name in u.groups]
            groups.append({**vars(group), "members": members})
        app_ctx.console.table(
            "Chat groups", ("Group", "Description", "Models", "2FA", "Members"),
            [(g["name"], g["description"],
              "all" if g["allowed_models"] is None else ", ".join(g["allowed_models"]),
              "required" if g["mfa_required"] else "-", ", ".join(g["members"]) or "-")
             for g in groups],
        )  # fmt: skip
        app_ctx.console.result({"ok": True, "groups": groups})


@groups_app.command("add")
def groups_add_cmd(
    ctx: typer.Context,
    name: GroupArg,
    description: Annotated[str, typer.Option("--description")] = "",
    models: ModelsOpt = None,
    mfa_required: Annotated[bool, typer.Option("--mfa-required")] = False,
) -> None:
    """Create a group (no --models: members may use every model)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        with _mutation(app_ctx, "chat-group-create", f"create group {name}") as tx:
            if tx is None:
                return
            group = _store(app_ctx).create_group(
                tx, name, description=description, allowed_models=_models(models, False),
                mfa_required=mfa_required,
            )  # fmt: skip
        app_ctx.console.ok(f"group '{name}' created")
        app_ctx.console.result({"ok": True, "group": vars(group)})


@groups_app.command("update")
def groups_update_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    name: GroupArg,
    description: Annotated[str | None, typer.Option("--description")] = None,
    models: ModelsOpt = None,
    all_models: AllModelsOpt = False,
    mfa_required: Annotated[bool | None, typer.Option("--mfa-required/--no-mfa-required")] = None,
) -> None:
    """Change a group's description, models (--models / --all-models) or 2FA requirement."""
    from local_ai_infra.webchat.users import KEEP

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        allowed: Any = _models(models, all_models) if (models or all_models) else KEEP
        with _mutation(app_ctx, "chat-group-update", f"update group {name}") as tx:
            if tx is None:
                return
            group = _store(app_ctx).update_group(
                tx, name, description=description, mfa_required=mfa_required,
                allowed_models=allowed,
            )  # fmt: skip
        app_ctx.console.ok(f"group '{name}' updated")
        app_ctx.console.result({"ok": True, "group": vars(group)})


@groups_app.command("delete")
def groups_delete_cmd(ctx: typer.Context, name: GroupArg, yes: YesOpt = False) -> None:
    """Delete a group (members stay, without it)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        if not yes:
            app_ctx.confirm(f"Delete group '{name}'?")
        with _mutation(app_ctx, "chat-group-delete", f"delete group {name}") as tx:
            if tx is None:
                return
            members = _store(app_ctx).delete_group(tx, name)
        app_ctx.console.ok(f"group '{name}' deleted ({members} member(s) updated)")
        app_ctx.console.result({"ok": True, "deleted": name, "members": members})
