# ruff: noqa: PLC0415 - the web extra (FastAPI, argon2...) is imported only when needed
"""`local-ai web` commands: the web administration console (setup, status, password, serve)."""

from __future__ import annotations

import getpass
import os
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.core.errors import AbortedError, ExitCode, UsageError

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.webadmin.certstatus import CertReport

app = typer.Typer(help="Web administration console (HTTPS, behind Caddy).", no_args_is_help=True)


@app.command("setup")
def setup_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    port: Annotated[int | None, typer.Option("--port", help="HTTPS port of the console.")] = None,
    domain: Annotated[str | None, typer.Option("--domain", help="DNS name of the server.")] = None,
    tls_mode: Annotated[
        str | None,
        typer.Option("--tls-mode", help="letsencrypt | internal | provided."),
    ] = None,
    acme_email: Annotated[
        str | None, typer.Option("--acme-email", help="ACME account e-mail (letsencrypt).")
    ] = None,
    acme_staging: Annotated[
        bool, typer.Option("--acme-staging", help="Use the Let's Encrypt staging CA (tests).")
    ] = False,
    cert: Annotated[
        Path | None, typer.Option("--cert", help="Certificate chain PEM (provided mode).")
    ] = None,
    key: Annotated[
        Path | None, typer.Option("--key", help="Private key PEM (provided mode).")
    ] = None,
    http_port: Annotated[
        int | None, typer.Option("--http-port", help="HTTP port (redirect, ACME HTTP-01).")
    ] = None,
    extra_name: Annotated[
        list[str] | None,
        typer.Option("--extra-name", help="Extra host name or IP in the certificate (repeat)."),
    ] = None,
    admin_user: Annotated[
        str | None, typer.Option("--admin-user", help="Administrator account name.")
    ] = None,
    admin_password_file: Annotated[
        Path | None,
        typer.Option(
            "--admin-password-file",
            help="File whose first line is the admin password (or LOCAL_AI_ADMIN_PASSWORD_FILE).",
        ),
    ] = None,
    caddy_source: Annotated[
        str | None, typer.Option("--caddy-source", help="release-binary | system.")
    ] = None,
    allow_unverified_download: Annotated[
        bool,
        typer.Option(
            "--allow-unverified-download",
            help="Accept a Caddy tarball without a pinned SHA-256 (checksums file still checked).",
        ),
    ] = False,
    admin_mfa: Annotated[
        str | None,
        typer.Option("--admin-mfa", help="Admins 2FA policy: off | optional | required."),
    ] = None,
    skip_verify: Annotated[
        bool, typer.Option("--skip-verify", help="Do not run the HTTPS checks afterwards.")
    ] = False,
) -> None:
    """Install or reconfigure the console: Caddy + TLS, units, admin account."""
    from local_ai_infra.webadmin import setup as web_setup

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        if admin_mfa not in (None, "off", "optional", "required"):
            raise UsageError("--admin-mfa must be off, optional or required")
        if caddy_source not in (None, "release-binary", "system"):
            raise UsageError("--caddy-source must be release-binary or system")
        app_ctx.require_root("web console setup")
        app_ctx.start_operation_log("web-setup")
        answers = web_setup.collect_web_setup(
            app_ctx,
            port=port,
            domain=domain,
            tls_mode=tls_mode,
            acme_email=acme_email,
            cert=cert,
            key=key,
            admin_user=admin_user,
            admin_password_file=admin_password_file,
            acme_staging=acme_staging,
            http_port=http_port,
            extra_names=tuple(extra_name or ()),
            caddy_source=caddy_source,
            allow_unverified_download=allow_unverified_download,
            admin_mfa=admin_mfa,
        )
        plan = web_setup.plan_web_console(app_ctx, answers)
        app_ctx.console.table(
            "Web console plan", ("Item", "Detail"), [(p.name, p.detail) for p in plan]
        )
        app_ctx.confirm("Apply this web console configuration?")
        with app_ctx.transaction("web-setup") as tx:
            web_setup.install_web_console(app_ctx, tx, answers)
        result: dict[str, object] = {"ok": True, "url": answers.settings().public_url()}
        if not skip_verify and not app_ctx.dry_run:
            checks = web_setup.verify_web_console(app_ctx, answers)
            for check in checks:
                line = f"{check.name}: {check.detail}"
                (app_ctx.console.ok if check.ok else app_ctx.console.fail)(line)
            result["checks"] = [c.__dict__ for c in checks]
            result["ok"] = all(c.ok for c in checks)
        if not app_ctx.dry_run:
            result["local_ca"] = _publish_local_ca(app_ctx)
        app_ctx.console.result(result)
        if not result["ok"]:
            raise typer.Exit(int(ExitCode.VERIFY))


def _publish_local_ca(app_ctx: AppContext) -> dict[str, Any]:
    """Refresh /etc/local-ai/public/local-ca.pem (tls_mode internal); never fatal."""
    from local_ai_infra.services.localca import export_for_console

    export = export_for_console(app_ctx)
    if export.status == "written":
        app_ctx.console.ok(f"local CA certificate published: {export.path} ({export.fingerprint})")
    elif export.status in ("missing", "error"):
        app_ctx.console.warn(f"local CA certificate not published: {export.detail}")
    return export.to_dict()


@app.command("status")
def status_cmd(ctx: typer.Context) -> None:
    """Show the console configuration and service state (read-only)."""
    from local_ai_infra.webadmin import units
    from local_ai_infra.webadmin.certstatus import check_certificates
    from local_ai_infra.webadmin.server import web_settings_for
    from local_ai_infra.webadmin.stores import AdminStore

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        settings = web_settings_for(app_ctx)
        states = {}
        for unit in (units.WEB_UNIT, units.CADDY_UNIT):
            res = app_ctx.cmd.run(["systemctl", "is-active", unit], mutating=False, check=False)
            states[unit] = res.stdout.strip() or "unknown"
        try:
            admins = sorted(AdminStore(app_ctx.paths).load())
        except PermissionError:
            admins = ["(not readable: run as root)"]
        data = {
            "url": settings.public_url(),
            "tls_mode": settings.tls_mode,
            "names": list(settings.server_names()),
            "public_port": settings.public_port,
            "http_port": settings.http_port,
            "internal": f"{settings.bind}:{settings.internal_port}",
            "admins": admins,
            "services": states,
        }
        report = check_certificates(app_ctx, settings)
        data["certificates"] = {
            s.site.name: (
                f"{s.level} {s.details.issuer_label}, {s.days_left:.0f} days left"
                if s.details is not None and s.days_left is not None
                else f"{s.level} {s.served.error or ''}".strip()
            )
            for s in report.sites
        }
        app_ctx.console.kv("Web console", data)
        app_ctx.console.result({**data, "certificate_report": report.to_dict()})
        if any(state != "active" for state in states.values()) or report.level != "OK":
            raise typer.Exit(int(ExitCode.DEGRADED))


@app.command("set-password")
def set_password_cmd(
    ctx: typer.Context,
    user: Annotated[str, typer.Option("--user", help="Administrator account.")] = "admin",
    password_file: Annotated[
        Path | None, typer.Option("--password-file", help="Read the password from this file.")
    ] = None,
) -> None:
    """Create an administrator or change its password (prompted, never echoed)."""
    from local_ai_infra.webadmin.setup import read_password_file
    from local_ai_infra.webadmin.stores import AdminStore, web_dir

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("changing a console password")
        env_file = os.environ.get("LOCAL_AI_ADMIN_PASSWORD_FILE")
        if password_file or env_file:
            password = read_password_file(password_file or Path(str(env_file)), app_ctx.console)
        elif app_ctx.interactive:
            password = getpass.getpass(f"New password for '{user}': ")
            if getpass.getpass("Repeat the password: ") != password:
                raise UsageError("the two passwords differ")
        else:
            raise AbortedError(
                "no password source in non-interactive mode",
                hint="use --password-file FILE or LOCAL_AI_ADMIN_PASSWORD_FILE",
            )
        server = app_ctx.settings.server
        with app_ctx.transaction("web-set-password") as tx:
            created = AdminStore(app_ctx.paths).set_password(tx, user.strip().lower(), password)
            tx.run(
                [
                    "chown",
                    "-R",
                    f"{server.service_user}:{server.service_group}",
                    str(web_dir(app_ctx.paths)),
                ],
                description="secrets owned by the service user",
            )
        app_ctx.console.ok(f"administrator '{user}' {'created' if created else 'updated'}")
        app_ctx.console.info(
            "restart the console to close existing sessions of this account: "
            "systemctl restart local-ai-web"
        )
        app_ctx.console.result({"ok": True, "user": user, "created": created})


@app.command("serve")
def serve_cmd(
    ctx: typer.Context,
    dev: Annotated[
        bool,
        typer.Option("--dev", help="Demo data, plain HTTP, temporary root (development only)."),
    ] = False,
    port: Annotated[int | None, typer.Option("--port", help="Override the internal port.")] = None,
) -> None:
    """Run the console application (what local-ai-web.service executes)."""
    from local_ai_infra.webadmin.server import serve

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        serve(app_ctx, dev=dev, port=port)


# -- certificates ---------------------------------------------------------------------------
cert_app = typer.Typer(
    help="TLS certificates served by Caddy (status, check, renew, install).",
    no_args_is_help=True,
)
app.add_typer(cert_app, name="cert")

_CERT_EXIT = {"OK": ExitCode.OK, "WARNING": ExitCode.DEGRADED, "UNKNOWN": ExitCode.DEGRADED}


def _print_cert_report(app_ctx: AppContext, report: CertReport) -> None:
    rows = []
    for s in report.sites:
        det = s.details
        rows.append(
            (
                f"{s.site.label} :{s.site.port}",
                s.site.server_name,
                s.level,
                det.issuer_label if det else "-",
                det.not_after[:19].replace("T", " ") + " UTC" if det else "-",
                f"{s.days_left:.1f}" if s.days_left is not None else "-",
                (s.renewal or {}).get("due_at", "-")[:16].replace("T", " "),
                "; ".join(s.reasons + s.notes) or "-",
            )
        )
    app_ctx.console.table(
        f"TLS certificates ({report.mode}) - overall {report.level}",
        ("Site", "Name", "Status", "Issuer", "Valid until", "Days", "Renewal due", "Details"),
        rows,
    )
    for s in report.sites:
        for hint in s.hints:
            app_ctx.console.info(f"{s.site.name}: {hint}")
    if report.local_ca:
        app_ctx.console.info(
            f"local CA root {report.local_ca['path']} SHA-256 {report.local_ca['sha256']}"
        )


def _cert_exit(level: str) -> None:
    code = _CERT_EXIT.get(level, ExitCode.FAILURE)
    if code != ExitCode.OK:
        raise typer.Exit(int(code))


@cert_app.command("status")
def cert_status_cmd(ctx: typer.Context) -> None:
    """Check the served certificates now and show their validity (read-only)."""
    from local_ai_infra.webadmin.certstatus import check_certificates
    from local_ai_infra.webadmin.server import web_settings_for

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        report = check_certificates(app_ctx, web_settings_for(app_ctx))
        _print_cert_report(app_ctx, report)
        app_ctx.console.result(report.to_dict())
    _cert_exit(report.level)


@cert_app.command("check")
def cert_check_cmd(
    ctx: typer.Context,
    auto_renew: Annotated[
        bool,
        typer.Option(
            "--auto-renew",
            help="Restart Caddy when renewal is overdue (if web.cert_auto_renew; timer use).",
        ),
    ] = False,
) -> None:
    """Check, record the status file (metrics, console) and optionally auto-renew."""
    from local_ai_infra.webadmin.certrenew import run_check
    from local_ai_infra.webadmin.server import web_settings_for

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        settings = web_settings_for(app_ctx)
        if not auto_renew:
            settings = settings.model_copy(update={"cert_auto_renew": False})
        try:
            report, actions = run_check(app_ctx, settings, write=app_ctx.is_root())
        except PermissionError as exc:
            raise UsageError(f"cannot write the status file: {exc}", hint="run as root") from exc
        _print_cert_report(app_ctx, report)
        for action in actions:
            app_ctx.console.warn(action)
        local_ca = _publish_local_ca(app_ctx) if app_ctx.is_root() else None
        app_ctx.console.result({**report.to_dict(), "actions": actions, "local_ca": local_ca})
    _cert_exit(report.level)


@cert_app.command("renew")
def cert_renew_cmd(
    ctx: typer.Context,
    force: Annotated[
        bool,
        typer.Option("--force", help="Replace the certificate even outside the renewal window."),
    ] = False,
    site: Annotated[str, typer.Option("--site", help="console or api.")] = "console",
    timeout: Annotated[float, typer.Option("--timeout", help="Seconds to wait.")] = 240.0,
) -> None:
    """Make Caddy renew now (restart in the renewal window; --force: new certificate)."""
    from local_ai_infra.webadmin.certrenew import RATE_LIMIT_NOTES, RenewOptions, renew
    from local_ai_infra.webadmin.server import web_settings_for

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("renewing a certificate")
        settings = web_settings_for(app_ctx)
        if force:
            app_ctx.console.warn(RATE_LIMIT_NOTES)
            app_ctx.confirm("Remove the stored certificate and obtain a new one now?")
        app_ctx.start_operation_log("cert-renew")
        with app_ctx.transaction("cert-renew") as tx:
            result = renew(
                app_ctx, tx, settings, RenewOptions(site=site, force=force, timeout=timeout)
            )
        app_ctx.console.ok(f"certificate renewed ({result.get('mode')})")
        app_ctx.console.result(result)


@cert_app.command("install")
def cert_install_cmd(
    ctx: typer.Context,
    cert: Annotated[Path, typer.Option("--cert", help="PEM chain, leaf first.")],
    key: Annotated[Path, typer.Option("--key", help="Unencrypted PEM private key.")],
) -> None:
    """tls_mode=provided: validate and install a new certificate (backup, verify, rollback)."""
    from local_ai_infra.webadmin.certrenew import install_provided
    from local_ai_infra.webadmin.server import web_settings_for

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("installing a certificate")
        settings = web_settings_for(app_ctx)
        app_ctx.start_operation_log("cert-install")
        with app_ctx.transaction("cert-install") as tx:
            result = install_provided(app_ctx, tx, settings, cert.read_bytes(), key.read_bytes())
        app_ctx.console.ok("certificate installed and served")
        app_ctx.console.result(result)


@cert_app.command("apply-request", hidden=True)
def cert_apply_request_cmd(ctx: typer.Context) -> None:
    """Run the pending console request (what local-ai-cert-renew.service executes)."""
    from local_ai_infra.webadmin.certrenew import apply_request
    from local_ai_infra.webadmin.server import web_settings_for

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("applying a certificate request")
        result = apply_request(app_ctx, web_settings_for(app_ctx))
        app_ctx.console.result(result)
        if not result.get("ok"):
            raise typer.Exit(int(ExitCode.FAILURE))
