# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""FastAPI application of ``local-ai-chat.service`` (decisions C-2, C-3, C-7).

Routes, in every mode (Caddy sends ``/_auth/*`` here):

* ``/_auth/login`` (GET, POST), ``/_auth/logout`` (POST), ``/_auth/password`` (GET, POST:
  forced change after an admin reset, or self-service), ``/_auth/account`` (profile and
  personal API tokens), ``/_auth/healthz``, ``/_auth/static/*``;
* ``/_auth/verify``: target of Caddy ``forward_auth``. 200 with ``X-Local-AI-User``,
  ``X-Local-AI-Email``, ``X-Local-AI-Name`` when the session is valid **and** the account
  still exists, is enabled and has no pending password change; otherwise 302 to the login
  page for a browser navigation, 401 for XHR/fetch/API calls.

With ``chat.frontend == "builtin"`` the same process also serves the chat UI: ``/`` and
``/c/<id>`` (server-rendered pages), ``/api/models``, ``/api/chat`` (streamed answer as
Server-Sent Events over a ``fetch`` POST), rename/delete/export, "delete all my history".

Security controls shared with the console (:mod:`local_ai_infra.webadmin.app`): Host
allow-list, the same security headers and CSP without ``unsafe-inline``, HSTS, CSRF
synchronizer token on every state-changing request, uniform login errors, lockout per user
and per address, ``Cache-Control: no-store`` on everything but static files.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import StreamingResponse

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.i18n import N_, gettext, translate_known
from local_ai_infra.i18n import catalog as i18n
from local_ai_infra.i18n import web as i18n_web
from local_ai_infra.i18n.languages import BY_CODE as LANGUAGES_BY_CODE
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.timesync import display as timesync_display
from local_ai_infra.webadmin import shell
from local_ai_infra.webadmin import theme as themes
from local_ai_infra.webadmin.app import HSTS, SECURITY_HEADERS, client_ip
from local_ai_infra.webadmin.security import (
    LoginThrottle,
    constant_time_equal,
)
from local_ai_infra.webadmin.stores import AuditLog
from local_ai_infra.webchat import history as hist
from local_ai_infra.webchat.auth import (
    COOKIE_NAME,
    DEV_COOKIE_NAME,
    SAMESITE,
    ChatSession,
    ChatSessionManager,
    Identity,
    UserDirectory,
    header_value,
    login_url,
    resolve,
    safe_next,
    stage_url,
    wants_redirect,
)
from local_ai_infra.webchat.frontends.base import EMAIL_HEADER, NAME_HEADER, USER_HEADER
from local_ai_infra.webchat.history import History
from local_ai_infra.webchat.render import render_markdown
from local_ai_infra.webchat.upstream import ApiFrontClient, ChatTurn, UpstreamError
from local_ai_infra.webchat.users import ChatUserStore

log = logging.getLogger("local_ai.webchat")

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"

MAX_CHAT_BODY = 2 * 2**20
"""Largest ``/api/chat`` request (the question plus, without history, earlier turns)."""
MAX_STREAMS_PER_USER = 2
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
CONVERSATION_RE = re.compile(r"^[0-9a-f]{24}$")
TOKEN_LABEL_RE = re.compile(r"^[A-Za-z0-9 _.-]{1,48}$")
INVALID_LOGIN = N_("Invalid user name or password.")
"""Translated where it is shown (``gettext(INVALID_LOGIN)``)."""
PURGE_INTERVAL = 86400.0
UPSTREAM_MESSAGES = (
    N_("the chat gateway token is missing (ask an administrator)"),
    N_("the model service is unreachable"),
    N_("the model service returned an invalid model list"),
    N_("the connection to the model service was lost"),
    N_("the model service refused the request"),
    N_("model not found"),
    N_("too many requests, try again in a moment"),
)
"""Constant messages of :class:`~.upstream.UpstreamError` (``upstream.py``), shown in the
chat UI with :func:`translate_known` (a message with a detail stays English)."""


@dataclass
class ChatState:
    """Everything the application needs, injected (tests build it with fakes)."""

    ctx: AppContext
    chat: ChatSettings
    sessions: ChatSessionManager
    users: ChatUserStore
    history: History
    audit: AuditLog
    web: WebSettings | None = None
    api: ApiFrontClient | None = None
    throttle: LoginThrottle = field(default_factory=LoginThrottle)
    dev: bool = False
    allowed_hosts: tuple[str, ...] = ()
    api_base: str | None = None
    """Public ``https://<name>:<server.api_port>`` of the API front, shown with a new token."""
    purge_interval: float = PURGE_INTERVAL
    oidc: Any = None
    """:class:`~local_ai_infra.webchat.oidc.OidcProvider` (``librechat`` mode), else ``None``."""
    sso: Any = None
    """:class:`~local_ai_infra.webchat.sso.SsoService` (single sign-on relying party; its
    settings decide whether SSO is enabled), or ``None`` (tests, SSO never configured)."""
    sso_sync_check: float = 60.0
    """How often the background task looks whether a pull synchronization is due."""

    def __post_init__(self) -> None:
        self.directory = UserDirectory(self.users)
        self.streams: dict[str, int] = {}

    @property
    def builtin(self) -> bool:
        return self.chat.frontend == "builtin"

    @property
    def cookie_name(self) -> str:
        return DEV_COOKIE_NAME if self.dev else COOKIE_NAME

    def sso_settings(self) -> Any:
        """Effective :class:`~local_ai_infra.settings.chat.SsoSettings` when SSO is enabled,
        else ``None``."""
        if self.sso is None:
            return None
        settings = self.sso.settings()
        return settings if settings.enabled else None

    def home(self) -> str:
        """Where a login lands by default (the chat, or the account page)."""
        return "/" if self.builtin else "/_auth/account"

    def identity(self, request: Request) -> Identity | None:
        return resolve(
            self.sessions, self.directory, request.cookies.get(self.cookie_name), self.chat.mfa
        )

    def record(self, request: Request, actor: str | None, action: str, result: str = "ok",
               **details: Any) -> None:  # fmt: skip
        try:
            self.audit.record(
                actor=f"chat:{actor}" if actor else None,
                action=action,
                result=result,
                ip=client_ip(request),
                **details,
            )
        except OSError as exc:  # the audit trail must never take the login down
            log.warning("chat audit log not writable: %s", exc)


class AuthRequired(Exception):
    def __init__(self, stage: str | None = None) -> None:
        super().__init__("authentication required")
        self.stage = stage
        """``None``: not logged in; else the pending step (``mfa``, ``password``, ``enroll``)."""


def _state(request: Request) -> ChatState:
    state = request.app.state.chat
    if not isinstance(state, ChatState):  # pragma: no cover - wiring error
        raise TypeError("app.state.chat is not a ChatState")
    return state


def _original_uri(request: Request) -> str:
    uri = request.url.path
    if request.url.query:
        uri += "?" + request.url.query
    return uri


def require_user(request: Request) -> Identity:
    """A fully logged-in user (no pending password change)."""
    who = _state(request).identity(request)
    if who is None:
        raise AuthRequired
    if who.restricted:
        raise AuthRequired(who.stage)
    return who


async def _form(request: Request) -> dict[str, str]:
    form = await request.form()
    return {k: str(v) for k, v in form.items() if isinstance(v, str)}


def _check_csrf(session: ChatSession, sent: str | None) -> None:
    if not sent or not constant_time_equal(sent, session.csrf):
        raise HTTPException(
            403, gettext("Your session expired or the form is stale. Reload the page.")
        )


def _sse(event: str, data: Mapping[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


def context_turns(prior: list[ChatTurn], question: str) -> list[ChatTurn]:
    """Earlier turns (newest first kept) within :data:`~.history.MAX_CONTEXT_CHARS`."""
    budget = hist.MAX_CONTEXT_CHARS - len(question)
    kept: list[ChatTurn] = []
    for turn in reversed(prior):
        budget -= len(turn.content)
        if budget < 0:
            break
        kept.append(turn)
    kept.reverse()
    while kept and kept[0].role != "user":  # start the context on a question
        kept.pop(0)
    return [*kept, ChatTurn("user", question)]


@dataclass(frozen=True)
class ChatRequest:
    question: str
    model: str
    conversation_id: str | None
    history: Any = None


def parse_chat_request(raw: bytes) -> ChatRequest:
    """Validate the JSON body of ``/api/chat`` (:class:`UsageError` on any problem)."""
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise UsageError(N_("invalid request")) from exc
    if not isinstance(body, dict):
        raise UsageError(N_("invalid request"))
    question = hist.check_message(str(body.get("content", "")))
    model = str(body.get("model", ""))
    cid = body.get("conversation_id") or None
    if not MODEL_RE.match(model):
        raise UsageError(N_("choose a model"))
    if cid is not None and (not isinstance(cid, str) or not CONVERSATION_RE.match(cid)):
        raise UsageError(N_("invalid conversation id"))
    return ChatRequest(question, model, cid, body.get("history"))


def _client_history(raw: Any) -> list[ChatTurn]:
    """Earlier turns sent by the browser when the server keeps no history."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > hist.MAX_MESSAGES_PER_CONVERSATION:
        raise UsageError(N_("invalid conversation history"))
    turns: list[ChatTurn] = []
    for item in raw:
        if not isinstance(item, dict):
            raise UsageError(N_("invalid conversation history"))
        role, content = item.get("role"), item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            raise UsageError(N_("invalid conversation history"))
        turns.append(ChatTurn(str(role), content[: hist.MAX_ANSWER_CHARS]))
    return turns


def _set_cookie(response: Response, state: ChatState, session: ChatSession) -> None:
    response.set_cookie(
        state.cookie_name,
        state.sessions.cookie_value(session),
        max_age=state.chat.session_absolute_hours * 3600,
        path="/",
        secure=not state.dev,
        httponly=True,
        samesite=SAMESITE,
    )


def _clear_cookie(response: Response, state: ChatState) -> None:
    response.delete_cookie(
        state.cookie_name, path="/", secure=not state.dev, httponly=True, samesite=SAMESITE
    )


def create_app(state: ChatState) -> FastAPI:  # noqa: PLR0915 - route table
    app = FastAPI(
        title="local-ai chat",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan(state),
    )
    app.state.chat = state
    names = state.web.server_names() if state.web is not None else ()
    hosts = list(state.allowed_hosts) or [*names, "localhost", "127.0.0.1", "::1"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["md"] = render_markdown
    timesync_display.install_template_globals(templates.env, state.ctx, chat=True)
    templates.env.filters["when"] = i18n.format_datetime
    # A day of group_by_day (already in the display time zone): no time zone conversion.
    templates.env.filters["day"] = lambda day: i18n.format_datetime(day, date_only=True, tz=dt.UTC)
    i18n_web.install(templates.env, [STATIC_DIR / "chat.js"])
    themes.install(templates.env)
    app.mount("/_auth/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        """Browsers, bookmarks and OS shortcuts ask for /favicon.ico whatever the page
        declares (it answered 404); the pages also link the SVG, PNG and touch icons."""
        return Response(
            (STATIC_DIR / "favicon.ico").read_bytes(),
            media_type="image/x-icon",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if not state.dev:
            response.headers.setdefault("Strict-Transport-Security", HSTS)
        if request.url.path.startswith("/_auth/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    time_display = i18n_web.TimeDisplay(state.ctx)
    skip = ("/_auth/verify", "/_auth/healthz", "/_auth/static/")

    def request_language(request: Request) -> tuple[str, str, Any]:
        """Language (user preference, cookie, Accept-Language, default), color theme (user
        preference, cookie, system) and display time."""
        who = state.identity(request)
        preference = who.user.language if who is not None else None
        lang = i18n_web.resolve(preference, request.cookies, request.headers.get("accept-language"),
                                state.chat.default_language)  # fmt: skip
        theme = themes.resolve(who.user.theme if who is not None else None, request.cookies)
        return lang, theme, time_display.get()

    @app.middleware("http")
    async def language(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith(skip):
            return await call_next(request)
        try:
            lang, theme, (tz, display) = await run_in_threadpool(request_language, request)
        except (LocalAIError, OSError, ValueError):
            lang, theme, tz, display = state.chat.default_language, "system", dt.UTC, "server"
        token = i18n.set_language(lang)
        theme_token = themes.set_theme(theme)
        time_tokens = i18n.set_time(tz, display)
        try:
            response = await call_next(request)
        finally:
            i18n.reset_time(time_tokens)
            themes.reset(theme_token)
            i18n.reset_language(token)
        response.headers.setdefault("Content-Language", lang)
        return response

    def language_next(target: str | None) -> str:
        """Back to the page of the selector: :func:`safe_next`, plus the ``/_auth/`` pages
        (login, link, guide, account), which a login must not return to but this may."""
        if target and target.startswith("/_auth/") and not target.startswith("/_auth//"):
            rest = "/" + target[len("/_auth/") :]
            return target if safe_next(rest, "") == rest else state.home()
        return safe_next(target, state.home())

    @app.post("/_auth/language")
    async def choose_language(request: Request) -> Response:
        """Language selector (header, account page). Signed in: CSRF-checked and saved in the
        account (``""`` = automatic); anonymous: ``lang`` cookie only."""
        form = await _form(request)
        code = form.get("language", "").strip().lower()
        if code and code not in LANGUAGES_BY_CODE:
            raise HTTPException(400, gettext("Unknown language."))
        who = state.identity(request)
        if who is not None:
            _check_csrf(who.session, form.get("csrf_token"))
            name = who.user.username

            def save() -> None:
                with state.ctx.transaction("chat-set-language") as tx:
                    state.users.set_language(tx, name, code or None)

            await run_in_threadpool(save)
            state.record(request, name, "chat.language", "ok", language=code or "auto")
        elif not i18n_web.same_origin(request.headers):
            raise HTTPException(403, gettext("Cross-site request refused."))
        response = RedirectResponse(language_next(form.get("next")), status_code=303)
        if code:
            i18n_web.set_cookie(response, code, secure=not state.dev)
        else:
            response.delete_cookie(i18n_web.COOKIE, path="/", secure=not state.dev,
                                   samesite="lax")  # fmt: skip
        return response

    @app.post("/_auth/theme")
    async def choose_theme(request: Request) -> Response:
        """Theme switcher of the header: ``system``, ``light`` or ``dark``. Signed in:
        CSRF-checked and saved in the account; always kept in the ``theme`` cookie too, for
        the anonymous pages (login, invitation link, guide)."""
        form = await _form(request)
        theme = form.get("theme", "").strip().lower() or themes.SYSTEM
        if themes.check(theme) is None:
            raise HTTPException(400, gettext("Unknown theme."))
        who = state.identity(request)
        if who is not None:
            _check_csrf(who.session, form.get("csrf_token"))
            name = who.user.username

            def save() -> None:
                with state.ctx.transaction("chat-set-theme") as tx:
                    state.users.set_theme(tx, name, theme)

            await run_in_threadpool(save)
        elif not i18n_web.same_origin(request.headers):
            raise HTTPException(403, gettext("Cross-site request refused."))
        response = RedirectResponse(language_next(form.get("next")), status_code=303)
        themes.set_cookie(response, theme, secure=not state.dev)
        return response

    @app.exception_handler(AuthRequired)
    async def _auth_required(request: Request, exc: AuthRequired) -> Response:
        if request.url.path.startswith("/api/") or not wants_redirect(
            dict(request.headers), request.method
        ):
            return JSONResponse({"error": "authentication required"}, status_code=401)
        target = _original_uri(request)
        url = stage_url(exc.stage, target, state.home()) if exc.stage else login_url(target)
        return RedirectResponse(url, status_code=303)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException) -> Response:
        if request.url.path.startswith("/api/") or request.headers.get("x-requested-with"):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        return render(request, "error.html", None, status_code=exc.status_code,
                      status=exc.status_code, message=exc.detail)  # fmt: skip

    # -- rendering helpers ---------------------------------------------------------------
    def render(
        request: Request,
        name: str,
        who: Identity | None,
        /,
        status_code: int = 200,
        csrf: str = "",
        **context: Any,
    ) -> Response:
        base = {
            "who": who,
            "user": who.user if who else None,
            "csrf": who.session.csrf if who else csrf,
            "builtin": state.builtin,
            "personal_tokens": state.chat.personal_tokens,
            "mfa_policy": state.chat.mfa,
            "history_enabled": state.history.enabled,
            "sso": sso_context(state, who),
            "limits": {
                "message": hist.MAX_MESSAGE_CHARS,
                "retention": state.chat.history_retention_days,
            },
        }
        base.update(context)
        return templates.TemplateResponse(request, name, base, status_code=status_code)

    def back(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    # -- health and forward-auth ---------------------------------------------------------
    @app.get("/_auth/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "frontend": state.chat.frontend}

    @app.api_route("/_auth/verify", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
    def verify(request: Request) -> Response:
        who = state.identity(request)
        headers = {"Cache-Control": "no-store"}
        if who is not None and not who.restricted:
            user = who.user
            headers[USER_HEADER] = user.username
            headers[EMAIL_HEADER] = user.email
            headers[NAME_HEADER] = header_value(user.display_name)
            return Response(status_code=200, headers=headers)
        if wants_redirect(dict(request.headers), request.method):
            target = request.headers.get("x-forwarded-uri", "/")
            url = stage_url(who.stage, target) if who is not None else login_url(target)
            return Response(status_code=302, headers={**headers, "Location": url})
        return JSONResponse({"error": "authentication required"}, status_code=401,
                            headers=headers)  # fmt: skip

    # -- login, password, second factor, links, account, guide, OIDC ------------------------
    from local_ai_infra.webchat.account import register_account_routes
    from local_ai_infra.webchat.client_setup import register_client_setup_routes
    from local_ai_infra.webchat.guide import register_guide_routes
    from local_ai_infra.webchat.login import register_login_routes
    from local_ai_infra.webchat.sso_routes import register_sso_routes

    register_login_routes(app, state, render)
    register_sso_routes(app, state, render)
    register_account_routes(app, state, render)
    register_guide_routes(app, state, render)
    register_client_setup_routes(app, state)
    if state.oidc is not None:
        from local_ai_infra.webchat.oidc import build_oidc_router

        async def session_user(request: Request) -> str | None:
            who = state.identity(request)
            return who.user.username if who is not None and not who.restricted else None

        app.include_router(build_oidc_router(state.oidc, session_user=session_user))

    _register_shell_routes(app, state, render)
    if state.builtin:
        _register_chat_routes(app, state, render, back)
    return app


MODEL_STATUS_TTL = 30.0
"""Seconds a user's model list is reused by the status bar (one API front call per user)."""


def _register_shell_routes(app: FastAPI, state: ChatState, render: Render) -> None:
    """Web-OS shell (webadmin/shell.py): status bar and notification shade of the chat.

    Least privilege: a chat user sees the models allowed to the account and whether the
    model service answers, never host internals."""
    cache: dict[str, tuple[float, list[str], str | None]] = {}

    async def model_status(name: str) -> tuple[list[str], str | None]:
        if state.api is None:
            return [], None
        hit = cache.get(name)
        if hit is not None and hit[0] > time.monotonic():
            return hit[1], hit[2]
        models: list[str] = []
        error = None
        try:
            models = await state.api.models(name)
        except UpstreamError as exc:
            error = translate_known(exc.message)
        if len(cache) > 1000:
            cache.clear()
        cache[name] = (time.monotonic() + MODEL_STATUS_TTL, models, error)
        return models, error

    async def shell_context(who: Identity) -> dict[str, Any]:
        models, error = await model_status(who.user.username)
        notices = shell.chat_notices(mfa_policy=state.chat.mfa,
                                     mfa_enabled=who.user.mfa_enabled,
                                     model_error=error)  # fmt: skip
        model_state = None
        if state.api is not None:
            model_state = "crit" if error else ("ok" if models else "off")
        return {"notices": notices, "model": models[0] if models else "",
                "model_state": model_state}  # fmt: skip

    @app.get("/_auth/shell", response_class=HTMLResponse)
    async def shell_partial(request: Request) -> Response:
        who = state.identity(request)
        if who is None or who.restricted:
            return Response(status_code=401, headers={"Cache-Control": "no-store"})
        return render(request, "_shell.html", who, **await shell_context(who))

    @app.get("/_auth/notifications", response_class=HTMLResponse)
    async def notifications_page(request: Request) -> Response:
        who = require_user(request)
        return render(request, "notifications.html", who, **await shell_context(who))


Render = Callable[..., Response]
Back = Callable[[str], RedirectResponse]


def sso_reauth_fresh(state: ChatState, who: Identity) -> bool:
    """An SSO account re-authenticates by a recent IdP sign-in (it has no local password)."""
    settings = state.sso.settings() if state.sso is not None else None
    if settings is None or who.session.auth_time is None:
        return False
    return bool(time.time() - who.session.auth_time <= settings.reauth_max_age_seconds)


def sso_context(state: ChatState, who: Identity | None) -> dict[str, Any]:
    """What the templates need to know about SSO (never a token)."""
    settings = state.sso_settings()
    user = who.user if who is not None else None
    return {
        "enabled": settings is not None,
        "display_name": settings.display_name if settings is not None else "",
        "local_login": settings is None or settings.allow_local_login,
        "user": bool(user is not None and user.is_sso),
        "fresh": bool(
            who is not None and user is not None and user.is_sso and sso_reauth_fresh(state, who)
        ),
    }


async def reauthenticate_user(
    request: Request, state: ChatState, who: Identity, password: str
) -> bool:
    if who.user.is_sso:
        return sso_reauth_fresh(state, who)
    keys = (f"user:{who.user.username}", f"ip:{client_ip(request)}")
    if state.throttle.retry_after(*keys):
        return False
    ok = await run_in_threadpool(state.users.authenticate, who.user.username, password)
    if ok is None:
        state.throttle.failure(*keys)
        return False
    state.throttle.success(*keys)
    return True


# ---------------------------------------------------------------------------------------
# Built-in chat UI
# ---------------------------------------------------------------------------------------
def _register_chat_routes(  # noqa: PLR0915 - route table
    app: FastAPI, state: ChatState, render: Render, back: Back
) -> None:
    def api() -> ApiFrontClient:
        if state.api is None:  # pragma: no cover - wiring error
            raise HTTPException(503, gettext("the model service is not configured"))
        return state.api

    def conversation_of(who: Identity, cid: str) -> hist.Conversation:
        conv = state.history.get(who.user.username, cid) if CONVERSATION_RE.match(cid) else None
        if conv is None:
            raise HTTPException(404, gettext("No such conversation."))
        return conv

    async def page(request: Request, who: Identity, conv: hist.Conversation | None) -> Response:
        name = who.user.username
        models: list[str] = []
        model_error = None
        try:
            models = await api().models(name)
        except UpstreamError as exc:
            model_error = translate_known(exc.message)
        query = request.query_params.get("q", "")[:200]
        conversations = await run_in_threadpool(state.history.search, name, query)
        messages = await run_in_threadpool(state.history.messages, name, conv.id) if conv else []
        selected = conv.model if conv and conv.model in models else (models[0] if models else "")
        return render(request, "chat.html", who, groups=group_by_day(conversations),
                      query=query, current=conv,
                      messages=messages, models=models, selected=selected,
                      model_error=model_error)  # fmt: skip

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> Response:
        return await page(request, require_user(request), None)

    @app.get("/c/{cid}", response_class=HTMLResponse)
    async def conversation(request: Request, cid: str) -> Response:
        who = require_user(request)
        return await page(request, who, conversation_of(who, cid))

    @app.get("/api/models")
    async def models(request: Request) -> Response:
        who = require_user(request)
        try:
            return JSONResponse({"models": await api().models(who.user.username)})
        except UpstreamError as exc:
            return JSONResponse({"error": translate_known(exc.message)}, status_code=exc.status)

    @app.post("/c/{cid}/rename")
    async def rename(request: Request, cid: str) -> Response:
        who = require_user(request)
        form = await _form(request)
        _check_csrf(who.session, form.get("csrf_token"))
        conv = conversation_of(who, cid)
        state.history.rename(who.user.username, conv.id, form.get("title", ""))
        return back(f"/c/{conv.id}")

    @app.post("/c/{cid}/delete")
    async def delete(request: Request, cid: str) -> Response:
        who = require_user(request)
        form = await _form(request)
        _check_csrf(who.session, form.get("csrf_token"))
        conv = conversation_of(who, cid)
        state.history.delete(who.user.username, conv.id)
        return back("/")

    @app.post("/history/delete")
    async def delete_all(request: Request) -> Response:
        who = require_user(request)
        form = await _form(request)
        _check_csrf(who.session, form.get("csrf_token"))
        if form.get("confirm") != "yes":
            raise HTTPException(
                400, gettext("Tick the confirmation box to delete your whole history.")
            )
        count = await run_in_threadpool(state.history.delete_all, who.user.username)
        state.record(request, who.user.username, "chat.history.delete_all", "ok", count=count)
        return back("/")

    @app.get("/c/{cid}/export.{fmt}")
    def export(request: Request, cid: str, fmt: str) -> Response:
        who = require_user(request)
        conv = conversation_of(who, cid)
        messages = state.history.messages(who.user.username, conv.id)
        filename = f"conversation-{conv.id}.{fmt}"
        disposition = {"Content-Disposition": f'attachment; filename="{filename}"'}
        if fmt == "json":
            body = {"conversation": conv.to_dict(), "messages": [m.to_dict() for m in messages]}
            return Response(json.dumps(body, indent=2, ensure_ascii=False) + "\n",
                            media_type="application/json", headers=disposition)  # fmt: skip
        if fmt == "md":
            return Response(export_markdown(conv, messages),
                            media_type="text/markdown; charset=utf-8",
                            headers=disposition)  # fmt: skip
        raise HTTPException(404, gettext("Unknown export format (use .md or .json)."))

    @app.post("/api/chat")
    async def chat(request: Request) -> Response:  # noqa: PLR0915 - one streamed exchange
        who = require_user(request)
        _check_csrf(who.session, request.headers.get("x-csrf-token"))
        name = who.user.username
        raw = await request.body()
        if len(raw) > MAX_CHAT_BODY:
            raise HTTPException(413, gettext("The request is too large."))
        if state.streams.get(name, 0) >= MAX_STREAMS_PER_USER:
            raise HTTPException(
                429, gettext("You already have answers in progress. Wait or stop one.")
            )
        try:
            req = parse_chat_request(raw)
            question, model, cid = req.question, req.model, req.conversation_id
            if state.history.enabled:
                if cid is None:
                    conv = state.history.create(name, "", model)
                    created = True
                else:
                    conv = conversation_of(who, cid)
                    created = False
                prior = [
                    ChatTurn(m.role, m.content)
                    for m in state.history.messages(name, conv.id)
                    if m.content and not m.error
                ]
                state.history.add(name, conv.id, "user", question, model=model)
                conv_id, title, started = conv.id, conv.display_title, conv.created_iso
            else:
                prior = _client_history(req.history)
                created = cid is None
                conv_id = cid or secrets.token_hex(12)
                started = hist.iso_utc(time.time())
                title = gettext("Conversation of %(date)s", date=started)
        except UsageError as exc:
            raise HTTPException(400, translate_known(exc.message)) from exc
        turns = context_turns(prior, question)
        state.streams[name] = state.streams.get(name, 0) + 1

        async def events() -> AsyncIterator[bytes]:
            parts: list[str] = []
            size = 0
            error: str | None = None
            stopped = True
            try:
                yield _sse("meta", {"conversation_id": conv_id, "created": created,
                                    "title": title, "started": started,
                                    "started_text": i18n.format_datetime(started)})  # fmt: skip
                async for delta in api().stream_chat(name, model, turns):
                    parts.append(delta)
                    size += len(delta)
                    yield _sse("delta", {"text": delta})
                    if size > hist.MAX_ANSWER_CHARS:
                        error = gettext(
                            "the answer exceeded %(max)d characters", max=hist.MAX_ANSWER_CHARS
                        )
                        break
                stopped = False
            except UpstreamError as exc:
                error, stopped = translate_known(exc.message), False
            finally:
                state.streams[name] = max(0, state.streams.get(name, 1) - 1)
                text = "".join(parts)
                if text or error:
                    try:
                        state.history.add(name, conv_id, "assistant", text, model=model,
                                          stopped=stopped, error=error)  # fmt: skip
                    except (LocalAIError, OSError) as exc:
                        log.warning("history write failed: %s", exc)
            if error:
                yield _sse("error", {"message": error})
            yield _sse("done", {"html": str(render_markdown("".join(parts)))})

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )


def group_by_day(
    conversations: list[hist.Conversation],
) -> list[tuple[str, list[hist.Conversation]]]:
    """``[(YYYY-MM-DD (display time zone, last activity), [conversations...]), ...]``, newest
    first. With ``time.display: browser`` the browser regroups by its local day (``chat.js``)."""
    groups: list[tuple[str, list[hist.Conversation]]] = []
    zone = i18n.get_timezone()
    for conv in conversations:
        when = i18n.to_datetime(conv.updated_iso)
        day = when.astimezone(zone).date().isoformat() if when else conv.updated_iso[:10]
        if groups and groups[-1][0] == day:
            groups[-1][1].append(conv)
        else:
            groups.append((day, [conv]))
    return groups


def export_markdown(conv: hist.Conversation, messages: list[hist.Message]) -> str:
    """The conversation as a Markdown document (labels in the current language, times in
    ISO 8601 UTC)."""
    lines = [
        f"# {conv.display_title}",
        "",
        "- " + gettext("Started: %(when)s", when=conv.created_iso),
        "- " + gettext("Last activity: %(when)s", when=conv.updated_iso),
        "- " + gettext("Exported: %(when)s", when=hist.iso_utc(time.time())),
    ]
    if conv.model:
        lines.append("- " + gettext("Model: %(model)s", model=conv.model))
    lines.append("")
    for message in messages:
        when = hist.iso_utc(message.created)
        if message.role == "user":
            heading = gettext("You, %(when)s", when=when)
        else:
            model = message.model or gettext("model")
            heading = gettext("Assistant (%(model)s), %(when)s", model=model, when=when)
        lines += [f"## {heading}", "", message.content, ""]
        if message.stopped:
            lines += ["*(" + gettext("stopped") + ")*", ""]
        if message.error:
            lines += ["*(" + gettext("error: %(error)s", error=message.error) + ")*", ""]
    return "\n".join(lines)


def _lifespan(state: ChatState) -> Callable[[FastAPI], Any]:
    async def maintenance() -> None:
        while True:
            try:
                days = state.chat.history_retention_days
                count = await run_in_threadpool(state.history.purge, days)
                if count:
                    log.info("history retention: %d conversation(s) deleted", count)
                if not state.history.enabled:
                    count = await run_in_threadpool(state.history.purge_all)
                    if count:
                        log.info("chat.history is false: %d conversation(s) deleted", count)
            except (LocalAIError, OSError) as exc:
                log.warning("history maintenance failed: %s", exc)
            except Exception as exc:  # noqa: BLE001 - keep the loop alive (e.g. sqlite errors)
                log.warning("history maintenance failed: %s", exc)
            await asyncio.sleep(state.purge_interval)

    async def sso_sync() -> None:
        from local_ai_infra.webchat.sso_sync import sync_due, sync_in_service

        while True:
            try:
                if sync_due(state):
                    await run_in_threadpool(sync_in_service, state)
            except Exception as exc:  # noqa: BLE001 - keep the loop alive; reported in the file
                log.warning("SSO pull synchronization failed: %s", type(exc).__name__)
            await asyncio.sleep(state.sso_sync_check)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # Every mode: the login history shares the database and its retention.
        tasks = [asyncio.create_task(maintenance())]
        if state.sso is not None:
            tasks.append(asyncio.create_task(sso_sync()))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            if state.api is not None:
                await state.api.aclose()

    return lifespan
