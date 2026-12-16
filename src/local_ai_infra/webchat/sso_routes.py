"""Routes of the single sign-on relying party (``/_auth/sso/*``, routed by Caddy like every
``/_auth/*`` path, without forward-auth).

* ``GET /_auth/sso/start?next=...[&reauth=1]``: new pending login (``state``, ``nonce``, PKCE
  verifier) bound to the browser by the pre-login cookie ``__Host-lai_sso``
  (``SameSite=Lax``: it must come back with the IdP's top-level redirect, which the
  ``Strict`` session cookie does not), then 303 to the IdP's authorization endpoint.
* ``GET /_auth/sso/callback``: single-use ``state`` + cookie check, code exchange, ID token
  validation, mapping, JIT provisioning / linking, session (rotated id). Answers a small page
  that moves on with ``<meta http-equiv="refresh">``: the navigation then starts on the chat
  origin, so the ``SameSite=Strict`` session cookie is sent with it (a 303 chained to the
  IdP's cross-site redirect would not carry it).
* ``POST /_auth/sso/backchannel-logout``: OpenID Connect Back-Channel Logout 1.0 (server to
  server, no cookie, no CSRF token: the signed logout token is the authentication).
* ``GET /_auth/sso/logout?h=...``: RP-initiated logout redirect to the IdP's
  ``end_session_endpoint`` (one-time handle; the ID token never leaves the server except in
  this redirect's ``id_token_hint``).

Failures are throttled per source address (``LoginThrottle``), audited with a short reason
(never a code or a token) and shown to the user as a generic message.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n import N_, gettext, ngettext, translate_known
from local_ai_infra.webadmin.app import client_ip
from local_ai_infra.webchat.auth import Identity, safe_next, stage_url
from local_ai_infra.webchat.sso import (
    LOGIN_PATH,
    MappedIdentity,
    PendingLogin,
    SsoError,
    map_identity,
    safe_reason,
    skip_local_mfa,
)
from local_ai_infra.webchat.users import SsoConflictError, SsoUpsert, mfa_needed

if TYPE_CHECKING:
    from local_ai_infra.settings.chat import SsoSettings
    from local_ai_infra.webchat.app import ChatState
    from local_ai_infra.webchat.auth import ChatSession

Render = Callable[..., Response]
BINDING_COOKIE = "__Host-lai_sso"
DEV_BINDING_COOKIE = "lai_sso"
MAX_LOGOUT_TOKEN = 16384
CONFLICT_MESSAGES = {
    "email-local": N_(
        "An account with your e-mail address already exists on this server. Ask an "
        "administrator to link it to your single sign-on identity."
    ),
    "email-sso": N_(
        "Your e-mail address is already used by another single sign-on identity. Contact "
        "your administrator."
    ),
    "email-change": N_(
        "Your new e-mail address is already used by another account. Contact your administrator."
    ),
    "disabled": N_("Your account is disabled on this server. Contact your administrator."),
    "username": N_("No user name could be assigned to your account. Contact your administrator."),
}
"""Translated where they are shown (:func:`translate_known`)."""
SSO_MESSAGES = (
    N_("Single sign-on failed."),
    N_("The identity provider CA file is unreadable."),
    N_("The identity provider answered unexpectedly."),
    N_("The identity provider configuration is invalid."),
    N_("The identity provider configuration does not match its issuer."),
    N_("The identity provider configuration is incomplete."),
    N_("The identity provider does not support PKCE."),
    N_("The identity provider is unreachable. Try again later."),
    N_("The identity provider answered with an error."),
    N_("The identity provider keys are invalid."),
    N_("Single sign-on is not fully configured (client secret)."),
    N_("Please sign in again at the identity provider."),
    N_("Your identity provider account has no e-mail address."),
    N_("Your e-mail address is not accepted here."),
    N_("Your e-mail address is not verified at the identity provider."),
    N_("Your account is not allowed to use this chat. Ask your administrator for access."),
    N_("Your identity provider did not confirm a second factor."),
)
"""User-facing messages of :mod:`~.sso` (``SsoError.message``, ``MappedIdentity.message``),
shown with :func:`translate_known`; keep in sync with that module."""


def binding_cookie_name(state: ChatState) -> str:
    return DEV_BINDING_COOKIE if state.dev else BINDING_COOKIE


def public_base(state: ChatState, settings: SsoSettings, request: Request) -> str:
    """Public chat URL ending with ``/`` (redirect URIs registered at the IdP)."""
    if settings.base_url:
        return settings.base_url.rstrip("/") + "/"
    if state.web is not None:
        return state.chat.public_url(state.web.server_names()[0])
    return f"{request.url.scheme}://{request.url.netloc}/"


def redirect_uri(state: ChatState, settings: SsoSettings, request: Request) -> str:
    return public_base(state, settings, request) + "_auth/sso/callback"


def logout_page(
    state: ChatState, render: Render, request: Request, session: ChatSession
) -> Response | None:
    """After a local logout of an SSO session: the page that continues to the IdP's
    end-session endpoint (``None`` when RP-initiated logout does not apply)."""
    settings = state.sso_settings()
    if settings is None or session.sso_external_id is None or not settings.logout.rp_initiated:
        return None
    handle = state.sso.logout_handles.put(session.id_token)
    return render(
        request,
        "sso_redirect.html",
        None,
        title=gettext("Signed out"),
        message=gettext("Signing you out of %(provider)s too...", provider=settings.display_name),
        target=f"/_auth/sso/logout?h={quote(handle, safe='')}",
    )


def register_sso_routes(app: FastAPI, state: ChatState, render: Render) -> None:  # noqa: PLR0915
    def settings_or_404() -> SsoSettings:
        settings: SsoSettings | None = state.sso_settings()
        if settings is None:
            raise HTTPException(404, gettext("Single sign-on is not enabled on this server."))
        return settings

    def set_binding(response: Response, value: str, settings: SsoSettings) -> None:
        response.set_cookie(
            binding_cookie_name(state),
            value,
            max_age=settings.login_timeout_seconds,
            path="/",
            secure=not state.dev,
            httponly=True,
            samesite="lax",
        )

    def clear_binding(response: Response) -> None:
        response.delete_cookie(
            binding_cookie_name(state),
            path="/",
            secure=not state.dev,
            httponly=True,
            samesite="lax",
        )

    def fail(
        request: Request,
        reason: str,
        message: str,
        status: int,
        *,
        actor: str | None = None,
        retry: int = 0,
        count: bool = True,
        **details: Any,
    ) -> Response:
        from local_ai_infra.webchat.app import _set_cookie  # noqa: PLC0415 - cycle

        if count:
            state.throttle.failure(f"sso-ip:{client_ip(request)}")
        state.record(request, actor, "chat.sso.login", "failed", reason=reason, **details)
        anon = state.sessions.create()
        response = render(
            request,
            "login.html",
            None,
            status_code=status,
            csrf=anon.csrf,
            next=state.home(),
            error=translate_known(message),
        )
        if retry:
            response.headers["Retry-After"] = str(retry)
        _set_cookie(response, state, anon)
        clear_binding(response)
        return response

    # -- start -----------------------------------------------------------------------------------
    @app.get("/_auth/sso/start")
    async def sso_start(
        request: Request, next: str | None = None, reauth: str | None = None
    ) -> Response:
        settings = settings_or_404()
        nxt = safe_next(next, state.home())
        rp = state.sso.rp()
        binding = request.cookies.get(binding_cookie_name(state)) or ""
        if not 32 <= len(binding) <= 64:
            binding = secrets.token_urlsafe(32)
        pending = state.sso.pending.start(binding, nxt, reauth=reauth == "1")
        try:
            url = await run_in_threadpool(
                rp.authorization_url,
                redirect_uri=redirect_uri(state, settings, request),
                state=pending.state,
                nonce=pending.nonce,
                verifier=pending.verifier,
                reauth=pending.reauth,
            )
        except SsoError as exc:
            return fail(request, exc.reason, exc.message, 502, count=False)
        response = RedirectResponse(url, status_code=303)
        set_binding(response, binding, settings)
        return response

    # -- callback --------------------------------------------------------------------------------
    def complete(pending: PendingLogin, code: str, uri: str) -> tuple[MappedIdentity, str]:
        """Code exchange and validation (worker thread: blocking HTTP)."""
        rp = state.sso.rp()
        settings = rp.settings
        tokens = rp.exchange_code(code, redirect_uri=uri, verifier=pending.verifier)
        claims = rp.validate_id_token(
            tokens.id_token,
            nonce=pending.nonce,
            access_token=tokens.access_token,
            auth_after=pending.created if pending.reauth else None,
        )
        if settings.userinfo and tokens.access_token:
            extra = rp.userinfo(tokens.access_token, str(claims["sub"]))
            claims = {**extra, **claims}
        return map_identity(settings, claims), tokens.id_token

    def provision(identity: MappedIdentity, settings: SsoSettings) -> SsoUpsert:
        with state.ctx.transaction("chat-sso-login") as tx:
            return state.users.sso_upsert(
                tx,
                identity.profile(),
                link_by_email=settings.link_existing_by_email and identity.email_verified,
            )

    @app.get("/_auth/sso/callback")
    async def sso_callback(request: Request) -> Response:
        from local_ai_infra.webchat.app import _set_cookie  # noqa: PLC0415 - cycle

        settings = settings_or_404()
        query = request.query_params
        wait = state.throttle.retry_after(f"sso-ip:{client_ip(request)}")
        if wait:
            return fail(
                request,
                "throttled",
                ngettext(
                    "Too many failed sign-ins. Try again in %(num)d second.",
                    "Too many failed sign-ins. Try again in %(num)d seconds.",
                    wait,
                ),
                429,
                retry=wait,
                count=False,
            )
        pending = state.sso.pending.take(
            query.get("state", ""), request.cookies.get(binding_cookie_name(state))
        )
        if pending is None:
            return fail(
                request,
                "state-invalid",
                gettext("Your sign-in expired or was already used. Please start again."),
                400,
            )
        if query.get("error"):
            reason = "idp-" + safe_reason(query.get("error", ""), 40)
            return fail(request, reason, gettext("The identity provider did not sign you in."), 403)
        code = query.get("code", "")
        if not code or len(code) > 4096:
            return fail(
                request, "no-code", gettext("The identity provider answered unexpectedly."), 400
            )
        uri = redirect_uri(state, settings, request)
        try:
            identity, id_token = await run_in_threadpool(complete, pending, code, uri)
        except SsoError as exc:
            status = 502 if exc.reason.endswith("-unreachable") else 401
            return fail(request, exc.reason, exc.message, status)
        audit: dict[str, Any] = {"issuer": identity.issuer, "subject": identity.subject[:255]}
        if identity.refused:
            return fail(
                request,
                identity.refused,
                identity.message,
                403,
                **audit,
                email=identity.email or None,
            )
        try:
            result = await run_in_threadpool(provision, identity, settings)
        except SsoConflictError as exc:
            return fail(
                request,
                exc.reason,
                CONFLICT_MESSAGES.get(exc.reason, exc.message),
                403,
                **audit,
                email=identity.email,
            )
        except (LocalAIError, OSError) as exc:
            detail = exc.message if isinstance(exc, LocalAIError) else type(exc).__name__
            return fail(
                request,
                "provisioning-failed",
                gettext("Your account could not be prepared. Contact your administrator."),
                500,
                **audit,
                error=detail,
            )
        state.throttle.success(f"sso-ip:{client_ip(request)}")
        state.directory.invalidate()
        user = result.user
        delegated = skip_local_mfa(settings, identity)
        old = state.sessions.get(request.cookies.get(state.cookie_name))
        session = state.sessions.login_user(old, user, mfa_ok=delegated)
        session.sso_external_id = user.external_id
        session.sso_sid = identity.sid
        session.auth_time = identity.auth_time or time.time()
        if settings.logout.rp_initiated:
            session.id_token = id_token
        who = Identity(session, user, mfa_needed(user, state.directory.groups(), state.chat.mfa))
        result_text = "ok" if not who.restricted else f"sso ok, {who.stage} pending"
        state.record(
            request,
            user.username,
            "chat.sso.login",
            result_text,
            **audit,
            provisioning=result.action,
            groups=user.groups,
            missing_groups=result.missing_groups or None,
            reenabled=result.reenabled or None,
            mfa="idp" if identity.mfa_asserted else ("trusted" if delegated else "local"),
        )
        try:
            state.history.record_login(
                user.username,
                ip=client_ip(request),
                user_agent=request.headers.get("user-agent"),
                mfa=identity.mfa_asserted,
                result=f"{result_text} (single sign-on)",
            )
        except Exception:  # noqa: BLE001 - the login history never blocks a login
            state.record(request, user.username, "chat.login_history", "failed")
        target = stage_url(who.stage, pending.next, state.home())
        response = render(
            request,
            "sso_redirect.html",
            None,
            title=gettext("Signed in"),
            message=gettext("You are signed in. Continuing..."),
            target=target,
        )
        _set_cookie(response, state, session)
        clear_binding(response)
        return response

    # -- back-channel logout ---------------------------------------------------------------------
    @app.post("/_auth/sso/backchannel-logout")
    async def sso_backchannel(request: Request) -> Response:
        settings = settings_or_404()
        headers = {"Cache-Control": "no-store"}
        if not settings.logout.backchannel:
            raise HTTPException(404, gettext("Back-channel logout is disabled."))
        raw = await request.body()
        if len(raw) > MAX_LOGOUT_TOKEN:
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers=headers)
        form = await request.form()
        token = form.get("logout_token")
        if not isinstance(token, str) or not token:
            state.record(
                request, None, "chat.sso.backchannel_logout", "failed", reason="no-logout-token"
            )
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers=headers)
        rp = state.sso.rp()
        try:
            claims = await run_in_threadpool(rp.validate_logout_token, token)
        except SsoError as exc:
            state.record(request, None, "chat.sso.backchannel_logout", "failed", reason=exc.reason)
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers=headers)
        exp = claims.get("exp")
        until = float(exp) if isinstance(exp, int | float) else time.time() + 3600
        if not state.sso.replay.first_use(f"{claims['iss']}#{claims['jti']}", until):
            state.record(
                request, None, "chat.sso.backchannel_logout", "failed", reason="replayed-jti"
            )
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers=headers)
        sub = claims.get("sub") if isinstance(claims.get("sub"), str) else None
        sid = claims.get("sid") if isinstance(claims.get("sid"), str) else None
        ended = state.sessions.destroy_sso(settings.issuer, subject=sub, sid=sid)
        state.record(
            request,
            None,
            "chat.sso.backchannel_logout",
            "ok",
            subject=(sub or "")[:255] or None,
            sid_present=sid is not None,
            sessions_ended=ended,
        )
        return Response(status_code=200, headers=headers)

    # -- RP-initiated logout ---------------------------------------------------------------------
    @app.get("/_auth/sso/logout")
    async def sso_logout(request: Request, h: str = "") -> Response:
        settings = state.sso_settings()
        if settings is None:
            return RedirectResponse(LOGIN_PATH, status_code=303)
        found, id_token = state.sso.logout_handles.take(h)
        if not found:
            return RedirectResponse(LOGIN_PATH, status_code=303)
        rp = state.sso.rp()
        post_logout = public_base(state, settings, request) + LOGIN_PATH.lstrip("/")
        url = await run_in_threadpool(rp.end_session_url, id_token, post_logout)
        state.record(request, None, "chat.sso.rp_logout", "ok" if url else "no-endpoint")
        return RedirectResponse(url or LOGIN_PATH, status_code=303)
