"""`local-ai security alerts`: recipients and policy of the CVE alert e-mails.

Same settings as the console page ``/admin/smtp`` (section ``alerts`` of
``/etc/local-ai/smtp.yaml``): every option is also an IaC-friendly YAML key, see
``docs/administration/smtp.md``. The alert itself is sent by every vulnerability scan
(:mod:`local_ai_infra.notify.cve`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import DryRunOpt, JsonOpt, apply_local_flags
from local_ai_infra.core.errors import UsageError

if TYPE_CHECKING:
    pass

app = typer.Typer(help="CVE alert e-mails: recipients, policy, test.", no_args_is_help=True)


@app.command("show")
def show_cmd(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Show the alert settings, the recipients and the last alert."""
    from local_ai_infra.notify import cve  # noqa: PLC0415
    from local_ai_infra.notify.settings import load_alert_settings  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        alerts = load_alert_settings(app_ctx.paths.etc)
        status = cve.status(app_ctx)
        addresses = cve.recipients(app_ctx.paths, alerts)
        app_ctx.console.kv("CVE alert e-mails", {
            "enabled": status["enabled"], "SMTP enabled": status.get("smtp"),
            "min severity": alerts.cve.min_severity, "digest": alerts.cve.digest,
            "max per day": alerts.cve.max_per_day,
            "AI model findings": alerts.cve.include_model_findings,
            "recipients": ", ".join(addresses) or "none",
            "last alert": (status.get("last") or {}).get("status", "none"),
        })  # fmt: skip
        for warning in status["warnings"]:
            app_ctx.console.warn(warning)
        app_ctx.console.result({"ok": True, "alerts": alerts.model_dump(),
                                "recipients": addresses, "status": status})  # fmt: skip


@app.command("set")
def set_cmd(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    enabled: Annotated[
        str | None, typer.Option("--enabled", help="auto (with SMTP, default) | on | off")
    ] = None,
    min_severity: Annotated[
        str | None, typer.Option("--min-severity", help="critical | high | medium | low")
    ] = None,
    digest: Annotated[
        bool | None,
        typer.Option("--digest/--per-finding", help="One e-mail per scan or per finding."),
    ] = None,
    max_per_day: Annotated[int | None, typer.Option("--max-per-day", min=1, max=100)] = None,
    models: Annotated[
        bool | None, typer.Option("--models/--no-models", help="Alert on risky AI models.")
    ] = None,
    recipient: Annotated[
        list[str] | None, typer.Option("--recipient", "-r", help="Extra recipient (repeat).")
    ] = None,
    clear_recipients: Annotated[
        bool, typer.Option("--clear-recipients", help="Remove every extra recipient first.")
    ] = False,
    dry_run: DryRunOpt = False,
) -> None:
    """Change the alert policy or the extra recipients (other values are kept)."""
    from local_ai_infra.notify.settings import (  # noqa: PLC0415
        load_alert_settings,
        parse_alert_settings,
        save_alert_settings,
        smtp_settings_file,
    )

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, dry_run=dry_run)
    with handle_errors(app_ctx):
        if enabled not in (None, "auto", "on", "off"):
            raise UsageError("--enabled must be auto, on or off")
        etc = app_ctx.paths.etc
        data = load_alert_settings(etc).model_dump()
        if clear_recipients:
            data["recipients"] = []
        data["recipients"] = [*data["recipients"], *(recipient or [])]
        cve = data["cve"]
        if enabled is not None:
            cve["enabled"] = {"auto": None, "on": True, "off": False}[enabled]
        for key, value in (
            ("min_severity", min_severity),
            ("digest", digest),
            ("max_per_day", max_per_day),
            ("include_model_findings", models),
        ):
            if value is not None:
                cve[key] = value  # fmt: skip
        alerts = parse_alert_settings(data, source="local-ai security alerts set")
        app_ctx.require_root("changing the alert settings")
        if app_ctx.dry_run:
            app_ctx.console.dry(f"would write the alerts section of {smtp_settings_file(etc)}")
            return
        app_ctx.start_operation_log("security-alerts")
        with app_ctx.transaction("security-alerts") as tx:
            save_alert_settings(tx, etc, alerts)
        app_ctx.console.ok("alert settings saved")
        app_ctx.console.result({"ok": True, "alerts": alerts.model_dump()})


@app.command("admin-email")
def admin_email_cmd(
    ctx: typer.Context,
    admin: Annotated[str, typer.Argument(help="Console administrator.")],
    email: Annotated[str, typer.Argument(help="Address; empty string to clear.")],
) -> None:
    """Set the alert e-mail of a console administrator."""
    from local_ai_infra.webadmin.stores import AdminStore  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("changing an administrator")
        if app_ctx.dry_run:
            app_ctx.console.dry(f"would set the alert e-mail of {admin}")
            return
        app_ctx.start_operation_log("security-alerts")
        with app_ctx.transaction("admin-email") as tx:
            AdminStore(app_ctx.paths).set_email(tx, admin, email)
        app_ctx.console.ok(f"alert e-mail of {admin} {'set' if email.strip() else 'cleared'}")
        app_ctx.console.result({"ok": True, "admin": admin, "email": email.strip() or None})


@app.command("test")
def send_test_cmd(
    ctx: typer.Context,
    to: Annotated[
        str | None, typer.Option("--to", help="Only this address (default: every recipient).")
    ] = None,
) -> None:
    """Send a clearly marked fake CVE alert (TEST) through the configured SMTP relay."""
    from local_ai_infra.notify.cve import send_test_alert  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        outcome = send_test_alert(app_ctx, actor="cli", to=to)
        app_ctx.console.ok(f"test CVE alert sent to {outcome.recipients} recipient(s)")
        app_ctx.console.result({"ok": True, **outcome.to_dict()})
