# ruff: noqa: PLC0415 - the web extra (cryptography, argon2) is imported only when needed
"""`local-ai chat sso`: single sign-on of the chat users (mirror of the console ``/admin/sso``).

``status`` and ``test`` are read-only; ``set``, ``sync``, ``link`` and ``unlink`` change
``/etc/local-ai/chat/sso.yaml``, the secret files or the account store (root, transaction,
operation log, files left owned by the service user). Secrets are read from files
(``--client-secret-file``, ``--sync-secret-file``: what Ansible passes from the vault) and
never printed. See ``docs/administration/sso.md``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
import yaml

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import DryRunOpt, JsonOpt, apply_local_flags
from local_ai_infra.core.errors import ConfigError, ExitCode, UsageError

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.chat import SsoSettings

app = typer.Typer(
    help="Single sign-on (OpenID Connect IdP such as Keycloak).", no_args_is_help=True
)

UserArg = Annotated[str, typer.Argument(help="Chat user name.")]


def _settings(app_ctx: AppContext) -> SsoSettings:
    from local_ai_infra.webchat.sso_config import load_sso_settings

    return load_sso_settings(app_ctx.paths, app_ctx.settings.chat.sso)


def _read_secret_file(path: Path) -> str:
    from local_ai_infra.webchat.sso_config import check_secret

    try:
        return check_secret(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc.strerror}") from exc


def _parse_value(text: str) -> Any:
    try:
        return yaml.safe_load(text) if text else ""
    except yaml.YAMLError as exc:
        raise UsageError(f"invalid value {text!r}: {exc}") from exc


@app.command("status")
def status_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Show the effective SSO settings, secrets (set or not) and the last sync (read-only)."""
    from local_ai_infra.webchat.sso_config import (
        dump_settings,
        host_path,
        read_sync_report,
        secret_set,
        sso_settings_file,
    )
    from local_ai_infra.webchat.users import ChatUserStore

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        settings = _settings(app_ctx)
        paths = app_ctx.paths
        users = [u for u in ChatUserStore(paths).all() if u.is_sso]
        report = read_sync_report(paths)
        data: dict[str, Any] = {
            "settings_file": str(sso_settings_file(paths)),
            "settings": dump_settings(settings),
            "client_secret_set": secret_set(host_path(paths, settings.client_secret_file)),
            "sync_secret_set": secret_set(host_path(paths, settings.sync.client_secret_file)),
            "sso_users": len(users),
            "last_sync": report,
        }
        app_ctx.console.kv(
            "Single sign-on",
            {
                "enabled": settings.enabled,
                "issuer": settings.issuer or "-",
                "client_id": settings.client_id or "-",
                "client secret": "set" if data["client_secret_set"] else "not set",
                "local login": "allowed"
                if settings.allow_local_login
                else ("break-glass only: " + ", ".join(settings.break_glass_users)),
                "mfa": settings.mfa,
                "provisioning": settings.provisioning,
                "SSO accounts": len(users),
                "last sync": (
                    f"{report['finished']} {'ok' if report['ok'] else report['error']}"
                    if report
                    else "-"
                ),
            },
        )
        app_ctx.console.result(data)


@app.command("test")
def discovery_test_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Fetch the IdP discovery document and keys now (no login, no secret shown)."""
    from local_ai_infra.webchat.sso import RelyingParty, SsoError

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        settings = _settings(app_ctx)
        if not settings.issuer:
            raise UsageError("no issuer configured", hint="local-ai chat sso set issuer=URL")
        try:
            result = RelyingParty(settings, app_ctx.paths).test()
        except SsoError as exc:
            app_ctx.console.fail(f"discovery failed: {exc.reason}")
            app_ctx.console.result({"ok": False, "error": exc.reason})
            raise typer.Exit(int(ExitCode.VERIFY)) from exc
        app_ctx.console.ok(
            f"issuer {result['issuer']}: {len(result['keys'])} key(s), "
            f"algorithms {', '.join(result['algorithms_used'])}"
        )
        if not result["client_secret_set"]:
            app_ctx.console.warn("the client secret file is missing or empty")
        app_ctx.console.result(result)


@app.command("set")
def set_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    assignments: Annotated[
        list[str] | None,
        typer.Argument(
            help="KEY=VALUE (YAML value; nested keys as sync.realm=acme; lists as "
            "'scopes=[openid, email]'; group_mapping as JSON)."
        ),
    ] = None,
    unset: Annotated[
        list[str] | None,
        typer.Option("--unset", help="Remove KEY from sso.yaml (back to the default)."),
    ] = None,
    client_secret_file: Annotated[
        Path | None,
        typer.Option("--client-secret-file", help="Read the client secret from this file."),
    ] = None,
    sync_secret_file: Annotated[
        Path | None,
        typer.Option(
            "--sync-secret-file", help="Read the pull-sync service-account secret from this file."
        ),
    ] = None,
    dry_run: DryRunOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Change SSO settings in /etc/local-ai/chat/sso.yaml (validated as a whole)."""
    from pydantic import ValidationError

    from local_ai_infra.settings.chat import SsoSettings
    from local_ai_infra.webchat.sso_config import (
        host_path,
        merge_settings,
        read_sso_file,
        save_sso_settings,
        set_nested,
        validation_text,
        write_secret,
    )

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        app_ctx.require_root("SSO configuration change")
        data = read_sso_file(app_ctx.paths)
        for key in unset or []:
            head, _, tail = key.partition(".")
            node = data.get(head) if tail else data
            if isinstance(node, dict):
                node.pop(tail or head, None)
        for item in assignments or []:
            key, sep, value = item.partition("=")
            if not sep:
                raise UsageError(f"expected KEY=VALUE, got {item!r}")
            set_nested(data, key.strip(), _parse_value(value.strip()))
        try:
            settings = SsoSettings.model_validate(
                merge_settings(app_ctx.settings.chat.sso.model_dump(), data)
            )
        except ValidationError as exc:
            raise ConfigError(f"invalid SSO configuration: {validation_text(exc)}") from exc
        secrets = {
            "client": _read_secret_file(client_secret_file) if client_secret_file else None,
            "sync": _read_secret_file(sync_secret_file) if sync_secret_file else None,
        }
        if app_ctx.dry_run:
            app_ctx.console.dry(
                "would write the SSO settings"
                + "".join(f" and the {k} secret" for k, v in secrets.items() if v)
            )
            app_ctx.console.result({"ok": True, "dry_run": True})
            return
        app_ctx.start_operation_log("chat-sso")
        from local_ai_infra.cli.chat_users import _own

        with app_ctx.transaction("chat-sso-set") as tx:
            save_sso_settings(tx, app_ctx.paths, settings)
            if secrets["client"]:
                write_secret(
                    tx, host_path(app_ctx.paths, settings.client_secret_file), secrets["client"]
                )
            if secrets["sync"]:
                write_secret(
                    tx, host_path(app_ctx.paths, settings.sync.client_secret_file), secrets["sync"]
                )
            _own(app_ctx, tx)
            _own_secrets(app_ctx, tx, settings)
        app_ctx.console.ok("SSO settings saved (the chat service applies them at once)")
        app_ctx.console.result(
            {
                "ok": True,
                "enabled": settings.enabled,
                "client_secret": "replaced" if secrets["client"] else "kept",
                "sync_secret": "replaced" if secrets["sync"] else "kept",
            }
        )


def _own_secrets(app_ctx: AppContext, tx: Any, settings: SsoSettings) -> None:
    """Secret files written as root stay readable by the chat service (0600, its owner)."""
    from local_ai_infra.webchat.sso_config import host_path

    if app_ctx.paths.root != Path("/") and not app_ctx.is_root():
        return
    server = app_ctx.settings.server
    owner = f"{server.service_user}:{server.service_group}"
    files = [
        host_path(app_ctx.paths, p)
        for p in (settings.client_secret_file, settings.sync.client_secret_file)
        if p
    ]
    present = [str(f) for f in files if f.exists()]
    if present:
        tx.run(["chown", owner, *present], description="SSO secrets owned by the service user")


@app.command("sync")
def sync_cmd(ctx: typer.Context, dry_run: DryRunOpt = False, json_out: JsonOpt = False) -> None:
    """Synchronize the SSO accounts with the IdP now (provisioning: jit+pull)."""
    from local_ai_infra.webadmin.stores import AuditLog
    from local_ai_infra.webchat.server import audit_path
    from local_ai_infra.webchat.sso_sync import run_sync

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        app_ctx.require_root("SSO synchronization")
        settings = _settings(app_ctx)
        if app_ctx.dry_run:
            app_ctx.console.dry("would synchronize the SSO accounts with the IdP")
            app_ctx.console.result({"ok": True, "dry_run": True})
            return
        app_ctx.start_operation_log("chat-sso-sync")
        path = audit_path(app_ctx)
        log = AuditLog(path) if path.exists() else None

        def audit(action: str, result: str, details: dict[str, Any]) -> None:
            if log is not None:
                log.record(actor="cli:sso-sync", action=action, result=result, ip=None, **details)

        report = run_sync(app_ctx, settings, audit=audit, trigger="cli")
        for change in report["changes"]:
            app_ctx.console.info(
                f"{change['user']}: {change['change']} "
                f"{json.dumps({k: v for k, v in change.items() if k not in ('user', 'change')})}"
            )
        for error in report["errors"]:
            app_ctx.console.warn(f"{error['user']}: {error['reason']}")
        if report["ok"]:
            app_ctx.console.ok(
                f"{report['checked']} account(s) checked, {len(report['changes'])} change(s)"
            )
        else:
            app_ctx.console.fail(str(report["error"]))
        app_ctx.console.result(report)
        if not report["ok"]:
            raise typer.Exit(int(ExitCode.DEGRADED))


@app.command("link")
def link_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    user: UserArg,
    subject: Annotated[str, typer.Option("--subject", help="IdP subject (sub) of the user.")],
    issuer: Annotated[
        str | None, typer.Option("--issuer", help="IdP issuer (default: the configured one).")
    ] = None,
    dry_run: DryRunOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Link a local chat account to an IdP identity (its local password is removed)."""
    from local_ai_infra.cli.chat_users import _mutation

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        iss = issuer or _settings(app_ctx).issuer
        if not iss:
            raise UsageError("no issuer configured", hint="give --issuer URL")
        from local_ai_infra.webchat.users import ChatUserStore

        with _mutation(app_ctx, "chat-sso-link", f"link {user} to an SSO identity") as tx:
            if tx is None:
                return
            linked = ChatUserStore(app_ctx.paths).sso_link(tx, user, iss, subject.strip())
        app_ctx.console.ok(f"{user} linked to {linked.external_id}")
        app_ctx.console.result({"ok": True, "user": linked.public()})


@app.command("unlink")
def unlink_cmd(
    ctx: typer.Context, user: UserArg, dry_run: DryRunOpt = False, json_out: JsonOpt = False
) -> None:
    """Turn an SSO account back into a local account (without password: send a reset link)."""
    from local_ai_infra.cli.chat_users import _mutation
    from local_ai_infra.webchat.users import ChatUserStore

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out, dry_run=dry_run)
    with handle_errors(app_ctx):
        with _mutation(app_ctx, "chat-sso-unlink", f"unlink {user} from its SSO identity") as tx:
            if tx is None:
                return
            unlinked = ChatUserStore(app_ctx.paths).sso_unlink(tx, user)
        app_ctx.console.ok(f"{user} is a local account again (no password: send a reset link)")
        app_ctx.console.result({"ok": True, "user": unlinked.public()})


@app.command("preview")
def preview_cmd(
    ctx: typer.Context,
    sample: Annotated[
        Path,
        typer.Argument(
            help="File with a sample ID-token payload (JSON) or a JWT (signature NOT checked)."
        ),
    ],
    json_out: JsonOpt = False,
) -> None:
    """Show how a sample ID token would be mapped (user name, e-mail, groups, refusal)."""
    from local_ai_infra.webchat import jose
    from local_ai_infra.webchat.sso import map_identity

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        try:
            claims = jose.decode_unverified_payload(sample.read_text(encoding="utf-8"))
        except (OSError, jose.JoseError) as exc:
            raise UsageError(f"cannot read the sample: {exc}") from exc
        identity = map_identity(_settings(app_ctx), claims).public()
        app_ctx.console.kv("Mapping", {k: v for k, v in identity.items() if v not in (None, [])})
        app_ctx.console.result(identity)
