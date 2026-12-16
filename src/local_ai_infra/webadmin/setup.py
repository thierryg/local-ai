# ruff: noqa: PLC0415 - lazy imports keep optional dependencies and peer subsystems out of import time
"""Installer step "web administration console" (contract used by the installer).

    from local_ai_infra.webadmin.setup import (
        WebSetupAnswers, collect_web_setup, plan_web_console, install_web_console,
        verify_web_console,
    )

``collect`` gathers and validates the operator's answers (interactive prompts or
non-interactive options), ``plan`` describes the changes, ``install`` applies them through
the caller's Transaction, ``verify`` checks the running result over real HTTPS.
"""

from __future__ import annotations

import getpass as _getpass
import ipaddress
import os
import socket
import ssl
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import (
    AbortedError,
    ConfigError,
    ConflictError,
    UsageError,
)
from local_ai_infra.settings.web import TLS_MODES, WebSettings, web_settings_file
from local_ai_infra.timesync.bridge import TIME_APPLY_UNIT, time_apply_unit
from local_ai_infra.webadmin import caddy, units
from local_ai_infra.webadmin.security import check_password_policy
from local_ai_infra.webadmin.stores import (
    USERNAME_RE,
    AdminStore,
    ensure_session_key,
    tokens_file,
    web_dir,
)

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

PASSWORD_ENV = "LOCAL_AI_ADMIN_PASSWORD_FILE"  # noqa: S105 - variable name
DRY_RUN_DOMAIN = "not-collected.invalid"  # RFC 2606 reserved name


@dataclass(frozen=True)
class PlannedItem:
    name: str
    detail: str


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str


@dataclass
class WebSetupAnswers:
    port: int = 9443
    domain: str | None = None
    tls_mode: str = "internal"
    acme_email: str | None = None
    acme_staging: bool = False
    cert: Path | None = None
    key: Path | None = None
    admin_user: str = "admin"
    admin_password: str | None = field(default=None, repr=False)
    """``None`` keeps the existing password of ``admin_user``. Never logged."""
    http_port: int = 80
    internal_port: int = 8090
    extra_names: tuple[str, ...] = ()
    caddy_source: str = "release-binary"
    allow_unverified_download: bool = False
    grafana_url: str | None = "http://127.0.0.1:3000"
    api_upstream: str | None = None
    admin_mfa: str = "optional"
    """Two-factor policy of the administrators (``web.admin_mfa``): off | optional | required."""
    pending: tuple[str, ...] = ()
    """Dry-run only: options that were not collected (the plan says so; install refuses)."""

    def settings(self) -> WebSettings:
        """The ``web:`` settings this answer set produces (installed certificate paths)."""
        cert_file = key_file = None
        if self.tls_mode == "provided":
            cert_file = "/etc/local-ai/caddy/tls/cert.pem"
            key_file = "/etc/local-ai/caddy/tls/key.pem"
        try:
            return WebSettings.model_validate(
                {
                    "public_port": self.port,
                    "http_port": self.http_port,
                    "internal_port": self.internal_port,
                    "domain": self.domain,
                    "extra_names": self.extra_names,
                    "tls_mode": self.tls_mode,
                    "acme_email": self.acme_email,
                    "acme_staging": self.acme_staging,
                    "cert_file": cert_file,
                    "key_file": key_file,
                    "caddy_source": self.caddy_source,
                    "grafana_url": self.grafana_url,
                    "api_upstream": self.api_upstream,
                    "admin_mfa": self.admin_mfa,
                }
            )
        except ValueError as exc:
            raise ConfigError(f"invalid web console answers: {exc}") from exc


# -- collect --------------------------------------------------------------------------------
def _existing(ctx: AppContext) -> WebSettings | None:
    from local_ai_infra.webadmin.server import web_settings_for

    if not web_settings_file(ctx.paths.etc).exists():
        return None
    try:
        return web_settings_for(ctx)
    except ConfigError:
        return None


def read_password_file(path: Path, console: Any = None) -> str:
    try:
        st = path.stat()
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"cannot read the password file {path}: {exc.strerror}") from exc
    if st.st_mode & 0o077 and console is not None:
        console.warn(f"{path} is readable by other users; use mode 0600 and delete it afterwards")
    password = text.splitlines()[0] if text else ""
    if not password:
        raise UsageError(f"the password file {path} is empty")
    return password


def collect_web_setup(  # noqa: PLR0915 - one linear questionnaire, kept readable
    ctx: AppContext,
    *,
    port: int | None,
    domain: str | None,
    tls_mode: str | None,
    acme_email: str | None,
    cert: Path | None,
    key: Path | None,
    admin_user: str | None,
    admin_password_file: Path | None,
    acme_staging: bool = False,
    http_port: int | None = None,
    extra_names: tuple[str, ...] = (),
    caddy_source: str | None = None,
    allow_unverified_download: bool = False,
    environ: Mapping[str, str] | None = None,
    ask: Callable[[str], str] | None = None,
    ask_secret: Callable[[str], str] | None = None,
    admin_mfa: str | None = None,
) -> WebSetupAnswers:
    """Gather the answers; prompt for missing values when ``ctx.interactive``.

    Non-interactive runs must pass every value that has no safe default (domain and e-mail
    for ``letsencrypt``, certificate and key for ``provided``, the admin password when the
    account does not exist yet: file via ``--admin-password-file`` or the
    ``LOCAL_AI_ADMIN_PASSWORD_FILE`` environment variable). The file only sets the password
    of an account it creates: for an existing account it is ignored, so a re-run never
    reverts a password changed since (``local-ai web set-password`` changes it). The
    password is never echoed, logged or accepted on the command line.
    """
    env = environ if environ is not None else os.environ
    previous = _existing(ctx)
    interactive = bool(ctx.interactive)
    ask = ask or _ask
    ask_secret = ask_secret or _getpass.getpass
    missing: list[str] = []

    def prompt(label: str, default: str | None, *, flag: str, required: bool = True) -> str | None:
        if interactive:
            suffix = f" [{default}]" if default else ""
            while True:
                value = ask(f"{label}{suffix}: ").strip() or (default or "")
                if value or not required:
                    return value or None
                ctx.console.warn(f"{label} is required")
        if default is None and required:
            missing.append(flag)
        return default

    # Port: operator choice; default keeps the current value, else 9443.
    default_port = str(previous.public_port if previous else 9443)
    port_text = (
        str(port) if port else prompt("HTTPS port of the console", default_port, flag="--port")
    )
    try:
        port_value = int(port_text or default_port)
    except ValueError as exc:
        raise UsageError(f"invalid port: {port_text!r}") from exc

    mode = tls_mode or prompt(
        "TLS mode (letsencrypt | internal | provided)",
        previous.tls_mode if previous else "internal",
        flag="--tls-mode",
    )
    if mode not in TLS_MODES:
        raise UsageError(f"invalid TLS mode: {mode!r}", hint=f"one of {', '.join(TLS_MODES)}")

    dom = domain or (previous.domain if previous else None)
    email = acme_email or (previous.acme_email if previous else None)
    if mode == "letsencrypt":
        if not domain:
            dom = prompt("Public DNS name of this server", dom, flag="--domain")
        if not acme_email:
            email = prompt("ACME account e-mail (expiry notices)", email, flag="--acme-email")
    elif not domain and interactive:
        dom = prompt(
            "Host name for the certificate (empty = localhost)",
            dom or _fqdn(),
            flag="--domain",
            required=False,
        )

    cert_path, key_path = cert, key
    if mode == "provided":
        if cert_path is None:
            value = prompt("Certificate chain file (PEM)", None, flag="--cert")
            cert_path = Path(value) if value else None
        if key_path is None:
            value = prompt("Private key file (PEM, unencrypted)", None, flag="--key")
            key_path = Path(value) if value else None

    user = admin_user or prompt("Admin user name", "admin", flag="--admin-user") or "admin"
    user = user.strip().lower()
    if not USERNAME_RE.match(user):
        raise UsageError(f"invalid admin user name: {user!r}")
    exists = user in AdminStore(ctx.paths).load()
    password: str | None = None
    file_from_env = env.get(PASSWORD_ENV)
    if (admin_password_file is not None or file_from_env) and exists:
        # The file is the *initial* password: re-running install/setup (upgrade, Ansible
        # convergence) must not revert a password the administrator changed since.
        ctx.console.info(
            f"admin account '{user}' exists: password file ignored (change it with "
            "'local-ai web set-password' or from the console)"
        )
    elif admin_password_file is not None or file_from_env:
        password = read_password_file(admin_password_file or Path(str(file_from_env)), ctx.console)
    elif interactive:
        password = _ask_new_password(ctx, user, ask_secret, optional=exists)
    elif not exists:
        missing.append(f"--admin-password-file (or {PASSWORD_ENV})")
    if password is not None:
        problems = check_password_policy(user, password)
        if problems:
            raise UsageError("admin password rejected: " + "; ".join(problems))

    pending: tuple[str, ...] = ()
    if missing and ctx.dry_run:
        # A preview must not need secrets: placeholders are used, never stored.
        for flag in missing:
            ctx.console.dry(f"would need {flag} (not collected in dry-run)")
        pending = tuple(missing)
        if mode == "letsencrypt":
            dom = dom or DRY_RUN_DOMAIN
            email = email or f"not-collected@{DRY_RUN_DOMAIN}"
        missing = []
    if missing:
        raise AbortedError(
            "web console setup needs values that cannot be asked in non-interactive mode: "
            + ", ".join(missing),
            hint="pass them as options (see 'local-ai web setup --help'), or run interactively",
        )
    answers = WebSetupAnswers(
        port=port_value,
        domain=dom,
        tls_mode=mode,
        acme_email=email,
        acme_staging=acme_staging,
        cert=cert_path,
        key=key_path,
        admin_user=user,
        admin_password=password,
        http_port=http_port or (previous.http_port if previous else 80),
        internal_port=previous.internal_port if previous else 8090,
        extra_names=extra_names or (previous.extra_names if previous else ()),
        caddy_source=caddy_source or (previous.caddy_source if previous else "release-binary"),
        allow_unverified_download=allow_unverified_download,
        grafana_url=previous.grafana_url if previous else "http://127.0.0.1:3000",
        api_upstream=previous.api_upstream if previous else None,
        # Keep the current policy (set in the console) unless one is given explicitly.
        admin_mfa=admin_mfa or (previous.admin_mfa if previous else "optional"),
        pending=pending,
    )
    answers.settings()  # validate coherence now (ports, mode requirements)
    return answers


def _ask(label: str) -> str:
    sys.stderr.write(label)
    sys.stderr.flush()
    return sys.stdin.readline()


def _fqdn() -> str | None:
    name = socket.getfqdn()
    return name if name and name not in ("localhost", "localhost.localdomain") else None


def _ask_new_password(
    ctx: AppContext, user: str, ask_secret: Callable[[str], str], *, optional: bool
) -> str | None:
    hint = " (empty = keep the current one)" if optional else ""
    for _ in range(3):
        first = ask_secret(f"Password for admin '{user}'{hint}: ")
        if not first and optional:
            return None
        problems = check_password_policy(user, first)
        if problems:
            ctx.console.warn("password rejected: " + "; ".join(problems))
            continue
        if ask_secret("Repeat the password: ") != first:
            ctx.console.warn("the two passwords differ")
            continue
        return first
    raise AbortedError("no acceptable admin password after 3 attempts")


# -- preflight --------------------------------------------------------------------------
def listening_ports() -> set[int]:
    import psutil

    ports: set[int] = set()
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr:
                ports.add(int(conn.laddr.port))
    except (psutil.AccessDenied, OSError):
        return ports
    return ports


def find_port_conflicts(
    ctx: AppContext,
    answers: WebSetupAnswers,
    *,
    listening: set[int] | None = None,
) -> list[str]:
    """Ports wanted by the console that another program already listens on."""
    busy = listening if listening is not None else listening_ports()
    previous = _existing(ctx)
    ours: set[int] = set()
    if previous is not None:
        for unit, ports in (
            (units.CADDY_UNIT, {previous.public_port, previous.http_port}),
            (units.WEB_UNIT, {previous.internal_port}),
        ):
            res = ctx.cmd.run(["systemctl", "is-active", unit], mutating=False, check=False)
            if res.stdout.strip() == "active":
                ours |= ports
    wanted = {
        answers.port: "HTTPS port",
        answers.http_port: "HTTP port (redirect / ACME)",
        answers.internal_port: "console internal port",
    }
    return [
        f"{label} {port} is already in use by another program"
        for port, label in sorted(wanted.items())
        if port in busy and port not in ours
    ]


def preflight(ctx: AppContext, answers: WebSetupAnswers) -> list[str]:
    """Blocking problems raise; warnings are returned."""
    settings = answers.settings()
    conflicts = find_port_conflicts(ctx, answers)
    if conflicts:
        raise ConflictError(
            "; ".join(conflicts),
            hint="choose another port with --port, or stop the program using it "
            "(ss -ltnp shows the owner)",
        )
    warnings: list[str] = []
    if settings.tls_mode == "letsencrypt" and settings.domain:
        warnings += caddy.letsencrypt_preflight(settings.domain)
        if settings.http_port != 80:
            warnings.append(
                "Let's Encrypt HTTP-01 connects to port 80: forward public port 80 to "
                f"{settings.http_port}"
            )
    if settings.tls_mode == "provided":
        if answers.cert is None or answers.key is None:
            if ctx.dry_run:
                return [*warnings, "certificate and key not collected (dry-run): not validated"]
            raise UsageError("provided mode requires --cert and --key")
        info = caddy.validate_provided(answers.cert, answers.key, settings.domain)
        if info.days_left < 30:
            warnings.append(f"the provided certificate expires in {info.days_left} days")
    return warnings


# -- plan ---------------------------------------------------------------------------------
def plan_web_console(ctx: AppContext, answers: WebSetupAnswers) -> list[PlannedItem]:
    settings = answers.settings()
    layout = caddy.CaddyLayout.from_ctx(ctx)
    versions = caddy.load_versions()
    if settings.caddy_source == "system":
        caddy_detail = "distribution package 'caddy' (installed if missing)"
    else:
        caddy_detail = (
            f"release binary {versions['caddy']['version']} verified by pinned SHA-256 -> "
            f"{caddy.caddy_binary_path(ctx, settings)}"
        )
    tls = {
        "letsencrypt": f"Let's Encrypt{' STAGING' if settings.acme_staging else ''} for "
        f"{settings.domain} (HTTP-01 on port {settings.http_port}), e-mail {settings.acme_email}",
        "internal": f"Caddy local CA for {', '.join(settings.server_names())} "
        f"(trust {layout.local_ca_root()} on admin workstations)",
        "provided": f"certificate {answers.cert} and key {answers.key} copied to "
        f"{layout.tls_dir} (key mode 0600)",
    }[settings.tls_mode]
    if answers.admin_password:
        admin = f"set the password of '{answers.admin_user}' (argon2id)"
    elif any("password" in p for p in answers.pending):
        admin = f"create '{answers.admin_user}' (<password not collected: dry-run>)"
    else:
        admin = f"keep the existing account '{answers.admin_user}'"
    items = (
        [PlannedItem("Not collected (dry-run)", ", ".join(answers.pending))]
        if answers.pending
        else []
    )
    return [
        *items,
        PlannedItem("Caddy", caddy_detail),
        PlannedItem("TLS", tls),
        PlannedItem(
            "Caddyfile",
            f"{layout.caddyfile}: https port {settings.public_port}, http {settings.http_port} "
            f"-> https redirect, /admin -> {settings.bind}:{settings.internal_port}"
            + (", /grafana -> Grafana" if settings.grafana_url and settings.grafana_proxy else ""),
        ),
        PlannedItem("Settings", f"{web_settings_file(ctx.paths.etc)} (web section)"),
        PlannedItem("Admin account", f"{admin} in {web_dir(ctx.paths) / 'admins.json'} (0600)"),
        PlannedItem("Unit management", f"polkit rule {units.POLKIT_RULE} (runtime units only)"),
        PlannedItem(
            "Services", f"{units.WEB_UNIT} and {units.CADDY_UNIT}: enabled and (re)started"
        ),
        PlannedItem(
            "Certificates",
            f"{units.CERT_CHECK_TIMER} (twice a day; auto-renew "
            f"{'on' if settings.cert_auto_renew else 'off'}) and {units.CERT_RENEW_UNIT} "
            "(console requests)",
        ),
        PlannedItem("URL", settings.public_url()),
    ]


# -- install ------------------------------------------------------------------------------
def _ensure_user(ctx: AppContext, tx: Transaction, name: str, home: str) -> None:
    if ctx.cmd.run(["getent", "passwd", name], mutating=False, check=False).ok:
        return
    nologin = ctx.cmd.which("nologin") or "/usr/sbin/nologin"
    tx.run(
        [
            "useradd",
            "--system",
            "--user-group",
            "--no-create-home",
            "--home-dir",
            home,
            "--shell",
            nologin,
            name,
        ],
        undo=["userdel", name],
        description=f"create system user {name}",
    )


BACKUPS_DIR_MODE = 0o1770
"""``/var/backups/local-ai``: root-owned, group of the service account, sticky.

The console's own transactions (configstore, chat users...) copy replaced files to
``<backups>/<op-id>/``, so its account must be able to create entries there. The sticky bit
keeps it from renaming or removing the op-id directories root creates during installs, which
``local-ai rollback`` restores from as root. The units list the directory in
``ReadWritePaths=``: it must exist before they start (otherwise systemd fails with
226/NAMESPACE)."""


def _ensure_backups_dir(ctx: AppContext, tx: Transaction, group: str) -> None:
    path = ctx.paths.backups
    if tx.mkdir(path, mode=BACKUPS_DIR_MODE):
        tx.run(["chown", f"root:{group}", str(path)], description="backups directory group")
        return
    if tx.dry_run:
        return
    st = path.stat()
    if (st.st_mode & 0o7777) == BACKUPS_DIR_MODE and st.st_uid == 0:
        return  # already prepared (a previous install): nothing to change
    previous_owner = f"{st.st_uid}:{st.st_gid}"
    tx.run(
        ["chown", f"root:{group}", str(path)],
        undo=["chown", previous_owner, str(path)],
        description="backups directory group",
    )
    tx.run(
        ["chmod", f"{BACKUPS_DIR_MODE:o}", str(path)],
        undo=["chmod", f"{st.st_mode & 0o7777:o}", str(path)],
        description="backups directory mode (sticky, group-writable)",
    )


def _exec_start() -> str:
    return f"{sys.executable} -m local_ai_infra.cli.main web serve"


def _yaml(settings: WebSettings) -> bytes:
    import yaml

    data = settings.model_dump(mode="json", exclude_defaults=False)
    header = (
        '# Managed by local-ai-infra ("local-ai web setup"). Change it by re-running the\n'
        "# setup; see docs/administration/web-console.md.\n"
    )
    return (header + yaml.safe_dump({"web": data}, sort_keys=True)).encode()


def install_web_console(ctx: AppContext, tx: Transaction, answers: WebSetupAnswers) -> None:
    ctx.require_root("installing the web console")
    if answers.pending and not ctx.dry_run:
        raise AbortedError(
            "web console answers are incomplete: " + ", ".join(answers.pending),
            hint="collect them again outside dry-run",
        )
    settings = answers.settings()
    for warning in preflight(ctx, answers):
        ctx.console.warn(warning)
    server = ctx.settings.server
    owner = f"{server.service_user}:{server.service_group}"
    layout = caddy.CaddyLayout.from_ctx(ctx)

    _ensure_user(ctx, tx, server.service_user, "/var/lib/local-ai")
    _ensure_user(ctx, tx, units.CADDY_USER, units.CADDY_STATE_DIR)
    binary = caddy.install_caddy(
        ctx, tx, settings, allow_unverified=answers.allow_unverified_download
    )

    # Caddy configuration and certificates.
    tx.mkdir(layout.etc, mode=0o755)
    tx.mkdir(layout.confd, mode=0o755)
    cert_arg = key_arg = None
    if settings.tls_mode == "provided" and answers.cert is not None and answers.key is not None:
        tx.mkdir(layout.tls_dir, mode=0o750)
        cert_target, key_target = layout.tls_dir / "cert.pem", layout.tls_dir / "key.pem"
        tx.write_file(cert_target, answers.cert.read_bytes(), mode=0o644)
        tx.write_file(key_target, answers.key.read_bytes(), mode=0o600)
        tx.run(
            ["chown", f"root:{units.CADDY_USER}", str(layout.tls_dir)],
            description="TLS directory readable by Caddy",
        )
        tx.run(
            ["chown", f"{units.CADDY_USER}:{units.CADDY_USER}", str(key_target)],
            description="TLS key owned by the Caddy user (0600)",
        )
        cert_arg = layout.host_path(ctx, cert_target)
        key_arg = layout.host_path(ctx, key_target)
    caddyfile = caddy.render_caddyfile(
        settings,
        confd=layout.host_path(ctx, layout.confd),
        cert_file=cert_arg,
        key_file=key_arg,
    )
    tx.write_file(layout.caddyfile, caddyfile.encode(), mode=0o644)
    _validate_caddyfile(ctx, binary, layout.caddyfile)

    # Console settings, account and secrets.
    names_changed = tx.write_file(web_settings_file(ctx.paths.etc), _yaml(settings), mode=0o644)
    ensure_session_key(tx, ctx.paths)
    if answers.admin_password:
        created = AdminStore(ctx.paths).set_password(tx, answers.admin_user, answers.admin_password)
        ctx.console.ok(
            f"admin account '{answers.admin_user}' {'created' if created else 'updated'}"
        )
    tx.run(
        ["chown", "-R", owner, str(web_dir(ctx.paths))],
        description="console secrets owned by the service user",
    )
    tx.mkdir(tokens_file(ctx.paths).parent, mode=0o750)
    tx.run(
        ["chown", "-R", owner, str(tokens_file(ctx.paths).parent)],
        description="token store owned by the service user",
    )
    # Secret files (SMTP, SSO, ...) and security state (CVE alerts) read by the services.
    for sub in ("secrets", "security"):
        tx.mkdir(ctx.paths.etc / sub, mode=0o750)
        tx.run(
            ["chown", owner, str(ctx.paths.etc / sub)],
            description=f"{sub} directory owned by the service user",
        )

    _ensure_backups_dir(ctx, tx, server.service_group)

    # Privileges and services.
    tx.write_file(
        ctx.paths.host(units.POLKIT_RULE),
        units.polkit_rule(server.service_user).encode(),
        mode=0o644,
    )
    tx.write_file(
        ctx.paths.systemd_units / units.WEB_UNIT,
        units.web_unit(
            exec_start=_exec_start(), user=server.service_user, group=server.service_group
        ).encode(),
        mode=0o644,
    )
    tx.write_file(
        ctx.paths.systemd_units / units.CADDY_UNIT,
        units.caddy_unit(
            caddy=layout.host_path(ctx, binary), caddyfile=layout.host_path(ctx, layout.caddyfile)
        ).encode(),
        mode=0o644,
    )
    # Certificate check timer + on-demand renewal unit (root oneshots, see certrenew.py).
    for name, text in (
        (units.CERT_CHECK_UNIT, units.cert_check_unit(python=sys.executable)),
        (units.CERT_CHECK_TIMER, units.cert_check_timer()),
        (units.CERT_RENEW_UNIT, units.cert_renew_unit(python=sys.executable)),
        # Date & time page: root oneshot of the console bridge (timesync/bridge.py).
        (TIME_APPLY_UNIT, time_apply_unit(python=sys.executable)),
    ):
        tx.write_file(ctx.paths.systemd_units / name, text.encode(), mode=0o644)
    tx.run(["systemctl", "daemon-reload"], undo=["systemctl", "daemon-reload"])
    for unit in (units.WEB_UNIT, units.CADDY_UNIT):
        tx.run(["systemctl", "enable", unit], undo=["systemctl", "disable", unit])
        tx.run(
            ["systemctl", "restart", unit],
            undo=["systemctl", "stop", unit],
            description=f"(re)start {unit}",
        )
    if names_changed:
        _restart_api_front(ctx, tx)
    tx.run(
        ["systemctl", "enable", "--now", units.CERT_CHECK_TIMER],
        undo=["systemctl", "disable", "--now", units.CERT_CHECK_TIMER],
        description=f"enable {units.CERT_CHECK_TIMER} (certificate check, twice a day)",
    )
    ctx.console.ok(f"web console: {settings.public_url()}")
    if settings.tls_mode == "internal":
        ctx.console.info(
            f"trust the local CA on admin workstations: {layout.local_ca_root()} "
            "(see docs/administration/web-console.md)"
        )


API_FRONT_UNIT = "local-ai-api.service"


def _restart_api_front(ctx: AppContext, tx: Transaction) -> None:
    """Restart the API front so it accepts the console's names as ``Host``.

    It reads ``web.yaml`` once, at start (``apifront.server.allowed_hosts``). The installer
    starts it before the console exists, so without a restart https://<domain>:8443 answered
    400 "invalid Host header" until the next reboot. Skipped when the unit is not running."""
    res = ctx.cmd.run(["systemctl", "is-active", API_FRONT_UNIT], mutating=False, check=False)
    if res.stdout.strip() != "active":
        return
    tx.run(
        ["systemctl", "restart", API_FRONT_UNIT],
        description=f"restart {API_FRONT_UNIT} (allowed Host names from web.yaml)",
    )


def _validate_caddyfile(ctx: AppContext, binary: Path, caddyfile: Path) -> None:
    """``caddy validate`` with a throwaway data dir (no root-owned files in Caddy's state)."""
    if ctx.dry_run or not binary.exists():
        return
    with tempfile.TemporaryDirectory(prefix="lai-caddy-validate-") as tmp:
        ctx.cmd.run(
            [str(binary), "validate", "--config", str(caddyfile), "--adapter", "caddyfile"],
            mutating=False,
            env={"XDG_DATA_HOME": tmp, "XDG_CONFIG_HOME": tmp},
            timeout=60,
            hint="the rendered Caddyfile is invalid; this is a bug, please report it",
        )


# -- verify -------------------------------------------------------------------------------
@dataclass
class ProbeResult:
    status: int | None
    headers: dict[str, list[str]]
    cert_not_after: float | None = None
    error: str | None = None
    verified: bool = True


def _read_http(sock: Any, host: str, path: str) -> tuple[int | None, dict[str, list[str]]]:
    request = (
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: local-ai-verify\r\n"
        "Connection: close\r\n\r\n"
    )
    sock.sendall(request.encode())
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 65536:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head = data.split(b"\r\n\r\n", 1)[0].decode("iso-8859-1")
    lines = head.split("\r\n")
    try:
        status = int(lines[0].split()[1])
    except (IndexError, ValueError):
        return None, {}
    headers: dict[str, list[str]] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers.setdefault(name.strip().lower(), []).append(value.strip())
    return status, headers


def https_probe(
    address: str, port: int, server_name: str, path: str, cafile: Path | None, *, verify: bool
) -> ProbeResult:
    context = ssl.create_default_context(cafile=str(cafile) if cafile else None)
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    try:
        with (
            socket.create_connection((address, port), timeout=10) as raw,
            context.wrap_socket(raw, server_hostname=server_name) as tls,
        ):
            not_after = None
            cert = tls.getpeercert()
            if cert and cert.get("notAfter"):
                not_after = ssl.cert_time_to_seconds(str(cert["notAfter"]))
            status, headers = _read_http(tls, server_name, path)
            return ProbeResult(status, headers, not_after, verified=verify)
    except (OSError, ssl.SSLError) as exc:
        return ProbeResult(None, {}, error=str(exc), verified=verify)


def http_probe(address: str, port: int, server_name: str, path: str) -> ProbeResult:
    try:
        with socket.create_connection((address, port), timeout=10) as raw:
            status, headers = _read_http(raw, server_name, path)
            return ProbeResult(status, headers)
    except OSError as exc:
        return ProbeResult(None, {}, error=str(exc))


def probe_address(server_name: str) -> str:
    """Where to connect to check ``server_name`` from the host itself.

    A DNS name: the loopback, with the name sent as SNI. An IP address: that address. TLS
    sends no SNI for an IP literal (RFC 6066), so Caddy picks the certificate from the address
    the client connected to; through 127.0.0.1 none matches and the handshake fails
    ("tlsv1 alert internal error") although https://<ip>/ works for every client."""
    try:
        ipaddress.ip_address(server_name.strip("[]"))
    except ValueError:
        return "127.0.0.1"
    return server_name.strip("[]")


def verify_web_console(
    ctx: AppContext,
    answers: WebSetupAnswers,
    *,
    probe: Callable[..., ProbeResult] = https_probe,
    plain_probe: Callable[..., ProbeResult] = http_probe,
    attempts: int = 20,
    delay: float = 3.0,
) -> list[CheckResult]:
    """Check the console end to end through Caddy on the loopback interface."""
    settings = answers.settings()
    layout = caddy.CaddyLayout.from_ctx(ctx)
    name = settings.server_names()[0]
    results: list[CheckResult] = []
    for unit in (units.WEB_UNIT, units.CADDY_UNIT):
        res = ctx.cmd.run(["systemctl", "is-active", unit], mutating=False, check=False)
        state = res.stdout.strip() or "unknown"
        results.append(CheckResult(f"service {unit}", state == "active", state))

    cafile: Path | None = None
    verify = True
    if settings.tls_mode == "internal":
        cafile = layout.local_ca_root()
    elif settings.tls_mode == "letsencrypt" and settings.acme_staging:
        verify = False  # staging roots are untrusted by design
    result = ProbeResult(None, {}, error="not attempted")
    for attempt in range(max(1, attempts)):
        if cafile is not None and not cafile.exists():
            result = ProbeResult(None, {}, error=f"local CA root not created yet: {cafile}")
        else:
            result = probe(
                probe_address(name),
                settings.public_port,
                name,
                "/admin/login",
                cafile,
                verify=verify,
            )
            if result.status == 200:
                break
        if attempt + 1 < attempts:
            time.sleep(delay)  # certificate issuance and service start take a few seconds
    detail = f"HTTP {result.status}" if result.status else (result.error or "no answer")
    if not result.verified:
        detail += " (staging certificate: chain not verified)"
    results.append(CheckResult("HTTPS GET /admin/login", result.status == 200, detail))

    headers = {k: v[-1] for k, v in result.headers.items()}
    csp = headers.get("content-security-policy", "")
    results.append(
        CheckResult(
            "security headers",
            bool(csp)
            and "unsafe-inline" not in csp
            and headers.get("x-frame-options") == "DENY"
            and "max-age=" in headers.get("strict-transport-security", ""),
            "CSP, X-Frame-Options DENY, HSTS" if csp else "headers missing",
        )
    )
    cookies = result.headers.get("set-cookie", [])
    cookie_ok = any(
        c.startswith("__Host-lai_session=")
        and "secure" in c.lower()
        and "httponly" in c.lower()
        and "samesite=strict" in c.lower()
        for c in cookies
    )
    results.append(
        CheckResult(
            "session cookie flags",
            cookie_ok,
            "__Host-, Secure, HttpOnly, SameSite=Strict"
            if cookie_ok
            else "session cookie missing or weak",
        )
    )
    if result.cert_not_after is not None:
        left = result.cert_not_after - time.time()
        if settings.tls_mode == "internal":
            # Caddy's internal CA issues 12 h leaf certificates and renews them itself at
            # two-thirds of their life: "0 days" is normal; only an expired one is a problem.
            hours = int(left // 3600)
            results.append(
                CheckResult(
                    "certificate validity",
                    left > 0,
                    f"expires in {hours} h (local CA, renewed automatically)",
                )
            )
        else:
            days = int(left // 86400)
            results.append(
                CheckResult("certificate validity", days >= 7, f"expires in {days} days")
            )
    elif result.status == 200 and verify:
        results.append(CheckResult("certificate validity", True, "chain verified"))
    else:
        results.append(CheckResult("certificate validity", False, result.error or "unknown"))

    redirect = plain_probe(probe_address(name), settings.http_port, name, "/admin/")
    location = (redirect.headers.get("location") or [""])[-1]
    ok = redirect.status in (301, 302, 307, 308) and location.startswith("https://")
    results.append(
        CheckResult(
            f"HTTP {settings.http_port} -> HTTPS redirect",
            ok,
            f"{redirect.status} {location}" if redirect.status else (redirect.error or "no answer"),
        )
    )
    return results


def summarize(checks: list[CheckResult]) -> tuple[bool, list[str]]:
    return all(c.ok for c in checks), [
        f"{'OK' if c.ok else 'FAIL'} {c.name}: {c.detail}" for c in checks
    ]


__all__ = [
    "CheckResult",
    "PlannedItem",
    "WebSetupAnswers",
    "collect_web_setup",
    "find_port_conflicts",
    "install_web_console",
    "plan_web_console",
    "verify_web_console",
]
