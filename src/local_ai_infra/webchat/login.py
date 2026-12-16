"""Login routes of the chat service: login, logout, password, second factor, links.

Login sequence (``docs/architecture/web-chat.md`` §6.1, §7.1): user name **or** e-mail and
password, then, when the account needs it, the steps of :attr:`Identity.stage` in this
order: TOTP code of an enrolled account (``/_auth/mfa``), forced password change
(``/_auth/password``), TOTP enrollment required by policy (``/_auth/mfa/enroll``). Until the
last step is done the session is *restricted*: ``/_auth/verify`` refuses it and no chat
page is served.

``/_auth/link/<secret>`` sets a password from an invitation or reset link created by an
administrator (:meth:`ChatUserStore.create_link`), then sends the user to the login page.

Every form carries the CSRF synchronizer token; failures of the password, the TOTP code
and the current-password confirmation share the lockout counters (per user and per source
address). Error messages are uniform: they never tell whether an account exists.

Single sign-on (:mod:`local_ai_infra.webchat.sso_routes`): when ``chat.sso`` is enabled the
login page shows "Sign in with <IdP>"; the local form stays unless
``chat.sso.allow_local_login`` is false, in which case only ``break_glass_users`` may log
in with a password (``/_auth/login?local=1``) and everybody else gets the uniform error.
SSO accounts have no local password: the password form refuses them uniformly.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from local_ai_infra.core import totp
from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.i18n import N_, gettext, ngettext, translate_known
from local_ai_infra.webadmin.app import client_ip
from local_ai_infra.webadmin.security import (
    check_password_policy,
    constant_time_equal,
    dummy_verify,
)
from local_ai_infra.webchat.account import qr_svg
from local_ai_infra.webchat.app import (
    INVALID_LOGIN,
    AuthRequired,
    ChatState,
    _check_csrf,
    _clear_cookie,
    _form,
    _set_cookie,
    reauthenticate_user,
)
from local_ai_infra.webchat.auth import Identity, safe_next, stage_url
from local_ai_infra.webchat.users import ChatUser, mfa_needed

Render = Callable[..., Response]
TOTP_ISSUER = "local-ai chat"
USER_STORE_MESSAGES = (
    N_("the code does not match; check the device clock and retry"),
    N_("this link is invalid or has expired; ask for a new one"),
    N_("this account is disabled"),
    N_("the new password must differ from the current one"),
)
"""Constant :class:`UsageError` messages of :mod:`~.users` shown on these pages
(:func:`translate_known`)."""


def too_many_attempts(seconds: int) -> str:
    return ngettext(
        "Too many failed attempts. Try again in %(num)d second.",
        "Too many failed attempts. Try again in %(num)d seconds.",
        seconds,
    )


def _back(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def register_login_routes(app: FastAPI, state: ChatState, render: Render) -> None:  # noqa: PLR0915
    home = state.home

    def fresh_identity(user: ChatUser, mfa_ok: bool, old: Any) -> tuple[Identity, Any]:
        session = state.sessions.login_user(old, user, mfa_ok=mfa_ok)
        needed = mfa_needed(user, state.directory.groups(), state.chat.mfa)
        return Identity(session, user, needed), session

    def remember(request: Request, username: str, result: str, *, mfa: bool = False) -> None:
        """Login history of the account (shown on "My account"); never blocks a login."""
        try:
            state.history.record_login(
                username,
                ip=client_ip(request),
                user_agent=request.headers.get("user-agent"),
                mfa=mfa,
                result=result,
            )
        except Exception:  # noqa: BLE001 - sqlite or disk errors must not block the login
            state.record(request, username, "chat.login_history", "failed")

    def logged_in(request: Request) -> Identity:
        who = state.identity(request)
        if who is None:
            raise AuthRequired
        return who

    # -- login / logout ----------------------------------------------------------------------
    def local_view(local: bool) -> dict[str, bool]:
        settings = state.sso_settings()
        show = settings is None or settings.allow_local_login or local
        return {"show_local": show, "local_only": settings is not None and local}

    @app.get("/_auth/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str | None = None, local: str | None = None) -> Response:
        nxt = safe_next(next, home())
        who = state.identity(request)
        if who is not None:
            return _back(stage_url(who.stage, nxt, home()))
        session = state.sessions.create()
        response = render(request, "login.html", None, csrf=session.csrf, next=nxt, error=None,
                          **local_view(local == "1"))  # fmt: skip
        _set_cookie(response, state, session)
        return response

    @app.post("/_auth/login", response_class=HTMLResponse)
    async def login(request: Request) -> Response:
        form = await _form(request)
        session = state.sessions.get(request.cookies.get(state.cookie_name))
        login_name = form.get("username", "").strip().lower()[:254]
        password = form.get("password", "")
        nxt = safe_next(form.get("next"), home())

        def fail(message: str, status: int, *, retry: int = 0) -> Response:
            anon = state.sessions.create()
            response = render(request, "login.html", None, status_code=status,
                              csrf=anon.csrf, next=nxt, error=message, username=login_name,
                              **local_view(form.get("local") == "1"))  # fmt: skip
            if retry:
                response.headers["Retry-After"] = str(retry)
            _set_cookie(response, state, anon)
            return response

        if session is None or not constant_time_equal(form.get("csrf_token", ""), session.csrf):
            state.record(request, None, "chat.login", "csrf")
            return fail(gettext("Your login form expired. Please try again."), 403)
        known = state.directory.find(login_name)
        # One counter per account whether the user typed the user name or the e-mail.
        keys = (f"user:{known.username if known else login_name}", f"ip:{client_ip(request)}")
        actor = known.username if known else None
        wait = state.throttle.retry_after(*keys)
        if wait:
            state.record(request, actor, "chat.login", "locked")
            if actor:
                remember(request, actor, "locked")
            return fail(too_many_attempts(wait), 429, retry=wait)
        if state.sso is not None and not state.sso.local_login_allowed(
            login_name, *((known.username, known.email) if known else ())
        ):
            # Local login turned off (SSO only) and not a break-glass account: same answer
            # and cost as a wrong password, counted by the lockout.
            await run_in_threadpool(dummy_verify, password)
            state.throttle.failure(*keys)
            state.record(request, actor, "chat.login", "local-login-disabled")
            if actor:
                remember(request, actor, "local login disabled")
            return fail(gettext(INVALID_LOGIN), 401)
        user = await run_in_threadpool(state.users.authenticate, login_name, password)
        if user is None:
            locked = state.throttle.failure(*keys)
            state.record(request, actor, "chat.login", "failed")
            if actor:
                remember(request, actor, "wrong password")
            if locked:
                return fail(too_many_attempts(locked), 429, retry=locked)
            return fail(gettext(INVALID_LOGIN), 401)
        state.throttle.success(*keys)
        state.directory.invalidate()
        who, new = fresh_identity(user, False, session)
        result = "ok" if not who.restricted else f"password ok, {who.stage} pending"
        state.record(request, user.username, "chat.login", result)
        remember(request, user.username, result)
        response = _back(stage_url(who.stage, nxt, home()))
        _set_cookie(response, state, new)
        return response

    @app.get("/_auth/logout", response_class=HTMLResponse)
    def logout_confirm(request: Request) -> Response:
        who = state.identity(request)
        if who is None:
            return _back("/_auth/login")
        return render(request, "logout.html", who)

    @app.post("/_auth/logout")
    async def logout(request: Request) -> Response:
        session = state.sessions.get(request.cookies.get(state.cookie_name))
        form = await _form(request)
        continuation: Response | None = None
        if session is not None:
            _check_csrf(session, form.get("csrf_token"))
            state.record(request, session.user, "chat.logout",
                         sso=session.sso_external_id is not None or None)  # fmt: skip
            state.sessions.destroy(session)
            if session.user is not None:
                from local_ai_infra.webchat.sso_routes import logout_page  # noqa: PLC0415

                continuation = logout_page(state, render, request, session)
        response = continuation or _back("/_auth/login")
        _clear_cookie(response, state)
        return response

    # -- password change ---------------------------------------------------------------------
    @app.get("/_auth/password", response_class=HTMLResponse)
    def password_form(request: Request, next: str | None = None) -> Response:
        who = logged_in(request)
        nxt = safe_next(next, home())
        if who.user.is_sso:  # the IdP manages the password
            return _back("/_auth/account")
        if who.stage == "mfa":
            return _back(stage_url("mfa", nxt, home()))
        return render(request, "password.html", who, next=nxt, errors=[])

    @app.post("/_auth/password", response_class=HTMLResponse)
    async def change_password(request: Request) -> Response:
        who = logged_in(request)
        form = await _form(request)
        _check_csrf(who.session, form.get("csrf_token"))
        nxt = safe_next(form.get("next"), home())
        if who.user.is_sso:
            return _back("/_auth/account")
        if who.stage == "mfa":
            return _back(stage_url("mfa", nxt, home()))
        name = who.user.username
        current, new = form.get("current_password", ""), form.get("new_password", "")
        problems: list[str] = []
        if not await reauthenticate_user(request, state, who, current):
            problems.append(gettext("the current password is wrong (or too many attempts)"))
        if new != form.get("repeat_password", ""):
            problems.append(gettext("the two new passwords differ"))
        if new == current:
            problems.append(gettext("the new password must differ from the current one"))
        problems += check_password_policy(name, new)
        if problems:
            state.record(request, name, "chat.password", "rejected")
            return render(request, "password.html", who, status_code=400, next=nxt,
                          errors=problems)  # fmt: skip

        def apply() -> ChatUser:
            with state.ctx.transaction("chat-password") as tx:
                return state.users.set_password(tx, name, new, must_change=False)

        try:
            updated = await run_in_threadpool(apply)
        except (LocalAIError, OSError) as exc:
            state.record(request, name, "chat.password", "failed")
            message = (
                translate_known(exc.message)
                if isinstance(exc, UsageError)
                else gettext("The password could not be changed. Please contact an administrator.")
            )
            return render(request, "password.html", who, status_code=500, next=nxt,
                          errors=[message])  # fmt: skip
        state.directory.invalidate()
        fresh, session = fresh_identity(updated, who.session.mfa_ok, who.session)
        ended = state.sessions.destroy_user(name, keep=session)
        state.record(request, name, "chat.password", "ok", other_sessions_ended=ended)
        response = _back(stage_url(fresh.stage, nxt, home()))
        _set_cookie(response, state, session)
        return response

    # -- second factor ---------------------------------------------------------------------------
    @app.get("/_auth/mfa", response_class=HTMLResponse)
    def mfa_form(request: Request, next: str | None = None) -> Response:
        who = logged_in(request)
        nxt = safe_next(next, home())
        if who.stage != "mfa":
            return _back(stage_url(who.stage, nxt, home()))
        return render(request, "mfa.html", who, next=nxt, error=None)

    @app.post("/_auth/mfa", response_class=HTMLResponse)
    async def mfa_check(request: Request) -> Response:
        who = logged_in(request)
        form = await _form(request)
        _check_csrf(who.session, form.get("csrf_token"))
        nxt = safe_next(form.get("next"), home())
        if who.stage != "mfa":
            return _back(stage_url(who.stage, nxt, home()))
        name = who.user.username
        keys = (f"user:{name}", f"ip:{client_ip(request)}")
        wait = state.throttle.retry_after(*keys)
        if wait:
            state.record(request, name, "chat.mfa", "locked")
            remember(request, name, "locked", mfa=True)
            message = too_many_attempts(wait)
            return render(request, "mfa.html", who, status_code=429, next=nxt, error=message)
        code = form.get("code", "")[:32]

        def check() -> bool:
            with state.ctx.transaction("chat-mfa") as tx:
                return state.users.verify_second_factor(tx, name, code)

        try:
            ok = await run_in_threadpool(check)
        except (LocalAIError, OSError):
            ok = False
        if not ok:
            state.throttle.failure(*keys)
            state.record(request, name, "chat.mfa", "failed")
            remember(request, name, "wrong code", mfa=True)
            return render(request, "mfa.html", who, status_code=401, next=nxt,
                          error=gettext("Invalid code."))  # fmt: skip
        state.throttle.success(*keys)
        fresh, session = fresh_identity(who.user, True, who.session)
        state.record(request, name, "chat.mfa", "ok")
        remember(request, name, "ok", mfa=True)
        response = _back(stage_url(fresh.stage, nxt, home()))
        _set_cookie(response, state, session)
        return response

    def may_enroll(who: Identity) -> bool:
        if who.stage == "enroll":
            return True
        return who.stage == "ok" and not who.user.mfa_enabled and state.chat.mfa != "off"

    def enroll_page(request: Request, who: Identity, secret: str, nxt: str, *,
                    status_code: int = 200, error: str | None = None) -> Response:  # fmt: skip
        uri = totp.provisioning_uri(secret, who.user.email, TOTP_ISSUER)
        grouped = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))
        return render(request, "mfa_enroll.html", who, status_code=status_code, next=nxt,
                      error=error, secret=grouped, uri=uri, qr=qr_svg(uri))  # fmt: skip

    @app.get("/_auth/mfa/enroll", response_class=HTMLResponse)
    def enroll_form(request: Request, next: str | None = None) -> Response:
        who = logged_in(request)
        nxt = safe_next(next, home())
        if not may_enroll(who):
            return _back(stage_url(who.stage, nxt, home()))
        if who.session.enroll_secret is None:
            who.session.enroll_secret = totp.generate_secret()
        return enroll_page(request, who, who.session.enroll_secret, nxt)

    @app.post("/_auth/mfa/enroll", response_class=HTMLResponse)
    async def enroll(request: Request) -> Response:
        who = logged_in(request)
        form = await _form(request)
        _check_csrf(who.session, form.get("csrf_token"))
        nxt = safe_next(form.get("next"), home())
        secret = who.session.enroll_secret
        if not may_enroll(who) or secret is None:
            return _back(stage_url(who.stage, nxt, home()))
        name = who.user.username
        code = form.get("code", "")[:32]

        def apply() -> list[str]:
            with state.ctx.transaction("chat-mfa-enroll") as tx:
                return state.users.enroll_mfa(tx, name, secret, code)

        try:
            codes = await run_in_threadpool(apply)
        except (LocalAIError, OSError) as exc:
            state.record(request, name, "chat.mfa.enroll", "failed")
            message = (
                translate_known(exc.message)
                if isinstance(exc, UsageError)
                else gettext("Enrollment failed.")
            )
            return enroll_page(request, who, secret, nxt, status_code=400, error=message)
        who.session.enroll_secret = None
        who.session.mfa_ok = True
        state.directory.invalidate()
        state.record(request, name, "chat.mfa.enroll", "ok")
        return render(request, "mfa_codes.html", who, codes=codes, next=nxt)

    # -- invitation and reset links ----------------------------------------------------------------
    @app.get("/_auth/link/{secret}", response_class=HTMLResponse)
    def link_form(request: Request, secret: str) -> Response:
        link = state.users.peek_link(secret) if len(secret) <= 128 else None
        if link is None:
            raise HTTPException(
                404, gettext("This link is invalid or has expired. Ask for a new one.")
            )
        session = state.sessions.create()
        response = render(request, "link.html", None, csrf=session.csrf, link=link, errors=[])
        _set_cookie(response, state, session)
        return response

    @app.post("/_auth/link/{secret}", response_class=HTMLResponse)
    async def link_set(request: Request, secret: str) -> Response:
        form = await _form(request)
        session = state.sessions.get(request.cookies.get(state.cookie_name))
        if session is None:
            raise HTTPException(
                403, gettext("Your session expired or the form is stale. Reload the page.")
            )
        _check_csrf(session, form.get("csrf_token"))
        link = state.users.peek_link(secret) if len(secret) <= 128 else None
        if link is None:
            raise HTTPException(
                404, gettext("This link is invalid or has expired. Ask for a new one.")
            )
        new = form.get("new_password", "")
        problems = check_password_policy(link.username, new)
        if new != form.get("repeat_password", ""):
            problems.insert(0, gettext("the two passwords differ"))
        if problems:
            return render(request, "link.html", None, status_code=400, csrf=session.csrf,
                          link=link, errors=problems)  # fmt: skip

        def apply() -> ChatUser:
            with state.ctx.transaction("chat-link") as tx:
                return state.users.consume_link(tx, secret, new)

        try:
            user = await run_in_threadpool(apply)
        except (LocalAIError, OSError) as exc:
            state.record(request, link.username, f"chat.link.{link.purpose}", "failed")
            message = (
                translate_known(exc.message)
                if isinstance(exc, UsageError)
                else gettext("The password could not be set.")
            )
            return render(request, "link.html", None, status_code=400, csrf=session.csrf,
                          link=link, errors=[message])  # fmt: skip
        state.directory.invalidate()
        state.sessions.destroy_user(user.username)
        state.record(request, user.username, f"chat.link.{link.purpose}", "ok")
        anon = state.sessions.create()
        response = render(request, "login.html", None, csrf=anon.csrf, next=home(), error=None,
                          username=user.username,
                          notice=gettext("Your password is set. You can log in now."))  # fmt: skip
        _set_cookie(response, state, anon)
        return response
