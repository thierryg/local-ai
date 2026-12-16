"""Second factor (TOTP, RFC 6238) of console administrators (``web.admin_mfa``).

Policy: ``off`` (never asked), ``optional`` (asked from admins who enrolled), ``required``
(every admin; one without a factor must enroll right after the password, before any admin
page is reachable).

Store: ``/etc/local-ai/web/admins-mfa.json`` (0600, next to ``admins.json``), written under
an ``fcntl`` lock through a :class:`~local_ai_infra.core.transaction.Transaction`. Per admin:
the Base32 secret, the enrollment time, the last accepted TOTP step (a code is accepted once:
replay guard) and the SHA-256 digests of the unused recovery codes (single use).

Login flow: the password step leaves the session anonymous (``Session.user is None``) with
``mfa_user`` set, so :func:`~local_ai_infra.webadmin.app.require_admin` refuses it; the
second step (``/admin/login/mfa``) rotates the session id and grants access.
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib
import json
import os
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from local_ai_infra.core import totp
from local_ai_infra.core.errors import ConfigError, LocalAIError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.i18n import N_, gettext, translate_known
from local_ai_infra.webadmin.app import (
    AdminDep,
    CsrfDep,
    Principal,
    WebState,
    _safe_next,
    _set_cookie,
    client_ip,
)
from local_ai_infra.webadmin.security import Session, constant_time_equal
from local_ai_infra.webadmin.stores import SECRET_FILE_MODE, USERNAME_RE, now_iso, web_dir

ISSUER = "local-ai admin"
MFA_FILE = "admins-mfa.json"


def mfa_file(paths: Paths) -> Path:
    return web_dir(paths) / MFA_FILE


@dataclass
class AdminMfaRecord:
    secret: str
    enrolled: str
    last_step: int | None = None
    recovery: list[str] = field(default_factory=list)
    """SHA-256 digests of the unused recovery codes."""


class AdminMfaStore:
    """TOTP secrets of console administrators."""

    def __init__(self, paths: Paths) -> None:
        self.path = mfa_file(paths)
        self.lock_path = self.path.with_name(MFA_FILE + ".lock")

    def load(self) -> dict[str, AdminMfaRecord]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = data.get("mfa", {}) if isinstance(data, dict) else None
            records = {str(k): AdminMfaRecord(**v) for k, v in (items or {}).items()}
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise ConfigError(
                f"{self.path}: unreadable: {exc}", hint="restore it from backups"
            ) from exc
        return records

    def get(self, user: str) -> AdminMfaRecord | None:
        return self.load().get(user)

    def status(self) -> dict[str, bool]:
        """Enrolled admins (``True``); admins absent from the mapping have no factor."""
        return {user: True for user in self.load()}

    @contextlib.contextmanager
    def _locked(self, tx: Transaction) -> Iterator[dict[str, AdminMfaRecord]]:
        tx.mkdir(self.path.parent, mode=0o700)
        fd: int | None = None
        if self.path.parent.is_dir():  # absent only in dry-run
            fd = os.open(self.lock_path, os.O_RDONLY | os.O_CREAT, 0o600)
        try:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            records = self.load()
            before = _dump(records)
            yield records
            after = _dump(records)
            if after != before:
                tx.write_file(self.path, after, mode=SECRET_FILE_MODE)
        finally:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def enroll(self, tx: Transaction, user: str, secret: str, code: str) -> list[str]:
        """Activate ``secret`` once ``code`` proves the authenticator works; returns the
        recovery codes (shown once, only digests are kept)."""
        step = totp.verify(secret, code)
        if step is None:
            raise UsageError(N_("the code does not match; check the device clock and retry"))
        codes = totp.generate_recovery_codes()
        with self._locked(tx) as records:
            records[user] = AdminMfaRecord(
                secret=secret,
                enrolled=now_iso(),
                last_step=step,
                recovery=[totp.recovery_digest(c) for c in codes],
            )
        return codes

    def verify(self, tx: Transaction, user: str, code: str) -> bool:
        """A fresh TOTP code (replays refused) or an unused recovery code (consumed)."""
        with self._locked(tx) as records:
            record = records.get(user)
            if record is None:
                return False
            step = totp.verify(record.secret, code, last_step=record.last_step)
            if step is not None:
                record.last_step = step
                return True
            digest = totp.recovery_digest(code)
            hit = None
            for candidate in record.recovery:  # every candidate, constant time
                if constant_time_equal(candidate, digest):
                    hit = candidate
            if hit is None:
                return False
            record.recovery = [c for c in record.recovery if c != hit]
            return True

    def reset(self, tx: Transaction, user: str) -> bool:
        """Remove the factor of ``user`` (lost device). ``False`` when none was enrolled."""
        with self._locked(tx) as records:
            return records.pop(user, None) is not None


def _dump(records: dict[str, AdminMfaRecord]) -> bytes:
    payload = {"version": 1, "mfa": {k: asdict(v) for k, v in sorted(records.items())}}
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()


# -- policy and login helpers -------------------------------------------------------------------
def second_factor_needed(state: WebState, user: str) -> bool:
    policy = state.settings.admin_mfa
    if policy == "off":
        return False
    if policy == "required":
        return True
    return AdminMfaStore(state.ctx.paths).get(user) is not None


def begin(state: WebState, old: Session | None, user: str, nxt: str) -> Session:
    """Password verified: a fresh anonymous session waiting for the second factor."""
    if old is not None:
        state.sessions.destroy(old)
    pending = state.sessions.create()
    pending.mfa_user = user
    pending.mfa_next = nxt
    pending.mfa_enroll = AdminMfaStore(state.ctx.paths).get(user) is None
    return pending


def qr_svg(uri: str) -> str | None:
    """Inline SVG of ``uri`` when :mod:`local_ai_infra.core.qr` is available."""
    try:
        module = importlib.import_module("local_ai_infra.core.qr")
        render = getattr(module, "qr_svg", None)
        result = render(uri, scale=4) if callable(render) else None
    except (ImportError, ValueError, LocalAIError):
        return None
    return result if isinstance(result, str) else None


def enrollment_context(user: str, secret: str) -> dict[str, Any]:
    uri = totp.provisioning_uri(secret, user, ISSUER)
    grouped = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))
    return {"otpauth": uri, "secret_text": grouped, "qr": qr_svg(uri)}


# -- routes ------------------------------------------------------------------------------------
def register(  # noqa: PLR0915 - route table
    app: FastAPI,
    state: WebState,
    *,
    render: Callable[..., Response],
    confirm_page: Callable[..., Response | None],
) -> None:

    store = AdminMfaStore(state.ctx.paths)

    def pending_of(request: Request) -> Session | None:
        session = state.sessions.get(request.cookies.get(state.cookie_name))
        if session is None or session.user is not None or not session.mfa_user:
            return None
        return session

    def page(
        request: Request, session: Session, *, error: str | None = None, status: int = 200
    ) -> Response:
        user = session.mfa_user or ""
        context: dict[str, Any] = {
            "csrf": session.csrf,
            "mfa_user": user,
            "error": error,
            "enroll": session.mfa_enroll,
            "nav": (),
        }
        if session.mfa_enroll:
            session.mfa_secret = session.mfa_secret or totp.generate_secret()
            context.update(enrollment_context(user, session.mfa_secret))
        response = render(request, "login_mfa.html", None, status_code=status, **context)
        _set_cookie(response, state, state.sessions.cookie_value(session))
        return response

    @app.get("/admin/login/mfa", response_class=HTMLResponse)
    def login_mfa_form(request: Request) -> Response:
        session = pending_of(request)
        if session is None:
            return RedirectResponse("/admin/login", status_code=303)
        return page(request, session)

    @app.post("/admin/login/mfa", response_class=HTMLResponse)
    async def login_mfa(request: Request) -> Response:
        session = pending_of(request)
        if session is None:
            return RedirectResponse("/admin/login", status_code=303)
        form = await request.form()
        sent = str(form.get("csrf_token") or "")
        code = str(form.get("code") or "")[:64]
        user = session.mfa_user or ""
        ip = client_ip(request)
        if not constant_time_equal(sent, session.csrf):
            state.audit.record(actor=user, action="login.mfa", result="csrf", ip=ip)
            return page(
                request,
                session,
                error=gettext("Your form expired. Please try again."),
                status=403,
            )
        keys = (f"user:{user}", f"ip:{ip}")
        wait = state.throttle.retry_after(*keys)
        if wait:
            state.audit.record(actor=user, action="login.mfa", result="locked", ip=ip)
            response = page(
                request,
                session,
                status=429,
                error=gettext(
                    "Too many failed attempts. Try again in %(seconds)s seconds.", seconds=wait
                ),
            )
            response.headers["Retry-After"] = str(wait)
            return response
        codes: list[str] | None = None
        try:
            if session.mfa_enroll:
                secret = session.mfa_secret or ""

                def enroll() -> list[str]:
                    with state.ctx.transaction("web-admin-mfa-enroll") as tx:
                        return store.enroll(tx, user, secret, code)

                codes = await run_in_threadpool(enroll)
                ok = True
            else:

                def check() -> bool:
                    with state.ctx.transaction("web-admin-mfa-verify") as tx:
                        return store.verify(tx, user, code)

                ok = await run_in_threadpool(check)
        except UsageError:
            ok = False
        if not ok:
            locked = state.throttle.failure(*keys)
            state.audit.record(actor=user, action="login.mfa", result="failed", ip=ip)
            if locked:
                response = page(
                    request,
                    session,
                    status=429,
                    error=gettext(
                        "Too many failed attempts. Try again in %(seconds)s seconds.",
                        seconds=locked,
                    ),
                )
                response.headers["Retry-After"] = str(locked)
                return response
            return page(request, session, error=gettext("Invalid code."), status=401)
        state.throttle.success(*keys)
        nxt = _safe_next(session.mfa_next)
        new = state.sessions.login(session, user)
        if codes is not None:
            state.audit.record(
                actor=user,
                action="admin.mfa-enroll",
                result="ok",
                ip=ip,
                target=user,
                at_login=True,
            )
        state.audit.record(actor=user, action="login.mfa", result="ok", ip=ip)
        if codes is not None:
            principal = Principal(user=user, via="session", session=new)
            response = render(
                request, "mfa_recovery.html", principal, page="settings", codes=codes, next_url=nxt
            )
        else:
            response = RedirectResponse(nxt, status_code=303)
        _set_cookie(response, state, state.sessions.cookie_value(new))
        return response

    # -- settings: enroll, disable, reset another admin ------------------------------------------
    def interactive(p: Principal) -> Session:
        if p.via != "session" or p.session is None:
            raise HTTPException(403, gettext("Second-factor changes need an interactive session."))
        return p.session

    def flash(p: Principal, kind: str, message: str) -> None:
        if p.session is not None:
            p.session.flash.append((kind, message))

    def back() -> RedirectResponse:
        return RedirectResponse("/admin/settings", status_code=303)

    @app.post("/admin/settings/mfa/start", response_class=HTMLResponse)
    def mfa_start(request: Request, p: CsrfDep) -> Response:
        session = interactive(p)
        if state.settings.admin_mfa == "off":
            raise HTTPException(400, gettext("Second factors are disabled (web.admin_mfa: off)."))
        session.mfa_secret = totp.generate_secret()
        return render(
            request,
            "mfa_enroll.html",
            p,
            page="settings",
            **enrollment_context(p.user, session.mfa_secret),
        )

    @app.post("/admin/settings/mfa/confirm", response_class=HTMLResponse)
    async def mfa_confirm(request: Request, p: CsrfDep) -> Response:
        session = interactive(p)
        form = await request.form()
        code = str(form.get("code") or "")[:64]
        secret = session.mfa_secret
        if not secret:
            flash(p, "error", gettext("Start the enrollment again."))
            return back()

        def enroll() -> list[str]:
            with state.ctx.transaction("web-admin-mfa-enroll") as tx:
                return store.enroll(tx, p.user, secret, code)

        try:
            codes = await run_in_threadpool(enroll)
        except LocalAIError as exc:
            state.audit.record(
                actor=p.user,
                action="admin.mfa-enroll",
                result="failed",
                ip=client_ip(request),
                target=p.user,
            )
            return render(
                request,
                "mfa_enroll.html",
                p,
                page="settings",
                error=translate_known(exc.message),
                status_code=400,
                **enrollment_context(p.user, secret),
            )
        session.mfa_secret = None
        state.audit.record(
            actor=p.user,
            action="admin.mfa-enroll",
            result="ok",
            ip=client_ip(request),
            target=p.user,
        )
        return render(
            request,
            "mfa_recovery.html",
            p,
            page="settings",
            codes=codes,
            next_url="/admin/settings",
        )

    @app.post("/admin/settings/mfa/disable")
    async def mfa_disable(request: Request, p: CsrfDep) -> Response:
        interactive(p)
        if state.settings.admin_mfa == "required":
            flash(p, "error", gettext("A second factor is required for every administrator."))
            return back()
        form = await request.form()
        password = str(form.get("current") or "")
        ok = await run_in_threadpool(state.admins.authenticate, p.user, password)
        if not ok:
            state.audit.record(
                actor=p.user,
                action="admin.mfa-disable",
                result="rejected",
                ip=client_ip(request),
                target=p.user,
            )
            flash(p, "error", gettext("Second factor not removed: the current password is wrong."))
            return back()

        def reset() -> bool:
            with state.ctx.transaction("web-admin-mfa-disable") as tx:
                return store.reset(tx, p.user)

        await run_in_threadpool(reset)
        state.audit.record(
            actor=p.user,
            action="admin.mfa-disable",
            result="ok",
            ip=client_ip(request),
            target=p.user,
        )
        flash(p, "ok", gettext("Second factor removed from your account."))
        return back()

    @app.post("/admin/settings/mfa/reset/{name}")
    async def mfa_reset(request: Request, name: str, p: CsrfDep) -> Response:
        if not USERNAME_RE.match(name) or name not in state.admins.load():
            raise HTTPException(404, gettext("No such administrator."))
        if name == p.user:
            raise HTTPException(400, gettext("Use 'Remove my second factor' for your own account."))
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        confirm = confirm_page(
            request,
            p,
            form,
            title=gettext("Reset a second factor"),
            danger=True,
            message=gettext(
                "Remove the second factor of %(user)s? Use it when the device is lost; with "
                "web.admin_mfa: required, they enroll a new one at next login.",
                user=name,
            ),
        )
        if confirm is not None:
            return confirm

        def reset() -> bool:
            with state.ctx.transaction("web-admin-mfa-reset") as tx:
                return store.reset(tx, name)

        removed = await run_in_threadpool(reset)
        state.audit.record(
            actor=p.user,
            action="admin.mfa-reset",
            result="ok" if removed else "noop",
            ip=client_ip(request),
            target=name,
        )
        flash(
            p,
            "ok" if removed else "info",
            gettext("Second factor of %(user)s removed.", user=name)
            if removed
            else gettext("%(user)s had no second factor.", user=name),
        )
        return back()

    @app.get("/admin/api/admin-mfa")
    def api_mfa_status(_p: AdminDep) -> Any:
        return {"policy": state.settings.admin_mfa, "enrolled": store.status()}


def settings_context(state: WebState, user: str) -> dict[str, Any]:
    """What the Settings page shows about second factors (never a secret)."""
    try:
        enrolled = AdminMfaStore(state.ctx.paths).status()
        error = None
    except LocalAIError as exc:
        enrolled, error = {}, exc.message
    return {
        "mfa_policy": state.settings.admin_mfa,
        "mfa_enrolled": enrolled,
        "mfa_mine": bool(enrolled.get(user)),
        "mfa_error": error,
    }
