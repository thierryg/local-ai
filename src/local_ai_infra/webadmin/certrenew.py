# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""Certificate renewal and replacement (CLI, check timer, console requests).

Caddy (certmagic) stays the ONLY ACME client: nothing here talks to Let's Encrypt.

* ``renew`` (Let's Encrypt): Caddy runs with ``admin off`` and has no "renew now" command
  or API (Caddy v2.11.9 CLI and admin endpoints, checked 2026-12-15). certmagic renews a
  stored certificate that is inside its renewal window when the certificate is loaded at
  start-up and obtains a missing one at once (certmagic ``config.go`` ``manageOne``), so:

  - inside the renewal window: restart ``local-ai-caddy`` -> certmagic renews at start-up;
  - ``--force`` outside the window: back up and remove the stored certificate files
    (``<name>.crt/.key/.json``) through a Transaction, restart Caddy so it obtains a new
    one, verify the served certificate changed (new serial, valid, hostname, trusted) and
    roll back (restore + chown + restart) if it did not.

* ``upload`` (``provided`` mode): validate (PEM, key matches, names, not expired, chain
  order), install atomically with backups (key 0600, owned by the Caddy user), restart
  Caddy, verify the served fingerprint, roll back on failure.
* ``internal`` mode: Caddy's local CA renews automatically; nothing to do.

Privilege model: the console (user ``local-ai``) never gets root. It writes a request into
``/var/lib/local-ai/web/cert-requests/`` and starts ``local-ai-cert-renew.service`` (root,
oneshot) through the polkit rule that already lets it start ``local-ai-*`` units. That
service validates the request strictly, runs the action, and writes progress and the
result into its own root-owned ``/var/lib/local-ai-cert/`` that the console only reads.

Let's Encrypt production rate limits (docs/research/tls-certificates.md;
https://letsencrypt.org/docs/rate-limits/, updated 2026-08-05): 5 certificates per exact
set of names per 7 days (refill 1 per 34 h, no override), 50 per registered domain per 7
days, 5 authorization failures per name per hour, 300 new orders per account per 3 h.
ARI-coordinated renewals are exempt; a forced renewal is not.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import secrets
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import LocalAIError, PrecheckError, UsageError, VerificationError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.i18n import N_
from local_ai_infra.webadmin import certstatus
from local_ai_infra.webadmin.certstatus import (
    ACME_HINT,
    CertReport,
    Served,
    ServedProbe,
    SiteStatus,
)

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.settings.web import WebSettings

CHECK_UNIT = "local-ai-cert-check.service"
CHECK_TIMER = "local-ai-cert-check.timer"
RENEW_UNIT = "local-ai-cert-renew.service"
AUTO_RENEW_FILE = "auto-renew.json"
AUTO_RENEW_MIN_INTERVAL = 86400.0  # at most one automatic restart per day (rate limits)
REQUEST_MAX_AGE = 900.0
MAX_PEM_BYTES = 256 * 1024
MAX_REQUEST_BYTES = 8 * 1024
REQUEST_ID_RE = re.compile(r"^[a-f0-9]{16}$")
SITE_RE = re.compile(r"^(console|api)$")

# Shown on the Certificates page (translated there) and in the renewal confirmation.
RATE_LIMIT_NOTES = N_(
    "Let's Encrypt rate limits: 5 certificates for the same set of names per 7 days (no "
    "override) and 50 per registered domain per 7 days; 5 failed validations per name per "
    "hour pause new attempts. A forced renewal consumes one of the 5. "
    "(letsencrypt.org/docs/rate-limits, 2026-08-05)"
)
STAGING_NOTE = N_(
    "Testing against the staging CA first is not offered: it needs the same port 80 "
    "(HTTP-01) as the running Caddy and a configuration change, so the production "
    "certificate would stop being served during the test. The pre-flight checks below "
    "(DNS resolution, address of this host) cover common causes of failure without "
    "touching the service."
)

Log = Callable[[str], None]


def _caddy_unit() -> str:
    from local_ai_infra.webadmin.units import CADDY_UNIT

    return CADDY_UNIT


def _caddy_user() -> str:
    from local_ai_infra.webadmin.units import CADDY_USER

    return CADDY_USER


# -- helpers --------------------------------------------------------------------------------
def _site_status(report: CertReport, site: str | None) -> SiteStatus:
    for s in report.sites:
        if site in (None, s.site.name):
            return s
    raise UsageError(
        f"unknown site {site!r}", hint="sites: " + ", ".join(s.site.name for s in report.sites)
    )


def wait_for_new_certificate(
    probe: ServedProbe,
    port: int,
    server_name: str,
    *,
    old: str | None,
    cafile: Path | None,
    timeout: float,
    interval: float,
    sleep: Callable[[float], None] = time.sleep,
    expect_sha256: str | None = None,
    log: Log | None = None,
) -> Served:
    """Poll the served certificate until it differs from ``old`` (serial) or matches
    ``expect_sha256``; return the last observation."""
    deadline = time.monotonic() + max(timeout, 0.0)
    last = Served(error="not checked")
    while True:
        last = probe("127.0.0.1", port, server_name, cafile)
        det = last.details
        if det is not None:
            if expect_sha256 and det.sha256 == expect_sha256:
                return last
            if not expect_sha256 and det.serial != old:
                return last
        if time.monotonic() >= deadline:
            return last
        if log:
            log(f"waiting for Caddy to serve the new certificate ({last.error or 'unchanged'})")
        sleep(interval)


def _check_new(served: Served, server_name: str, *, old: str | None, trust: bool) -> list[str]:
    det = served.details
    if det is None:
        return [served.error or "no certificate served"]
    problems = []
    if det.serial == old:
        problems.append("the served certificate did not change (same serial)")
    if det.not_after_dt.timestamp() <= time.time():
        problems.append("the new certificate is expired")
    if not certstatus.hostname_ok(det, server_name):
        problems.append(f"the new certificate does not cover {server_name}")
    if trust and served.trusted is False:
        problems.append(f"the new certificate is not trusted: {served.trust_error}")
    return problems


def _restart_caddy(ctx: AppContext) -> None:
    ctx.cmd.run(["systemctl", "restart", _caddy_unit()], timeout=120)


# -- renew ----------------------------------------------------------------------------------
@dataclass
class RenewOptions:
    site: str | None = None
    force: bool = False
    timeout: float = 240.0
    interval: float = 5.0


def renew(
    ctx: AppContext,
    tx: Transaction,
    settings: WebSettings,
    options: RenewOptions,
    *,
    probe: ServedProbe = certstatus.default_probe,
    sleep: Callable[[float], None] = time.sleep,
    log: Log | None = None,
    caddy_data: Path | None = None,
) -> dict[str, Any]:
    """Renew the certificate of a site now (see the module docstring). Root only."""
    from local_ai_infra.webadmin.caddy import CaddyLayout

    say = log or ctx.console.info
    if settings.tls_mode == "internal":
        raise UsageError(
            "tls_mode=internal: Caddy's local CA renews its certificates automatically",
            hint="nothing to do; 'local-ai web cert status' shows the next renewal",
        )
    if settings.tls_mode == "provided":
        raise UsageError(
            "tls_mode=provided: nothing can renew an operator certificate",
            hint="upload a new one: console Certificates page, or "
            "'sudo local-ai web cert install --cert FILE --key FILE'",
        )
    layout = CaddyLayout.from_ctx(ctx)
    data = caddy_data or layout.data
    report = certstatus.check_certificates(ctx, settings, probe=probe, caddy_data=data)
    status = _site_status(report, options.site)
    det = status.details
    old_serial = det.serial if det else None
    due = bool(status.renewal and status.renewal.get("due"))
    if det is not None and not due and not options.force:
        raise UsageError(
            f"the certificate of {status.site.server_name} is not due for renewal yet "
            f"(due {status.renewal['due_at'] if status.renewal else '?'})",
            hint="Caddy renews it automatically; use --force to replace it now "
            "(counts against Let's Encrypt rate limits)",
        )
    if det is None and not options.force:
        raise PrecheckError(
            f"cannot read the served certificate: {status.served.error}",
            hint="start Caddy (systemctl start local-ai-caddy) or use --force to obtain a "
            "new certificate",
        )
    trust = not settings.acme_staging
    unit = _caddy_unit()
    if det is not None and due and not options.force:
        say(f"certificate due for renewal since {status.renewal['due_at']}: restarting {unit}")  # type: ignore[index]
        tx.run(["systemctl", "restart", unit], description=f"restart {unit} (renewal)", timeout=120)
        mode = "restart"
    else:
        stored = certstatus.read_stored(
            data,
            status.site.server_name,
            [s.issuer_dir for s in (status.stored,) if s and s.issuer_dir],
        )
        if not stored.readable or not stored.path:
            raise PrecheckError(
                f"cannot locate the stored certificate: {stored.note}",
                hint="run as root ('sudo local-ai web cert renew --force')",
            )
        folder = Path(stored.path).parent
        files = [p for p in sorted(folder.iterdir()) if p.is_file() and not p.is_symlink()]
        say(f"forced renewal: backing up and removing {len(files)} file(s) in {folder}")
        owner = f"{_caddy_user()}:{_caddy_user()}"

        def restore_service() -> None:
            ctx.cmd.run(["chown", "-R", owner, str(folder)])
            _restart_caddy(ctx)

        # Registered first so that it runs LAST on rollback, after the files are restored.
        tx.on_rollback(f"restore ownership of {folder} and restart {unit}", restore_service)
        for path in files:
            tx.remove_file(path)
        tx.run(["systemctl", "restart", unit], description=f"restart {unit} (obtain)", timeout=120)
        mode = "force"
    if ctx.dry_run:
        return {"ok": True, "mode": mode, "dry_run": True}
    say(f"waiting up to {options.timeout:.0f} s for Caddy to serve a new certificate")
    cafile = None
    served = wait_for_new_certificate(
        probe,
        status.site.port,
        status.site.server_name,
        old=old_serial,
        cafile=cafile,
        timeout=options.timeout,
        interval=options.interval,
        sleep=sleep,
        log=say,
    )
    problems = _check_new(served, status.site.server_name, old=old_serial, trust=trust)
    if problems:
        raise VerificationError(
            "renewal not confirmed: " + "; ".join(problems),
            hint=ACME_HINT + (" (the previous certificate is restored)" if mode == "force" else ""),
        )
    new = served.details
    assert new is not None  # noqa: S101 - _check_new returned no problem
    say(f"new certificate served: serial {new.serial}, valid until {new.not_after}")
    return {
        "ok": True,
        "mode": mode,
        "site": status.site.name,
        "old_serial": old_serial,
        "serial": new.serial,
        "not_after": new.not_after,
        "sha256": new.sha256,
    }


# -- provided certificate upload -------------------------------------------------------------
def check_chain_order(pem: bytes) -> int:
    """Leaf first, then each certificate issued by the next one. Returns the chain length."""
    from cryptography import x509

    try:
        chain = x509.load_pem_x509_certificates(pem)
    except ValueError as exc:
        raise PrecheckError(f"not a PEM certificate chain: {exc}") from exc
    for index, (child, parent) in enumerate(itertools.pairwise(chain)):
        if child.issuer != parent.subject:
            raise PrecheckError(
                f"chain order: certificate #{index + 1} ({child.subject.rfc4514_string()}) is "
                f"not issued by #{index + 2} ({parent.subject.rfc4514_string()})",
                hint="order the PEM file leaf first, then intermediates (root optional)",
            )
    return len(chain)


def validate_upload(cert_pem: bytes, key_pem: bytes, domain: str | None) -> dict[str, Any]:
    """validate_provided + chain order, on private temporary copies."""
    from local_ai_infra.webadmin.caddy import validate_provided

    if len(cert_pem) > MAX_PEM_BYTES or len(key_pem) > MAX_PEM_BYTES:
        raise PrecheckError("certificate or key larger than 256 KiB")
    length = check_chain_order(cert_pem)
    with tempfile.TemporaryDirectory(prefix="lai-cert-") as tmp:
        cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
        for path, data in ((cert, cert_pem), (key, key_pem)):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        info = validate_provided(cert, key, domain)
    leaf = certstatus.parse_certificate(cert_pem)
    return {
        "chain_length": length,
        "subject": info.subject,
        "names": list(info.names),
        "not_after": info.not_after.isoformat(),
        "days_left": info.days_left,
        "sha256": leaf.sha256,
    }


def install_provided(
    ctx: AppContext,
    tx: Transaction,
    settings: WebSettings,
    cert_pem: bytes,
    key_pem: bytes,
    *,
    probe: ServedProbe = certstatus.default_probe,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 60.0,
    log: Log | None = None,
) -> dict[str, Any]:
    from local_ai_infra.webadmin.caddy import CaddyLayout

    say = log or ctx.console.info
    if settings.tls_mode != "provided":
        raise UsageError(
            f"tls_mode={settings.tls_mode}: certificates are managed by Caddy",
            hint="uploading is only for tls_mode=provided",
        )
    info = validate_upload(cert_pem, key_pem, settings.domain)
    say(
        f"validated: {info['subject']} ({', '.join(info['names'])}), chain of "
        f"{info['chain_length']}, valid until {info['not_after']}"
    )
    if info["days_left"] < settings.cert_provided_warn_days:
        say(f"warning: the new certificate expires in {info['days_left']} days")
    layout = CaddyLayout.from_ctx(ctx)
    cert_path, key_path = layout.tls_dir / "cert.pem", layout.tls_dir / "key.pem"
    unit = _caddy_unit()

    def restore_service() -> None:
        if key_path.exists():
            ctx.cmd.run(["chown", f"{_caddy_user()}:{_caddy_user()}", str(key_path)])
        _restart_caddy(ctx)

    # Registered first so that it runs LAST on rollback, after the files are restored.
    tx.on_rollback(f"restart {unit} with the previous certificate", restore_service)
    tx.mkdir(layout.tls_dir, mode=0o750)
    tx.write_file(cert_path, cert_pem, mode=0o644)
    tx.write_file(key_path, key_pem, mode=0o600)
    tx.run(
        ["chown", f"{_caddy_user()}:{_caddy_user()}", str(key_path)],
        description="TLS key owned by the Caddy user (0600)",
    )
    tx.run(["systemctl", "restart", unit], description=f"restart {unit} (new certificate)")
    if ctx.dry_run:
        return {"ok": True, "dry_run": True, **info}
    name = settings.server_names()[0]
    served = wait_for_new_certificate(
        probe,
        settings.public_port,
        name,
        old=None,
        cafile=None,
        timeout=timeout,
        interval=2.0,
        sleep=sleep,
        expect_sha256=info["sha256"],
        log=say,
    )
    if served.details is None or served.details.sha256 != info["sha256"]:
        raise VerificationError(
            "Caddy does not serve the uploaded certificate: "
            + (served.error or f"fingerprint {served.details.sha256 if served.details else '?'}"),
            hint=f"{certstatus.JOURNAL_HINT} (the previous certificate is restored)",
        )
    say(f"Caddy now serves the uploaded certificate ({info['sha256'][:23]}...)")
    return {"ok": True, **info}


# -- periodic check (timer) ------------------------------------------------------------------
def run_check(
    ctx: AppContext,
    settings: WebSettings,
    *,
    probe: ServedProbe = certstatus.default_probe,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    write: bool = True,
) -> tuple[CertReport, list[str]]:
    """What ``local-ai-cert-check.service`` runs: check, record, auto-renew if overdue."""
    report = certstatus.check_certificates(ctx, settings, probe=probe, now=now)
    actions: list[str] = []
    out = certstatus.state_dir(ctx)
    if write and not ctx.dry_run:
        certstatus.write_status_file(out / certstatus.STATUS_FILE, report)
    overdue = [
        s
        for s in report.sites
        if s.renewal and s.renewal.get("overdue") and s.mode == "letsencrypt"
    ]
    if not overdue:
        return report, actions
    if not settings.cert_auto_renew:
        actions.append("renewal overdue; automatic restart disabled (web.cert_auto_renew)")
        return report, actions
    marker = out / AUTO_RENEW_FILE
    last = certstatus.load_status_file(marker) or {}
    if now() - float(last.get("time", 0)) < AUTO_RENEW_MIN_INTERVAL:
        actions.append("renewal overdue; automatic restart already attempted in the last 24 h")
        return report, actions
    if not ctx.is_root() and not ctx.dry_run:
        actions.append("renewal overdue; automatic restart needs root (run by the timer)")
        return report, actions
    ctx.start_operation_log("cert-auto-renew")
    result: dict[str, Any]
    try:
        with ctx.transaction("cert-auto-renew") as tx:
            result = renew(
                ctx, tx, settings, RenewOptions(site=overdue[0].site.name), probe=probe, sleep=sleep
            )
        actions.append(f"renewal overdue: restarted Caddy, new serial {result.get('serial')}")
    except LocalAIError as exc:
        result = {"ok": False, "error": exc.message}
        actions.append(f"renewal overdue: automatic renewal failed: {exc.message}")
    if not ctx.dry_run:
        atomic_write(marker, json.dumps({"time": now(), "result": result}).encode(), 0o644)
        report = certstatus.check_certificates(ctx, settings, probe=probe, now=now)
        certstatus.write_status_file(out / certstatus.STATUS_FILE, report)
    return report, actions


# -- console requests (privilege bridge) ---------------------------------------------------
def request_dir(ctx: AppContext) -> Path:
    """Written by the console user, read by the root service."""
    return ctx.paths.state / "web" / "cert-requests"


def _read_untrusted(path: Path, limit: int) -> bytes:
    """Read a file from a directory the console user controls: no symlink, regular, bounded."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError as exc:
        raise UsageError(f"{path.name}: missing") from exc
    except OSError as exc:
        raise UsageError(f"{path.name}: refused ({exc.strerror})") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise UsageError(f"{path.name}: not a regular file of at most {limit} bytes")
        return handle.read(limit + 1)[:limit]


def parse_request(raw: bytes, *, now: float) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise UsageError("request: invalid JSON") from exc
    if not isinstance(data, dict):
        raise UsageError("request: object expected")
    rid, action = str(data.get("id", "")), data.get("action")
    if not REQUEST_ID_RE.match(rid):
        raise UsageError("request: invalid id")
    if action not in ("renew", "upload"):
        raise UsageError("request: action must be renew or upload")
    site = data.get("site") or "console"
    if not isinstance(site, str) or not SITE_RE.match(site):
        raise UsageError("request: invalid site")
    created = data.get("created")
    if not isinstance(created, int | float) or not now - REQUEST_MAX_AGE <= created <= now + 60:
        raise UsageError("request: expired or from the future")
    actor = str(data.get("actor", "-"))[:64]
    return {
        "id": rid,
        "action": action,
        "site": site,
        "force": data.get("force") is True,
        "actor": re.sub(r"[^A-Za-z0-9_.:@-]", "?", actor),
        "created": float(created),
    }


def apply_request(
    ctx: AppContext,
    settings: WebSettings,
    *,
    probe: ServedProbe = certstatus.default_probe,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """``local-ai-cert-renew.service``: run the pending console request (root)."""
    folder = request_dir(ctx)
    req_file = folder / "request.json"
    try:
        request = parse_request(_read_untrusted(req_file, MAX_REQUEST_BYTES), now=now())
    finally:
        req_file.unlink(missing_ok=True)
    out = certstatus.state_dir(ctx)
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / f"request-{request['id']}.log"

    def log(line: str) -> None:
        ctx.console.info(line)
        fd = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(time.strftime("%H:%M:%S ", time.gmtime()) + line + "\n")

    ctx.start_operation_log(f"cert-{request['action']}")
    log(f"request {request['id']} by {request['actor']}: {request['action']} {request['site']}")
    result: dict[str, Any]
    try:
        if request["action"] == "renew":
            with ctx.transaction("cert-renew") as tx:
                result = renew(
                    ctx,
                    tx,
                    settings,
                    RenewOptions(site=request["site"], force=request["force"]),
                    probe=probe,
                    sleep=sleep,
                    log=log,
                )
        else:
            cert = _read_untrusted(folder / "upload-cert.pem", MAX_PEM_BYTES)
            key = _read_untrusted(folder / "upload-key.pem", MAX_PEM_BYTES)
            with ctx.transaction("cert-install") as tx:
                result = install_provided(
                    ctx, tx, settings, cert, key, probe=probe, sleep=sleep, log=log
                )
    except LocalAIError as exc:
        log(f"FAILED: {exc.message}" + (f" ({exc.hint})" if exc.hint else ""))
        result = {"ok": False, "error": exc.message, "hint": exc.hint}
    finally:
        for name in ("upload-cert.pem", "upload-key.pem"):
            (folder / name).unlink(missing_ok=True)
    result["id"] = request["id"]
    atomic_write(out / f"request-{request['id']}.json", json.dumps(result).encode(), 0o644)
    if result.get("ok"):
        log("done")
    with_report = certstatus.check_certificates(ctx, settings, probe=probe, now=now)
    certstatus.write_status_file(out / certstatus.STATUS_FILE, with_report)
    return result


class CertRequests:
    """Console side of the bridge: submit a request, start the root unit, follow it."""

    def __init__(
        self,
        ctx: AppContext,
        *,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 900.0,
    ) -> None:
        self.ctx = ctx
        self.sleep = sleep
        self.timeout = timeout

    def submit(
        self,
        action: str,
        actor: str,
        *,
        site: str = "console",
        force: bool = False,
        cert_pem: bytes | None = None,
        key_pem: bytes | None = None,
    ) -> str:
        folder = request_dir(self.ctx)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if (folder / "request.json").exists():
            raise UsageError(
                "another certificate request is pending", hint=f"systemctl status {RENEW_UNIT}"
            )
        rid = secrets.token_hex(8)
        if action == "upload":
            if cert_pem is None or key_pem is None:
                raise UsageError("certificate and key are required")
            atomic_write(folder / "upload-cert.pem", cert_pem, 0o600)
            atomic_write(folder / "upload-key.pem", key_pem, 0o600)
        body = {
            "id": rid,
            "action": action,
            "site": site,
            "force": force,
            "actor": actor,
            "created": time.time(),
        }
        atomic_write(folder / "request.json", json.dumps(body).encode(), 0o600)
        return rid

    def start(self) -> None:
        # Allowed for the console user by the polkit rule (local-ai-* units, verb start).
        self.ctx.cmd.run(["systemctl", "start", "--no-block", RENEW_UNIT], timeout=30)

    def follow(self, rid: str, emit: Log, cancelled: Callable[[], bool]) -> dict[str, Any]:
        out = certstatus.state_dir(self.ctx)
        log_path, result_path = out / f"request-{rid}.log", out / f"request-{rid}.json"
        seen = 0
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                lines = log_path.read_text("utf-8").splitlines()
            except OSError:
                lines = []
            for line in lines[seen:]:
                emit(line)
            seen = max(seen, len(lines))
            result = certstatus.load_status_file(result_path)
            if result is not None:
                return result
            if cancelled():
                raise UsageError(
                    "stopped following; the operation continues on the server",
                    hint=f"journalctl -u {RENEW_UNIT} -e",
                )
            if time.monotonic() >= deadline:
                raise VerificationError(
                    f"no result from {RENEW_UNIT} after {self.timeout:.0f} s",
                    hint=f"journalctl -u {RENEW_UNIT} -e",
                )
            self.sleep(1.0)
