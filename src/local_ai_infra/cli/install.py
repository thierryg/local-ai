"""``local-ai install`` and ``local-ai rollback``.

``install`` is a Typer group whose callback does the work (``main.py`` registers it with
``add_typer``). ``rollback`` is a separate Typer app, :data:`rollback_app`, registered in
``main.py`` with ``app.add_typer(install.rollback_app, name="rollback")``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.errors import UsageError
from local_ai_infra.services.installer import Installer, InstallOptions
from local_ai_infra.services.rollback import list_journal, rollback_operation

app = typer.Typer(
    help="Install and configure the server (check, plan, apply, verify).",
    invoke_without_command=True,
    no_args_is_help=False,
)
rollback_app = typer.Typer(
    help="Undo a committed operation from its journal.",
    invoke_without_command=True,
    no_args_is_help=False,
)


def _csv(values: list[str] | None) -> tuple[str, ...]:
    items: list[str] = []
    for value in values or []:
        items += [v.strip() for v in value.split(",") if v.strip()]
    return tuple(dict.fromkeys(items))


@app.callback()
def install(  # noqa: PLR0917 - one parameter per CLI option (Typer)
    ctx: typer.Context,
    runtime: Annotated[
        list[str] | None,
        typer.Option("--runtime", "-r", help="llama.cpp, vllm, ollama (repeat or comma list)."),
    ] = None,
    models: Annotated[
        list[str] | None, typer.Option("--models", "-m", help="Catalog ids to install (ID,ID).")
    ] = None,
    select_models: Annotated[
        bool, typer.Option("--select-models", help="Choose models interactively.")
    ] = False,
    skip_check: Annotated[
        bool, typer.Option("--skip-check", help="Skip the hardware/system readiness check.")
    ] = False,
    check_only: Annotated[
        bool, typer.Option("--check-only", help="Run pre-flight checks only (exit 0/4/14).")
    ] = False,
    skip_packages: Annotated[
        bool, typer.Option("--skip-packages", help="Do not install distribution packages.")
    ] = False,
    allow_unsupported: Annotated[
        bool, typer.Option("--allow-unsupported", help="Allow Tier 3 distributions.")
    ] = False,
    allow_unverified_download: Annotated[
        bool,
        typer.Option(
            "--allow-unverified-download", help="Accept downloads without a pinned digest."
        ),
    ] = False,
    expose_lan: Annotated[
        bool,
        typer.Option("--expose-lan", help="Expose the API front on the LAN (critical confirm)."),
    ] = False,
    no_monitoring: Annotated[
        bool, typer.Option("--no-monitoring", help="Do not install the monitoring/logging stack.")
    ] = False,
    no_catalog_refresh: Annotated[
        bool,
        typer.Option(
            "--no-catalog-refresh",
            help="Keep the packaged seed catalog (no model hub queries; offline installs).",
        ),
    ] = False,
    monitoring_components: Annotated[
        list[str] | None,
        typer.Option("--monitoring-components", help="Subset of monitoring components (a,b,c)."),
    ] = None,
    no_web: Annotated[
        bool, typer.Option("--no-web", help="Do not install the web administration console.")
    ] = False,
    no_api_front: Annotated[
        bool,
        typer.Option("--no-api-front", help="Do not install the authenticated API front."),
    ] = False,
    chat: Annotated[
        str | None,
        typer.Option(
            "--chat",
            help="Web chat front end: builtin (default with the console) | openwebui | "
            "librechat (podman or docker). Asked when interactive.",
        ),
    ] = None,
    no_chat: Annotated[
        bool, typer.Option("--no-chat", help="Do not install the web chat.")
    ] = False,
    chat_port: Annotated[
        int | None,
        typer.Option("--chat-port", min=1, max=65535, help="HTTPS port of the web chat (443)."),
    ] = None,
    chat_mfa: Annotated[
        str | None,
        typer.Option("--chat-mfa", help="Chat two-factor policy: off | optional | required."),
    ] = None,
    admin_mfa: Annotated[
        str | None,
        typer.Option(
            "--admin-mfa", help="Console admins two-factor policy: off | optional | required."
        ),
    ] = None,
    language: Annotated[
        str | None,
        typer.Option(
            "--language",
            help="Default language of the console and the chat (en, fr...); users can change it.",
        ),
    ] = None,
    chat_language: Annotated[
        str | None,
        typer.Option("--chat-language", help="Default language of the chat (default: --language)."),
    ] = None,
    smtp_host: Annotated[
        str | None,
        typer.Option("--smtp-host", help="SMTP relay e-mailing chat invitations and resets."),
    ] = None,
    smtp_port: Annotated[
        int | None, typer.Option("--smtp-port", min=1, max=65535, help="SMTP port (587/465).")
    ] = None,
    smtp_security: Annotated[
        str | None, typer.Option("--smtp-security", help="starttls | tls | none (loopback).")
    ] = None,
    smtp_user: Annotated[
        str | None, typer.Option("--smtp-user", help="SMTP user name (empty: no auth).")
    ] = None,
    smtp_password_file: Annotated[
        Path | None,
        typer.Option("--smtp-password-file", help="File holding the SMTP password."),
    ] = None,
    smtp_from: Annotated[
        str | None, typer.Option("--smtp-from", help="Sender address of the mails.")
    ] = None,
    web_port: Annotated[
        int | None, typer.Option("--web-port", min=1, max=65535, help="Web console port.")
    ] = None,
    web_domain: Annotated[
        str | None, typer.Option("--web-domain", help="Web console DNS name.")
    ] = None,
    tls_mode: Annotated[
        str | None,
        typer.Option("--tls-mode", help="letsencrypt | internal | provided."),
    ] = None,
    acme_email: Annotated[
        str | None, typer.Option("--acme-email", help="Let's Encrypt account e-mail.")
    ] = None,
    tls_cert: Annotated[
        Path | None, typer.Option("--tls-cert", help="Certificate (tls-mode provided).")
    ] = None,
    tls_key: Annotated[
        Path | None, typer.Option("--tls-key", help="Private key (tls-mode provided).")
    ] = None,
    admin_user: Annotated[
        str | None, typer.Option("--admin-user", help="Web console administrator login.")
    ] = None,
    admin_password_file: Annotated[
        Path | None,
        typer.Option(
            "--admin-password-file",
            help="File holding the admin password (never pass a password as an argument).",
        ),
    ] = None,
    no_tuning: Annotated[
        bool, typer.Option("--no-tuning", help="No host optimizations; runtime defaults only.")
    ] = False,
    no_security_scan_timer: Annotated[
        bool,
        typer.Option(
            "--no-security-scan-timer",
            help="Do not install the scheduled vulnerability scan (security.scan_schedule).",
        ),
    ] = False,
    timezone: Annotated[
        str | None,
        typer.Option("--timezone", help="Time zone of the server (IANA, e.g. Europe/Paris)."),
    ] = None,
    ntp_server: Annotated[
        list[str] | None,
        typer.Option(
            "--ntp-server", help="NTP server (repeatable; default: the distribution's servers)."
        ),
    ] = None,
    no_ntp: Annotated[
        bool,
        typer.Option("--no-ntp", help="Leave the host's NTP configuration as it is."),
    ] = False,
    updates: Annotated[
        str | None,
        typer.Option(
            "--updates", help="Automatic OS updates: security (default) | all | notify | off."
        ),
    ] = None,
    update_time: Annotated[
        str | None,
        typer.Option("--update-time", help="Daily update time HH:MM (server local time)."),
    ] = None,
    reboot_policy: Annotated[
        str | None,
        typer.Option("--reboot-policy", help="After updates: never (default) | when-required."),
    ] = None,
    gpu_driver: Annotated[
        str | None,
        typer.Option(
            "--gpu-driver",
            help="GPU driver step: auto (default: install only for a supported GPU without "
            "a working driver) | none | <package> (Debian/Ubuntu).",
        ),
    ] = None,
    gpu_driver_replace: Annotated[
        bool,
        typer.Option(
            "--gpu-driver-replace",
            help="Remove NVIDIA driver packages of another branch (critical confirmation).",
        ),
    ] = False,
    no_firewall: Annotated[
        bool, typer.Option("--no-firewall", help="Do not add local-ai firewall rules.")
    ] = False,
    no_ssh_guard: Annotated[
        bool,
        typer.Option(
            "--no-ssh-guard", help="Do not configure the fail2ban SSH brute-force protection."
        ),
    ] = False,
    firewall_sources: Annotated[
        list[str] | None,
        typer.Option(
            "--firewall-sources", help="CIDRs allowed to reach the TLS ports (CIDR,CIDR)."
        ),
    ] = None,
    tuning_profile: Annotated[
        str, typer.Option("--tuning-profile", help="safe | balanced | max.")
    ] = "balanced",
    tune_include: Annotated[
        list[str] | None, typer.Option("--tune-include", help="Optimization ids to force.")
    ] = None,
    tune_exclude: Annotated[
        list[str] | None, typer.Option("--tune-exclude", help="Optimization ids to skip.")
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Same as the global --yes (after 'install').")
    ] = False,
) -> None:
    """Check the host, show the plan, install and verify (transactional, idempotent)."""
    app_ctx = get_ctx(ctx)
    if yes:
        app_ctx.assume_yes = True
    with handle_errors(app_ctx):
        options = InstallOptions(
            runtimes=_csv(runtime),
            models=_csv(models),
            select_models=select_models,
            skip_check=skip_check,
            check_only=check_only,
            skip_packages=skip_packages,
            allow_unsupported=allow_unsupported,
            allow_unverified_download=allow_unverified_download,
            expose_lan=expose_lan,
            no_monitoring=no_monitoring,
            catalog_refresh=not no_catalog_refresh,
            monitoring_components=_csv(monitoring_components),
            no_web=no_web,
            no_api_front=no_api_front,
            chat=chat,
            no_chat=no_chat,
            chat_port=chat_port,
            chat_mfa=chat_mfa,
            admin_mfa=admin_mfa,
            language=language,
            chat_language=chat_language,
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            smtp_security=smtp_security,
            smtp_user=smtp_user,
            smtp_password_file=smtp_password_file,
            smtp_from=smtp_from,
            web_port=web_port,
            web_domain=web_domain,
            tls_mode=tls_mode,
            acme_email=acme_email,
            tls_cert=tls_cert,
            tls_key=tls_key,
            admin_user=admin_user,
            admin_password_file=admin_password_file,
            no_tuning=no_tuning,
            no_security_scan_timer=no_security_scan_timer,
            timezone=timezone,
            ntp_servers=tuple(ntp_server or ()),
            no_ntp=no_ntp,
            updates=updates,
            update_time=update_time,
            reboot_policy=reboot_policy,
            gpu_driver=gpu_driver,
            gpu_driver_replace=gpu_driver_replace,
            no_firewall=no_firewall,
            no_ssh_guard=no_ssh_guard,
            firewall_sources=_csv(firewall_sources),
            tuning_profile=tuning_profile,
            tune_include=_csv(tune_include),
            tune_exclude=_csv(tune_exclude),
        )
        report = Installer(app_ctx, options).run()
    exit_with(report.exit_code)


@rollback_app.callback()
def rollback(
    ctx: typer.Context,
    op_id: Annotated[
        str | None, typer.Argument(help="Operation id (see --list).", show_default=False)
    ] = None,
    list_ops: Annotated[
        bool, typer.Option("--list", "-l", help="List journaled operations.")
    ] = False,
) -> None:
    """Undo a committed operation (restore backups, remove created files, undo commands)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        if list_ops:
            entries = list_journal(app_ctx)
            app_ctx.console.table(
                "Journaled operations",
                ("Operation id", "Name", "Status", "Time (UTC)", "Changes"),
                [(e.op_id, e.name, e.status, e.time, len(e.actions)) for e in entries],
            )
            if not entries:
                app_ctx.console.info(f"no journal in {app_ctx.paths.journal}")
            app_ctx.console.result([e.to_dict() for e in entries])
            return
        if not op_id:
            raise UsageError("operation id required", hint="local-ai rollback --list")
        result = rollback_operation(app_ctx, op_id)
        app_ctx.console.result(result.to_dict())
