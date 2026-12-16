# ruff: noqa: PLC0415 - lazy imports keep optional dependencies and peer subsystems out of import time
"""FastAPI application of the web administration console.

Layout: server-rendered Jinja2 pages + htmx partials under ``/admin``, a JSON API under
``/admin/api`` (same authentication: session cookie + CSRF header, or an admin bearer
token), static assets under ``/admin/static``. The app binds loopback; Caddy terminates TLS.

Security controls (docs/administration/web-console.md §Security):
Host allowlist, CSP without ``unsafe-inline``, HSTS, frame denial, server-side sessions
(``__Host-`` cookie, Secure, HttpOnly, SameSite=Strict, idle 30 min / absolute 12 h),
CSRF synchronizer token on every state-changing request, login throttling with
exponential lockout, audit log of every admin action, confirmation step for every
mutating action (works without JavaScript).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shlex
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.middleware.trustedhost import TrustedHostMiddleware

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.i18n import LANGUAGE_NAMES, gettext, translate_known
from local_ai_infra.i18n import catalog as i18n
from local_ai_infra.i18n import web as i18n_web
from local_ai_infra.i18n.languages import BY_CODE as LANGUAGES_BY_CODE
from local_ai_infra.i18n.languages import SOURCE_LANGUAGE
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.updates import store as updates_store
from local_ai_infra.webadmin import (
    ai,
    cert_view,
    certrenew,
    clients_view,
    gpu_view,
    inventory,
    navigation,
    operations,
    security_view,
    shell,
    ui,
)
from local_ai_infra.webadmin import theme as themes
from local_ai_infra.webadmin.inventory import (
    InventoryCache,
    InventoryRefresher,
    InventoryScheduler,
)
from local_ai_infra.webadmin.jobs import JobHandle, JobManager
from local_ai_infra.webadmin.security import (
    LoginThrottle,
    Session,
    SessionManager,
    check_password_policy,
    constant_time_equal,
)
from local_ai_infra.webadmin.services import RUNTIME_ACTIONS, Services, ServiceUnavailable
from local_ai_infra.webadmin.stores import AdminStore, AuditLog, TokenStore

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "manifest-src 'self'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": (
        "accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
        "microphone=(), payment=(), usb=(), interest-cohort=()"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
HSTS = "max-age=31536000"

NAV = navigation.SIDEBAR
"""Grouped sidebar; pages register their entries with ``navigation.register_nav``."""


@dataclass
class WebState:
    """Everything the application needs, injected (tests build it with fakes)."""

    ctx: AppContext
    settings: WebSettings
    services: Services
    sessions: SessionManager
    admins: AdminStore
    tokens: TokenStore
    audit: AuditLog
    jobs: JobManager
    throttle: LoginThrottle = field(default_factory=LoginThrottle)
    dev: bool = False
    allowed_hosts: tuple[str, ...] = ()
    sampler_interval: float = 10.0
    history_size: int = 90
    health_timeout: float = 180.0
    health_interval: float = 3.0
    history: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=90))
    scheduler_enabled: bool = True
    inventory_cache: InventoryCache | None = None
    certs: cert_view.CertPort | None = None
    _stop: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        if self.inventory_cache is None:
            self.inventory_cache = InventoryCache(self.ctx.paths.state / "inventory.json")
        self.refresher = InventoryRefresher(self.services.system, self.inventory_cache, self.jobs)
        self.scheduler = InventoryScheduler(self.refresher, self.settings.inventory_refresh_minutes)

    @property
    def inventory(self) -> InventoryCache:
        if self.inventory_cache is None:  # pragma: no cover - set in __post_init__
            raise RuntimeError("inventory cache not initialized")
        return self.inventory_cache

    @property
    def cookie_name(self) -> str:
        # __Host- requires Secure + Path=/ + no Domain; plain HTTP dev mode cannot use it.
        return "lai_session" if self.dev else "__Host-lai_session"

    @property
    def cookie_secure(self) -> bool:
        return not self.dev

    def latest_snapshot(self, max_age: float | None = None) -> dict[str, Any]:
        limit = max(self.sampler_interval, 5.0) if max_age is None else max_age
        if self.history and time.time() - float(self.history[-1].get("time", 0)) < limit:
            return self.history[-1]
        snap = self.services.metrics.snapshot()
        self.history.append(snap)
        return snap

    def sample_forever(self) -> None:
        while not self._stop.wait(self.sampler_interval):
            try:
                self.history.append(self.services.metrics.snapshot())
            except (LocalAIError, OSError) as exc:
                self.ctx.console.warn(f"metrics sampler: {exc}")


@dataclass
class Principal:
    user: str
    via: str  # "session" | "token"
    session: Session | None = None
    token_id: str | None = None


class LoginRequired(Exception):
    pass


def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "-"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and peer in ("127.0.0.1", "::1"):
        # Caddy replaces client-sent X-Forwarded-For (no trusted_proxies configured).
        return forwarded.split(",")[-1].strip()[:64]
    return peer


def _safe_next(target: str | None) -> str:
    if not target:
        return "/admin/"
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or not parts.path.startswith("/admin"):
        return "/admin/"
    return target


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith("/admin/api/")


def _state(request: Request) -> WebState:
    state = request.app.state.web
    if not isinstance(state, WebState):  # pragma: no cover - wiring error
        raise TypeError("app.state.web is not a WebState")
    return state


def _session_of(request: Request) -> Session | None:
    state = _state(request)
    return state.sessions.get(request.cookies.get(state.cookie_name))


def require_admin(request: Request) -> Principal:
    """Session cookie, or (JSON API only) an admin-scope bearer token."""
    state = _state(request)
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and _wants_json(request):
        record = state.tokens.match(auth[7:].strip(), "admin")
        if record is None:
            state.audit.record(
                actor=None, action="api.auth", result="denied", ip=client_ip(request)
            )
            raise LoginRequired
        return Principal(user=f"token:{record.client}", via="token", token_id=record.id)
    session = _session_of(request)
    if session is None or session.user is None:
        raise LoginRequired
    if session.user not in state.admins.load():
        state.sessions.destroy(session)
        raise LoginRequired
    return Principal(user=session.user, via="session", session=session)


AdminDep = Annotated[Principal, Depends(require_admin)]


async def require_csrf(request: Request, principal: AdminDep) -> Principal:
    """Synchronizer token: ``X-CSRF-Token`` header (htmx, API) or ``csrf_token`` form field."""
    if principal.via == "token":
        return principal
    if principal.session is None:  # pragma: no cover - require_admin guarantees it
        raise HTTPException(403, "no session")
    sent = request.headers.get("x-csrf-token")
    if sent is None and "form" in request.headers.get("content-type", ""):
        sent = str((await request.form()).get("csrf_token") or "")
    if not sent or not constant_time_equal(sent, principal.session.csrf):
        _state(request).audit.record(
            actor=principal.user,
            action="csrf",
            result="denied",
            target=request.url.path,
            ip=client_ip(request),
        )
        raise HTTPException(403, gettext("Invalid or missing CSRF token."))
    return principal


CsrfDep = Annotated[Principal, Depends(require_csrf)]


def create_app(state: WebState) -> FastAPI:  # noqa: PLR0915 - route table
    app = FastAPI(
        title="local-ai admin console",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan(state),
    )
    app.state.web = state
    from local_ai_infra.webadmin import admin_mfa

    hosts = list(state.allowed_hosts) or [*state.settings.server_names(), "localhost", "127.0.0.1"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters.update(ui.FILTERS)
    templates.env.globals["sparkline"] = lambda *a, **k: Markup(ui.sparkline(*a, **k))  # noqa: S704 - built from numbers, escaped label
    templates.env.globals["ratio"] = ui.ratio
    i18n_web.install(templates.env, [STATIC_DIR / "js" / "admin.js", STATIC_DIR / "js" / "ai.js"])
    themes.install(templates.env)
    templates.env.globals["runtime_dot"] = shell.runtime_dot
    app.mount("/admin/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        """Browsers, bookmarks and OS shortcuts ask for /favicon.ico whatever the page
        declares (it answered 404); the pages also link the SVG, PNG and touch icons."""
        return Response(
            (STATIC_DIR / "img" / "favicon.ico").read_bytes(),
            media_type="image/x-icon",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    # -- middleware ---------------------------------------------------------------------
    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if not state.dev:
            response.headers.setdefault("Strict-Transport-Security", HSTS)
        if request.url.path.startswith("/admin/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    time_display = i18n_web.TimeDisplay(state.ctx)

    def request_language(request: Request) -> tuple[str, str, Any]:
        """Language (admin preference, cookie, Accept-Language, default), color theme (admin
        preference, cookie, system) and display time."""
        session = _session_of(request)
        name = (session.user or session.mfa_user) if session is not None else None
        admin = state.admins.load().get(name) if name else None
        preference = admin.language if admin is not None else None
        lang = i18n_web.resolve(preference, request.cookies, request.headers.get("accept-language"),
                                state.settings.default_language)  # fmt: skip
        theme = themes.resolve(admin.theme if admin is not None else None, request.cookies)
        return lang, theme, time_display.get()

    @app.middleware("http")
    async def language(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith("/admin/static/") or request.url.path == "/admin/healthz":
            return await call_next(request)
        try:
            lang, theme, (tz, display) = await run_in_threadpool(request_language, request)
        except (LocalAIError, OSError, ValueError):
            lang, theme, tz, display = state.settings.default_language, "system", dt.UTC, "server"
        if request.url.path.startswith("/admin/api/"):
            lang = SOURCE_LANGUAGE  # the JSON API (machine clients) stays English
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

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, _exc: LoginRequired) -> Response:
        if _wants_json(request):
            return JSONResponse(
                {"error": "authentication required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if request.headers.get("hx-request"):
            return Response(status_code=204, headers={"HX-Redirect": "/admin/login"})
        target = quote(request.url.path, safe="/")
        return RedirectResponse(f"/admin/login?next={target}", status_code=303)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException) -> Response:
        if _wants_json(request) or request.headers.get("hx-request"):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        return templates.TemplateResponse(
            request,
            "error.html",
            {"status": exc.status_code, "message": exc.detail, "user": None, "nav": ()},
            status_code=exc.status_code,
        )

    def session_of(request: Request) -> Session | None:
        return _session_of(request)

    # -- rendering helpers -------------------------------------------------------------
    def render(
        request: Request,
        template_name: str,
        principal: Principal | None,
        /,
        status_code: int = 200,
        **context: Any,
    ) -> Response:
        session = principal.session if principal else None
        flashes = list(session.flash) if session else []
        if session:
            session.flash.clear()
        grafana = (
            "/grafana/" if state.settings.grafana_url and state.settings.grafana_proxy else None
        )
        base = {
            "user": principal.user if principal else None,
            "csrf": session.csrf if session else "",
            "nav": NAV,
            "flashes": flashes,
            "grafana": grafana,
            "dev": state.dev,
            "web": state.settings,
            "cert_banner": cert_view.banner(state.certs.peek())
            if state.certs is not None and principal is not None
            else None,
            "updates_banner": updates_banner(state.ctx) if principal is not None else None,
        }
        base.update(context)
        return templates.TemplateResponse(request, template_name, base, status_code=status_code)

    def flash(principal: Principal, kind: str, message: str) -> None:
        if principal.session is not None:
            principal.session.flash.append((kind, message))

    def back(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    def attempt(fn: Callable[[], Any]) -> tuple[Any, str | None]:
        try:
            return fn(), None
        except ServiceUnavailable as exc:
            return None, exc.message  # shown after the "Unavailable:" lead-in of the pages
        except LocalAIError as exc:
            return None, exc.message + (f" ({exc.hint})" if exc.hint else "")

    def audit(
        request: Request, principal: Principal, action: str, result: str = "ok", **details: Any
    ) -> None:
        state.audit.record(
            actor=principal.user, action=action, result=result, ip=client_ip(request), **details
        )

    async def form_of(request: Request) -> dict[str, str]:
        form = await request.form()
        return {k: str(v) for k, v in form.items() if isinstance(v, str)}

    def confirm_page(
        request: Request,
        principal: Principal,
        form: Mapping[str, str],
        *,
        title: str,
        message: str,
        danger: bool = False,
        detail: str | None = None,
    ) -> Response | None:
        """Return a confirmation page unless the form carries ``confirmed=1``."""
        if form.get("confirmed") == "1":
            return None
        hidden = {k: v for k, v in form.items() if k not in ("csrf_token", "confirmed")}
        return render(
            request,
            "confirm.html",
            principal,
            title=title,
            message=message,
            danger=danger,
            detail=detail,
            action=request.url.path,
            hidden=hidden,
            cancel=_safe_next(urlsplit(request.headers.get("referer") or "").path),
        )

    def submit_job(
        request: Request,
        principal: Principal,
        kind: str,
        title: str,
        work: Callable[[JobHandle], None],
        **details: Any,
    ) -> str:
        ip = client_ip(request)

        def wrapped(job: JobHandle) -> None:
            try:
                work(job)
            except BaseException as exc:
                state.audit.record(
                    actor=principal.user,
                    action=f"job.{kind}",
                    result="failed",
                    ip=ip,
                    job=job.id,
                    error=str(exc),
                    **details,
                )
                raise
            state.audit.record(
                actor=principal.user,
                action=f"job.{kind}",
                result="succeeded",
                ip=ip,
                job=job.id,
                **details,
            )

        job = state.jobs.submit(kind, title, principal.user, wrapped)
        audit(request, principal, f"job.{kind}", "submitted", job=job.id, **details)
        return job.id

    # -- public routes -------------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/admin/", status_code=302)

    @app.get("/admin", include_in_schema=False)
    def admin_root() -> RedirectResponse:
        return RedirectResponse("/admin/", status_code=302)

    @app.get("/admin/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/admin/language")
    async def choose_language(request: Request) -> Response:
        """Language selector of the header (no JavaScript needed). Signed in: CSRF-checked,
        saved in the admin's account (``""`` = automatic); anonymous: ``lang`` cookie only."""
        form = await form_of(request)
        code = form.get("language", "").strip().lower()
        if code and code not in LANGUAGES_BY_CODE:
            raise HTTPException(400, gettext("Unknown language."))
        session = _session_of(request)
        user = session.user if session is not None else None
        if session is not None and user is not None and user in state.admins.load():
            if not constant_time_equal(form.get("csrf_token", ""), session.csrf):
                raise HTTPException(403, gettext("Invalid or missing CSRF token."))

            def save() -> None:
                with state.ctx.transaction("web-set-language") as tx:
                    state.admins.set_language(tx, user, code or None)

            _, err = await run_in_threadpool(attempt, save)
            state.audit.record(actor=user, action="admin.language",
                               result="failed" if err else "ok", ip=client_ip(request),
                               language=code or "auto")  # fmt: skip
            if err:
                session.flash.append(("error", err))
        elif not i18n_web.same_origin(request.headers):
            raise HTTPException(403, gettext("Cross-site request refused."))
        response = RedirectResponse(_safe_next(form.get("next")), status_code=303)
        if code:
            i18n_web.set_cookie(response, code, secure=state.cookie_secure)
        else:
            response.delete_cookie(i18n_web.COOKIE, path="/", secure=state.cookie_secure,
                                   samesite="lax")  # fmt: skip
        return response

    @app.post("/admin/theme")
    async def choose_theme(request: Request) -> Response:
        """Theme switcher of the header (no JavaScript needed): ``system``, ``light`` or
        ``dark``. Signed in: CSRF-checked and saved in the admin's account; always kept in the
        ``theme`` cookie too, for the login page."""
        form = await form_of(request)
        theme = form.get("theme", "").strip().lower() or themes.SYSTEM
        if themes.check(theme) is None:
            raise HTTPException(400, gettext("Unknown theme."))
        session = _session_of(request)
        user = session.user if session is not None else None
        if session is not None and user is not None and user in state.admins.load():
            if not constant_time_equal(form.get("csrf_token", ""), session.csrf):
                raise HTTPException(403, gettext("Invalid or missing CSRF token."))

            def save() -> None:
                with state.ctx.transaction("web-set-theme") as tx:
                    state.admins.set_theme(tx, user, theme)

            _, err = await run_in_threadpool(attempt, save)
            if err:
                session.flash.append(("error", err))
        elif not i18n_web.same_origin(request.headers):
            raise HTTPException(403, gettext("Cross-site request refused."))
        response = RedirectResponse(_safe_next(form.get("next")), status_code=303)
        themes.set_cookie(response, theme, secure=state.cookie_secure)
        return response

    @app.get("/admin/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str | None = None) -> Response:
        session = session_of(request)
        if session is not None and session.user:
            return back(_safe_next(next))
        session = session or state.sessions.create()
        response = templates.TemplateResponse(
            request,
            "login.html",
            {
                "csrf": session.csrf,
                "next": _safe_next(next),
                "error": None,
                "user": None,
                "nav": (),
                "setup_needed": not state.admins.exists(),
                "dev": state.dev,
            },
        )
        _set_cookie(response, state, state.sessions.cookie_value(session))
        return response

    @app.post("/admin/login", response_class=HTMLResponse)
    async def login(request: Request) -> Response:
        form = await form_of(request)
        session = session_of(request)
        username = form.get("username", "").strip().lower()[:64]
        password = form.get("password", "")
        nxt = _safe_next(form.get("next"))
        ip = client_ip(request)

        def fail(message: str, status: int, *, retry: int = 0) -> Response:
            fresh = session or state.sessions.create()
            response = templates.TemplateResponse(
                request,
                "login.html",
                {
                    "csrf": fresh.csrf,
                    "next": nxt,
                    "error": message,
                    "user": None,
                    "nav": (),
                    "setup_needed": False,
                    "dev": state.dev,
                },
                status_code=status,
            )
            if retry:
                response.headers["Retry-After"] = str(retry)
            _set_cookie(response, state, state.sessions.cookie_value(fresh))
            return response

        if session is None or not constant_time_equal(form.get("csrf_token", ""), session.csrf):
            state.audit.record(actor=username or None, action="login", result="csrf", ip=ip)
            return fail(gettext("Your login form expired. Please try again."), 403)
        keys = (f"user:{username}", f"ip:{ip}")
        wait = state.throttle.retry_after(*keys)
        if wait:
            state.audit.record(actor=username, action="login", result="locked", ip=ip)
            return fail(
                gettext(
                    "Too many failed attempts. Try again in %(seconds)s seconds.", seconds=wait
                ),
                429,
                retry=wait,
            )
        ok = await run_in_threadpool(state.admins.authenticate, username, password)
        if not ok:
            locked = state.throttle.failure(*keys)
            state.audit.record(actor=username, action="login", result="failed", ip=ip)
            if locked:
                return fail(
                    gettext(
                        "Too many failed attempts. Try again in %(seconds)s seconds.",
                        seconds=locked,
                    ),
                    429,
                    retry=locked,
                )
            return fail(gettext("Invalid user name or password."), 401)
        state.throttle.success(*keys)
        if admin_mfa.second_factor_needed(state, username):
            pending = admin_mfa.begin(state, session, username, nxt)
            state.audit.record(actor=username, action="login", result="mfa-pending", ip=ip)
            response = back("/admin/login/mfa")
            _set_cookie(response, state, state.sessions.cookie_value(pending))
            return response
        new = state.sessions.login(session, username)
        state.audit.record(actor=username, action="login", result="ok", ip=ip)
        response = back(nxt)
        _set_cookie(response, state, state.sessions.cookie_value(new))
        return response

    @app.post("/admin/logout")
    async def logout(request: Request, p: CsrfDep) -> Response:
        if p.session is not None:
            state.sessions.destroy(p.session)
        audit(request, p, "logout")
        response = back("/admin/login")
        response.delete_cookie(
            state.cookie_name,
            path="/",
            secure=state.cookie_secure,
            httponly=True,
            samesite="strict",
        )
        return response

    # -- dashboard -----------------------------------------------------------------------
    def dashboard_data() -> dict[str, Any]:
        snap, snap_err = attempt(state.latest_snapshot)
        runtimes, rt_err = attempt(state.services.runtimes.list)
        history = list(state.history)
        gpu_hist: dict[int, list[float | None]] = {}
        for s in history:
            for g in s.get("gpus", []):
                gpu_hist.setdefault(int(g.get("index", 0)), []).append(g.get("util"))
        return {
            "snap": snap or {},
            "snap_error": snap_err,
            "runtimes": runtimes or [],
            "runtimes_error": rt_err,
            "cpu_hist": [s.get("cpu", {}).get("percent") for s in history],
            "mem_hist": [s.get("memory", {}).get("percent") for s in history],
            "gpu_hist": gpu_hist,
            "inventory_changes": state.inventory.recent_changes(),
            "security": security_summary(),
            "certs": cert_summary(),
        }

    # -- web-OS shell: notification shade and status bar (webadmin/shell.py) -------------
    def shell_data() -> dict[str, Any]:
        snap, _ = attempt(state.latest_snapshot)
        runtimes, _ = attempt(state.services.runtimes.list)
        security = security_summary()
        pending, _ = attempt(lambda: updates_store.read_json(updates_store.pending_file(
            state.ctx.paths)))  # fmt: skip
        banners = [
            cert_view.banner(state.certs.peek()) if state.certs is not None else None,
            updates_banner(state.ctx),
        ]
        jobs = [j.to_dict(with_lines=False) for j in state.jobs.list()]
        notices = shell.admin_notices(snapshot=snap, security=security, banners=banners,
                                      pending=pending, jobs=jobs)  # fmt: skip
        return {
            "notices": notices,
            "snap": snap or {},
            "runtimes": runtimes or [],
            "served": shell.served_model(runtimes or []),
            "gpu": shell.gpu_summary(snap),
            "alerts": len((snap or {}).get("alerts") or []),
            "security": security,
        }

    @app.get("/admin/partials/shell", response_class=HTMLResponse)
    def shell_partial(request: Request, p: AdminDep) -> Response:
        return render(request, "_shell.html", p, **shell_data())

    @app.get("/admin/notifications", response_class=HTMLResponse)
    def notifications_page(request: Request, p: AdminDep) -> Response:
        return render(request, "notifications.html", p, page="notifications", **shell_data())

    @app.get("/admin/", response_class=HTMLResponse)
    def dashboard(request: Request, p: AdminDep) -> Response:
        return render(request, "dashboard.html", p, page="dashboard", **dashboard_data())

    @app.get("/admin/partials/dashboard", response_class=HTMLResponse)
    def dashboard_live(request: Request, p: AdminDep) -> Response:
        return render(request, "_dashboard_live.html", p, **dashboard_data())

    # -- inventory and live values ---------------------------------------------------------
    def inventory_context(job_id: str | None = None) -> dict[str, Any]:
        record = state.inventory.load()
        inv = record.get("inventory") or {}
        job = state.jobs.get(job_id) if job_id else None
        return {
            "record": record,
            "inv": inv,
            "age": inventory.age_text(state.inventory.age(record)) if record else None,
            "sections": inventory.SECTIONS,
            "accel_groups": inventory.accelerators_by_kind(inv),
            "summary": inventory.summary(record, gettext),
            "readiness": record.get("readiness") or {},
            "changes": record.get("changes") or [],
            "recent_changes": state.inventory.recent_changes(record),
            "job": job.to_dict() if job is not None and job.active else None,
            "refresh_minutes": state.settings.inventory_refresh_minutes,
        }

    @app.get("/admin/inventory", response_class=HTMLResponse)
    def inventory_page(request: Request, p: AdminDep, job: str | None = None) -> Response:
        return render(
            request,
            "inventory.html",
            p,
            page="inventory",
            **inventory_context(job),
            live_default=state.settings.live_refresh_seconds,
            **live_data(),
        )

    @app.post("/admin/inventory/refresh")
    async def inventory_refresh(request: Request, p: CsrfDep) -> Response:
        job = state.refresher.refresh(p.user)
        audit(request, p, "inventory.refresh", job=job.id)
        return back(f"/admin/inventory?job={job.id}")

    @app.get("/admin/partials/inventory-job/{job_id}", response_class=HTMLResponse)
    def inventory_job(request: Request, job_id: str, p: AdminDep) -> Response:
        job = state.jobs.get(job_id)
        if job is None or not job.active:
            # Finished (or unknown): ask htmx to reload the page with the new inventory.
            return Response(status_code=200, headers={"HX-Redirect": "/admin/inventory"})
        return render(request, "_inventory_job.html", p, job=job.to_dict())

    @app.get("/admin/inventory/download.json")
    def inventory_json(request: Request, p: AdminDep) -> Response:
        record = state.inventory.load()
        audit(request, p, "inventory.download", format="json")
        return Response(
            json.dumps(record, indent=2, sort_keys=True, default=str),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="inventory.json"'},
        )

    @app.get("/admin/inventory/download.md")
    def inventory_markdown(request: Request, p: AdminDep) -> Response:
        record = state.inventory.load()
        audit(request, p, "inventory.download", format="markdown")
        return Response(
            inventory.markdown_report(record),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="inventory.md"'},
        )

    def live_data() -> dict[str, Any]:
        snap, err = attempt(lambda: state.latest_snapshot(max_age=1.5))
        return {"live": snap or {}, "live_error": err}

    @app.get("/admin/partials/live", response_class=HTMLResponse)
    def live_partial(request: Request, p: AdminDep) -> Response:
        return render(request, "_live.html", p, **live_data())

    # -- models ----------------------------------------------------------------------------
    @app.get("/admin/models", response_class=HTMLResponse)
    def models_page(request: Request, p: AdminDep, q: str = "") -> Response:
        installed, inst_err = attempt(state.services.models.installed)
        catalog, cat_err = attempt(lambda: state.services.models.catalog(q[:100]))
        runtimes, _ = attempt(state.services.runtimes.list)
        updates, _ = attempt(lambda: model_updates(request))
        return render(
            request,
            "models.html",
            p,
            page="models",
            installed=installed or [],
            installed_error=inst_err,
            installed_ids={x.get("id") for x in installed or []},
            catalog=catalog or [],
            catalog_error=cat_err,
            q=q[:100],
            default_model=state.ctx.settings.clients.default_model,
            runtimes=runtimes or [],
            model_updates=updates or {},
        )

    @app.get("/admin/partials/catalog", response_class=HTMLResponse)
    def catalog_partial(request: Request, p: AdminDep, q: str = "") -> Response:
        catalog, cat_err = attempt(lambda: state.services.models.catalog(q[:100]))
        installed, _ = attempt(state.services.models.installed)
        return render(
            request,
            "_catalog.html",
            p,
            catalog=catalog or [],
            catalog_error=cat_err,
            q=q[:100],
            installed_ids={x.get("id") for x in installed or []},
        )

    def model_updates(request: Request) -> dict[str, dict[str, Any]]:
        """Installed model -> its update (latest candidate, changelog) from the last check of
        the component updates (cached; no network). Empty when the port is unavailable."""
        from local_ai_infra.webadmin.component_updates_view import item_view

        port = getattr(request.app.state, "components_port", None)
        if port is None:
            return {}
        out = {}
        for status in port.statuses():
            if status.kind == "models" and status.latest is not None:
                out[status.component.split(":", 1)[-1]] = item_view(status)
        return out

    def refresh_catalog_and_updates(job: JobHandle) -> None:
        """ "Refresh catalog": catalog facts from the hubs, then the update check of the
        installed models (new revisions, changelogs) shown on the Models page."""
        state.services.models.refresh_catalog(job)
        port = getattr(app.state, "components_port", None)
        if port is None:
            return
        from local_ai_infra.components import updates as component_updates

        ids = [s.component for s in port.statuses() if s.kind == "models"]
        if not ids:
            return
        job.log(f"checking {len(ids)} installed model(s) for updates")
        items = component_updates.check(state.ctx, force=True, ids=ids, log=job.log)
        found = [c for c, st in items.items() if st.latest is not None]
        job.log(
            f"{len(found)} model update(s) available" if found else "installed models up to date"
        )

    def model_job(kind: str, model_id: str) -> tuple[str, Callable[[JobHandle], None]]:
        models = state.services.models
        work: dict[str, tuple[str, Callable[[JobHandle], None]]] = {
            "install": (f"Install {model_id}", lambda j: models.install(model_id, j)),
            "remove": (f"Remove {model_id}", lambda j: models.remove(model_id, j)),
            "verify": (f"Verify {model_id}", lambda j: models.verify(model_id, j)),
        }
        return work[kind]

    @app.post("/admin/models/{kind}")
    async def model_action(request: Request, kind: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        model_id = form.get("model_id", "").strip()
        if kind not in ("install", "remove", "verify", "default", "refresh") or (
            kind != "refresh" and not model_id
        ):
            raise HTTPException(400, gettext("Invalid model action."))
        if kind == "refresh":
            jid = submit_job(
                request,
                p,
                "catalog-refresh",
                "Refresh catalog",
                refresh_catalog_and_updates,
            )
            return back(f"/admin/jobs/{jid}")
        messages = {
            "install": (
                gettext("Install model"),
                gettext("Download and install %(model)s?", model=model_id),
                False,
            ),
            "remove": (
                gettext("Remove model"),
                gettext("Remove %(model)s and its files from the store?", model=model_id),
                True,
            ),
            "verify": (
                gettext("Verify checksums"),
                gettext("Re-hash every file of %(model)s?", model=model_id),
                False,
            ),
            "default": (
                gettext("Set default model"),
                gettext("Make %(model)s the default model for clients?", model=model_id),
                False,
            ),
        }
        title, message, danger = messages[kind]
        confirm = confirm_page(request, p, form, title=title, message=message, danger=danger)
        if confirm is not None:
            return confirm
        if kind == "default":

            def apply_default() -> str:
                with state.ctx.transaction("web-default-model") as tx:
                    change = operations.ConfigEditor(state.ctx).set_default_model(tx, model_id)
                return change.diff

            _diff, err = await run_in_threadpool(attempt, apply_default)
            audit(
                request, p, "model.default", "failed" if err else "ok", target=model_id, error=err
            )
            flash(
                p,
                "error" if err else "ok",
                err or gettext("Default model set to %(model)s.", model=model_id),
            )
            return back("/admin/models")
        job_title, work = model_job(kind, model_id)
        jid = submit_job(request, p, f"model-{kind}", job_title, work, model=model_id)
        return back(f"/admin/jobs/{jid}")

    # -- runtimes ------------------------------------------------------------------------
    @app.get("/admin/runtimes", response_class=HTMLResponse)
    def runtimes_page(request: Request, p: AdminDep) -> Response:
        runtimes, err = attempt(state.services.runtimes.list)
        installed, _ = attempt(state.services.models.installed)
        return render(
            request,
            "runtimes.html",
            p,
            page="runtimes",
            runtimes=runtimes or [],
            error=err,
            installed=installed or [],
        )

    @app.post("/admin/runtimes/{name}/action")
    async def runtime_action(request: Request, name: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        action = form.get("action", "")
        if action not in RUNTIME_ACTIONS:
            raise HTTPException(400, gettext("Invalid action."))
        titles = {
            "start": gettext("Start %(runtime)s", runtime=name),
            "restart": gettext("Restart %(runtime)s", runtime=name),
            "stop": gettext("Stop %(runtime)s", runtime=name),
        }
        messages = {
            "start": gettext(
                "Start the %(runtime)s runtime? Requests in flight may fail.", runtime=name
            ),
            "restart": gettext(
                "Restart the %(runtime)s runtime? Requests in flight may fail.", runtime=name
            ),
            "stop": gettext(
                "Stop the %(runtime)s runtime? Requests in flight may fail.", runtime=name
            ),
        }
        confirm = confirm_page(
            request,
            p,
            form,
            title=titles.get(action, f"{action} {name}"),
            message=messages.get(action, ""),
            danger=action != "start",
        )
        if confirm is not None:
            return confirm

        def run() -> str:
            with state.ctx.transaction(f"web-runtime-{action}") as tx:
                outcome = state.services.runtimes.action(tx, name, action)
            return outcome

        result, err = await run_in_threadpool(attempt, run)
        audit(request, p, f"runtime.{action}", "failed" if err else "ok", target=name, error=err)
        flash(p, "error" if err else "ok", err or f"{name}: {result}")
        return back("/admin/runtimes")

    @app.post("/admin/runtimes/{name}/switch")
    async def runtime_switch(request: Request, name: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        model_id = form.get("model_id", "").strip()
        if not model_id:
            raise HTTPException(400, gettext("Choose a model."))
        current = await run_in_threadpool(
            attempt, lambda: state.services.runtimes.served_model(name)
        )
        confirm = confirm_page(
            request,
            p,
            form,
            title=gettext("Switch model"),
            message=gettext(
                "Switch %(runtime)s from %(current)s to %(model)s? The runtime restarts; if it "
                "is not healthy afterwards the previous model is restored.",
                runtime=name,
                current=current[0] or gettext("(none)"),
                model=model_id,
            ),
            danger=True,
        )
        if confirm is not None:
            return confirm
        jid = submit_job(
            request,
            p,
            "model-switch",
            f"Switch {name} to {model_id}",
            _switch_work(state, name, model_id),
            runtime=name,
            model=model_id,
        )
        return back(f"/admin/jobs/{jid}")

    @app.get("/admin/runtimes/{name}/logs", response_class=HTMLResponse)
    def runtime_logs(request: Request, name: str, p: AdminDep, lines: int = 200) -> Response:
        data, err = attempt(lambda: state.services.runtimes.logs(name, max(10, min(lines, 2000))))
        template = "_lines.html" if request.headers.get("hx-request") else "runtime_logs.html"
        return render(request, template, p, page="runtimes", name=name, lines=data or [], error=err)

    @app.get("/admin/runtimes/{name}/config", response_class=HTMLResponse)
    def runtime_config(request: Request, name: str, p: AdminDep) -> Response:
        editor = operations.ConfigEditor(state.ctx)
        if name not in operations.RUNTIME_FIELDS:
            raise HTTPException(404, gettext("Unknown runtime."))
        values, err = attempt(lambda: editor.current_values(name))
        return render(
            request,
            "runtime_config.html",
            p,
            page="runtimes",
            name=name,
            fields=operations.RUNTIME_FIELDS[name][1],
            values=values or {},
            error=err,
            path=editor.path,
        )

    @app.post("/admin/runtimes/{name}/config", response_class=HTMLResponse)
    async def runtime_config_save(request: Request, name: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        editor = operations.ConfigEditor(state.ctx)
        if name not in operations.RUNTIME_FIELDS:
            raise HTTPException(404, gettext("Unknown runtime."))
        change, err = await run_in_threadpool(attempt, lambda: editor.propose_runtime(name, form))
        if err or change is None:
            flash(p, "error", gettext("Invalid configuration: %(error)s", error=err))
            audit(request, p, "runtime.config", "invalid", target=name, error=err)
            return back(f"/admin/runtimes/{name}/config")
        if not change.changed:
            flash(p, "info", gettext("No change."))
            return back(f"/admin/runtimes/{name}/config")
        confirm = confirm_page(
            request,
            p,
            form,
            title=gettext("Apply %(runtime)s configuration", runtime=name),
            message=gettext(
                "Review the change below. A backup is kept and the change is journaled; "
                "restart the runtime to apply it."
            ),
            detail=change.diff,
        )
        if confirm is not None:
            return confirm

        def apply() -> bool:
            with state.ctx.transaction(f"web-config-{name}") as tx:
                outcome = editor.apply(tx, change)
            return outcome

        _, err = await run_in_threadpool(attempt, apply)
        audit(
            request,
            p,
            "runtime.config",
            "failed" if err else "ok",
            target=name,
            diff=change.diff if not err else None,
            error=err,
        )
        flash(
            p,
            "error" if err else "ok",
            err
            or gettext(
                "%(runtime)s configuration saved. Restart the runtime to apply it.", runtime=name
            ),
        )
        return back("/admin/runtimes")

    # -- GPU / usage -----------------------------------------------------------------------
    @app.get("/admin/gpu", response_class=HTMLResponse)
    def gpu_page(request: Request, p: AdminDep) -> Response:
        snap, err = attempt(state.latest_snapshot)
        procs, perr = attempt(state.services.metrics.gpu_processes)
        runtimes, _ = attempt(state.services.runtimes.list)
        served = {r["name"]: r.get("served_model") for r in runtimes or []}
        for proc in procs or []:
            if not proc.get("model") and proc.get("runtime"):
                proc["model"] = served.get(proc["runtime"])
        # No telemetry (no working driver): list the GPUs of the inventory (PCI) and why.
        pci = (
            [] if (snap or {}).get("gpus") else gpu_view.pci_gpus(state.ctx, state.inventory.load())
        )
        return render(
            request,
            "gpu.html",
            p,
            page="gpu",
            snap=snap or {},
            error=err,
            procs=procs or [],
            procs_error=perr,
            pci_gpus=pci,
        )

    @app.get("/admin/usage", response_class=HTMLResponse)
    def usage_page(request: Request, p: AdminDep) -> Response:
        usage, err = attempt(state.services.usage.usage)
        snap, _ = attempt(state.latest_snapshot)
        return render(
            request,
            "usage.html",
            p,
            page="usage",
            usage=usage or {},
            error=err,
            probes=(snap or {}).get("probes", []),
        )

    # -- clients / tokens ----------------------------------------------------------------
    def served_models() -> list[str]:
        runtimes, _ = attempt(state.services.runtimes.list)
        installed, _ = attempt(state.services.models.installed)
        names = [str(r["served_model"]) for r in runtimes or [] if r.get("served_model")]
        names += [str(m.get("alias") or m["id"]) for m in installed or []]
        default = state.ctx.settings.clients.default_model
        ordered = ([default] if default else []) + names
        return list(dict.fromkeys(ordered))

    def endpoints() -> clients_view.ClientEndpoints:
        return clients_view.client_endpoints(state.ctx, state.settings, served_models())

    def clients_port() -> clients_view.ClientsPort:
        port = state.services.clients
        if port is None:
            raise ServiceUnavailable("clients module not available")
        return port

    @app.get("/admin/clients", response_class=HTMLResponse)
    def clients_page(request: Request, p: AdminDep) -> Response:
        tokens, err = attempt(state.tokens.load)
        rows, clients_err = attempt(lambda: clients_port().list())
        groups = [
            (label, [r for r in rows or [] if r["category"] == key])
            for key, label in clients_view.CATEGORIES
        ]
        return render(
            request,
            "clients.html",
            p,
            page="clients",
            tokens=[t.public() for t in tokens or []],
            error=err,
            ep=endpoints(),
            groups=[g for g in groups if g[1]],
            clients_error=clients_err,
            apis=clients_view.APIS,
            level_of=clients_view.level_of,
        )

    def client_context(name: str, model: str | None, token_path: str | None) -> dict[str, Any]:
        ep = endpoints()
        chosen = model if model in ep.models else (ep.models[0] if ep.models else "local-model")
        detail = clients_port().detail(name, ep.base, chosen)
        return {
            "client": detail,
            "ep": ep,
            "model": chosen,
            "apis": clients_view.APIS,
            "level_of": clients_view.level_of,
            "md": clients_view.safe_markdown,
            "token_path": token_path or DEFAULT_WORKSTATION_TOKEN,
        }

    @app.get("/admin/clients/{name}", response_class=HTMLResponse)
    def client_page(
        request: Request,
        name: str,
        p: AdminDep,
        model: str | None = None,
        token_path: str | None = None,
    ) -> Response:
        try:
            context = client_context(name, model, _clean_token_path(token_path))
        except UsageError as exc:
            raise HTTPException(404, exc.message) from exc
        except ServiceUnavailable as exc:
            raise HTTPException(503, exc.message) from exc
        return render(
            request, "client_detail.html", p, page="clients", secret=None, record=None, **context
        )

    @app.post("/admin/clients/{name}/token", response_class=HTMLResponse)
    async def client_token(request: Request, name: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        suffix = form.get("label", "").strip()[:40]
        label = f"{name} {suffix}".strip()
        try:
            context = client_context(
                name, form.get("model"), _clean_token_path(form.get("token_path"))
            )
        except (UsageError, ServiceUnavailable) as exc:
            raise HTTPException(404, exc.message) from exc
        if not context["client"]["supported"]:
            raise HTTPException(400, gettext("This client cannot use the local server."))

        def create() -> tuple[Any, str]:
            with state.ctx.transaction("web-token-create") as tx:
                outcome = state.tokens.create(tx, label, "inference", p.user)
            return outcome

        created, err = await run_in_threadpool(attempt, create)
        if err or created is None:
            audit(request, p, "token.create", "failed", target=label, error=err)
            flash(p, "error", err or gettext("Token creation failed."))
            return back(f"/admin/clients/{name}")
        record, secret = created
        audit(request, p, "token.create", target=record.id, client=label, token_scope="inference")  # noqa: S106
        return render(
            request,
            "client_detail.html",
            p,
            page="clients",
            secret=secret,
            record=record.public(),
            **context,
        )

    def client_file(name: str, index: str, model: str | None, token_path: str) -> dict[str, Any]:
        ep = endpoints()
        chosen = model if model in ep.models else (ep.models[0] if ep.models else "local-model")
        files = clients_port().files(name, ep.base, chosen, token_path)
        item = next((f for f in files if str(f["index"]) == index), None)
        if item is None:
            raise HTTPException(404, gettext("No such generated file."))
        return item

    def download(item: Mapping[str, Any], content: str) -> Response:
        filename = re.sub(r"[^A-Za-z0-9._-]", "_", str(item["name"])) or "file"
        return Response(
            content,
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Install-Path": str(item.get("target", "")),
                "X-File-Mode": str(item.get("mode", "600")),
            },
        )

    @app.get("/admin/clients/{name}/files/{index}")
    def client_file_reference(  # noqa: PLR0917 - FastAPI route parameters
        request: Request,
        name: str,
        index: str,
        p: AdminDep,
        model: str | None = None,
        token_path: str | None = None,
    ) -> Response:
        path = _clean_token_path(token_path) or DEFAULT_WORKSTATION_TOKEN
        try:
            item = client_file(name, index, model, path)
        except (UsageError, ServiceUnavailable) as exc:
            raise HTTPException(404, exc.message) from exc
        audit(request, p, "client.download", target=name, file=item["relpath"], embed=False)
        return download(item, item["content"])

    @app.post("/admin/clients/{name}/files/{index}")
    async def client_file_embedded(request: Request, name: str, index: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        if form.get("embed") != "1":
            raise HTTPException(
                400, gettext("Tick 'embed the token in the file' to embed a token.")
            )
        secret = form.get("token", "")
        record = state.tokens.match(secret, "inference") if secret else None
        if record is None or not (record.client == name or record.client.startswith(name + " ")):
            audit(request, p, "client.download", "denied", target=name, embed=True)
            raise HTTPException(403, gettext("The token is not an active token of this client."))
        path = _clean_token_path(form.get("token_path")) or DEFAULT_WORKSTATION_TOKEN
        if index == "token":
            item: dict[str, Any] = {
                "name": "token",
                "relpath": path,
                "target": path,
                "mode": "600",
                "content": secret + "\n",
            }
            content = item["content"]
        else:
            try:
                item = client_file(name, index, form.get("model"), path)
            except (UsageError, ServiceUnavailable) as exc:
                raise HTTPException(404, exc.message) from exc
            content = embed_token(item["content"], path, secret)
        audit(
            request,
            p,
            "client.download",
            target=name,
            file=item["relpath"],
            embed=True,
            token_id=record.id,
        )
        return download(item, content)

    @app.post("/admin/clients/{name}/check")
    async def client_check(request: Request, name: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        ep = endpoints()
        model = (
            form.get("model")
            if form.get("model") in ep.models
            else (ep.models[0] if ep.models else "")
        )
        if not model:
            raise HTTPException(
                400, gettext("No model is served: install and serve a model first.")
            )
        port = clients_port()

        def work(job: JobHandle) -> None:
            # A short-lived token so the probe exercises the real authentication path.
            with state.ctx.transaction("web-probe-token") as tx:
                record, secret = state.tokens.create(
                    tx, f"probe {name} {job.id[:6]}", "inference", p.user
                )
            try:
                port.check_backend(name, ep.probe_url, secret, model, job, verify=ep.probe_verify)
            finally:
                with state.ctx.transaction("web-probe-token-revoke") as tx:
                    state.tokens.revoke(tx, record.id)
                job.log("temporary probe token revoked")

        jid = submit_job(
            request,
            p,
            "client-check",
            f"Backend compatibility for {name}",
            work,
            client=name,
            model=model,
        )
        return back(f"/admin/jobs/{jid}")

    @app.post("/admin/clients/tokens", response_class=HTMLResponse)
    async def token_create(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        client = form.get("client", "").strip()
        scope = form.get("scope", "inference")

        def create() -> tuple[Any, str]:
            with state.ctx.transaction("web-token-create") as tx:
                outcome = state.tokens.create(tx, client, scope, p.user)
            return outcome

        created, err = await run_in_threadpool(attempt, create)
        if err or created is None:
            audit(request, p, "token.create", "failed", target=client, error=err)
            flash(p, "error", err or gettext("Token creation failed."))
            return back("/admin/clients")
        record, secret = created
        audit(request, p, "token.create", target=record.id, client=client, token_scope=scope)
        return render(
            request,
            "token_created.html",
            p,
            page="clients",
            record=record.public(),
            secret=secret,
            ep=endpoints(),
        )

    @app.post("/admin/clients/tokens/{token_id}/revoke")
    async def token_revoke(request: Request, token_id: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        confirm = confirm_page(
            request,
            p,
            form,
            title=gettext("Revoke token"),
            message=gettext("Revoke token %(id)s? Clients using it stop working.", id=token_id),
            danger=True,
        )
        if confirm is not None:
            return confirm

        def revoke() -> Any:
            with state.ctx.transaction("web-token-revoke") as tx:
                outcome = state.tokens.revoke(tx, token_id)
            return outcome

        _, err = await run_in_threadpool(attempt, revoke)
        audit(request, p, "token.revoke", "failed" if err else "ok", target=token_id, error=err)
        flash(p, "error" if err else "ok", err or gettext("Token %(id)s revoked.", id=token_id))
        return back("/admin/clients")

    # -- security: CVE scan, AI model checks, SBOM -------------------------------------------
    def security_port() -> security_view.SecurityPort:
        port = state.services.security
        if port is None:
            raise ServiceUnavailable("security module not available")
        return port

    def security_summary() -> dict[str, Any] | None:
        latest, err = attempt(lambda: security_port().latest())
        if err:
            return {"error": err}
        return security_view.overview(latest or {}, time.time())

    @app.get("/admin/security", response_class=HTMLResponse)
    def security_page(
        request: Request,
        p: AdminDep,
        tab: str = "overview",
        severity: str | None = None,
        component: str | None = None,
    ) -> Response:
        tabs = ("overview", "findings", "models", "sbom", "suppressions")
        tab = tab if tab in tabs else "overview"
        latest, err = attempt(lambda: security_port().latest())
        view = security_view.overview(latest or {}, time.time())
        sboms, sbom_err = attempt(lambda: security_port().list_sboms())
        supp, supp_err = attempt(lambda: security_port().suppressions())
        return render(
            request,
            "security.html",
            p,
            page="security",
            tab=tab,
            tabs=tabs,
            sec=view,
            error=err,
            findings=security_view.filter_findings(view["findings"], severity, component),
            unconfirmed=view["unconfirmed"],
            severity=severity or "",
            component=component or "",
            severities=security_view.SEVERITIES,
            sboms=sboms or [],
            sbom_error=sbom_err,
            suppressions=supp or [],
            suppressions_error=supp_err,
            sbom_formats=security_view.SBOM_FORMATS,
            models_note=security_view.MODELS_NOTE,
            today=time.strftime("%Y-%m-%d", time.gmtime()),
        )

    def scan_work(offline: bool) -> Callable[[JobHandle], None]:
        port = security_port()

        def work(job: JobHandle) -> None:
            port.scan(job, offline=offline)

        return work

    def sbom_work(fmt: str, include_os: bool) -> Callable[[JobHandle], None]:
        if fmt not in security_view.SBOM_FORMATS:
            raise HTTPException(400, "format: cyclonedx or spdx")
        port = security_port()

        def work(job: JobHandle) -> None:
            port.generate_sbom(job, fmt=fmt, include_os=include_os)

        return work

    @app.post("/admin/security/scan")
    async def security_scan(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        offline = form.get("offline") == "1"
        jid = submit_job(
            request, p, "security-scan", "Vulnerability scan", scan_work(offline), offline=offline
        )
        return back(f"/admin/jobs/{jid}")

    @app.post("/admin/security/sbom")
    async def security_sbom(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        fmt = form.get("format", "cyclonedx")
        include_os = form.get("include_os") == "1"
        jid = submit_job(
            request,
            p,
            "sbom-generate",
            f"Generate SBOM ({fmt})",
            sbom_work(fmt, include_os),
            format=fmt,
            include_os=include_os,
        )
        return back(f"/admin/jobs/{jid}")

    def sbom_download(request: Request, p: Principal, sbom: str) -> Response:
        try:
            row = security_port().find_sbom(sbom)
        except UsageError as exc:
            raise HTTPException(404, exc.message) from exc
        except ServiceUnavailable as exc:
            raise HTTPException(503, exc.message) from exc
        path = Path(row["path"])
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise HTTPException(404, gettext("SBOM file missing on the server.")) from exc
        audit(
            request, p, "sbom.download", target=sbom, format=row["format"], sha256=row.get("sha256")
        )
        filename = re.sub(r"[^A-Za-z0-9._-]", "_", row["name"]) or "sbom.json"
        return Response(
            data,
            media_type=security_view.SBOM_MEDIA_TYPES[row["format"]],
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/admin/security/sbom/{sbom}/download")
    def security_sbom_download(request: Request, sbom: str, p: AdminDep) -> Response:
        return sbom_download(request, p, sbom)

    @app.post("/admin/security/sbom/{sbom}/delete")
    async def security_sbom_delete(request: Request, sbom: str, p: CsrfDep) -> Response:
        form = await form_of(request)
        confirm = confirm_page(
            request,
            p,
            form,
            title=gettext("Delete SBOM"),
            message=gettext("Delete the SBOM %(sbom)s from the server?", sbom=sbom),
            danger=True,
        )
        if confirm is not None:
            return confirm

        def delete() -> Any:
            with state.ctx.transaction("web-sbom-delete") as tx:
                outcome = security_port().delete_sbom(tx, sbom)
            return outcome

        _, err = await run_in_threadpool(attempt, delete)
        audit(request, p, "sbom.delete", "failed" if err else "ok", target=sbom, error=err)
        flash(p, "error" if err else "ok", err or gettext("SBOM %(sbom)s deleted.", sbom=sbom))
        return back("/admin/security?tab=sbom")

    @app.post("/admin/security/suppressions")
    async def security_suppress(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        try:
            values = security_view.validate_suppression(form, dt.datetime.now(dt.UTC).date())
        except UsageError as exc:
            flash(p, "error", translate_known(exc.message))
            return back("/admin/security?tab=suppressions")
        confirm = confirm_page(
            request,
            p,
            form,
            title=gettext("Suppress a vulnerability"),
            message=gettext(
                "Suppress %(vuln)s for %(component)s until %(expires)s? It disappears from the "
                "totals until then.",
                vuln=values["vuln_id"],
                component=values["component"],
                expires=values["expires"],
            ),
            danger=True,
        )
        if confirm is not None:
            return confirm

        def add() -> None:
            with state.ctx.transaction("web-security-suppress") as tx:
                security_port().add_suppression(tx, actor=p.user, **values)

        _, err = await run_in_threadpool(attempt, add)
        audit(
            request,
            p,
            "security.suppress",
            "failed" if err else "ok",
            target=values["vuln_id"],
            component=values["component"],
            expires=values["expires"],
            justification=values["justification"],
            error=err,
        )
        flash(
            p,
            "error" if err else "ok",
            err or gettext("%(vuln)s suppressed.", vuln=values["vuln_id"]),
        )
        return back("/admin/security?tab=suppressions")

    # -- jobs ----------------------------------------------------------------------------
    @app.get("/admin/jobs", response_class=HTMLResponse)
    def jobs_page(request: Request, p: AdminDep) -> Response:
        return render(
            request,
            "jobs.html",
            p,
            page="jobs",
            jobs=[j.to_dict(with_lines=False) for j in state.jobs.list()],
        )

    @app.get("/admin/jobs/{job_id}", response_class=HTMLResponse)
    def job_page(request: Request, job_id: str, p: AdminDep) -> Response:
        job = state.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, gettext("Unknown job."))
        template = "_job_status.html" if request.headers.get("hx-request") else "job.html"
        return render(request, template, p, page="jobs", job=job.to_dict())

    @app.post("/admin/jobs/{job_id}/cancel")
    async def job_cancel(request: Request, job_id: str, p: CsrfDep) -> Response:
        ok = state.jobs.cancel(job_id)
        audit(request, p, "job.cancel", "ok" if ok else "noop", target=job_id)
        flash(
            p,
            "ok" if ok else "info",
            gettext("Cancellation requested.") if ok else gettext("Job is not running."),
        )
        return back(f"/admin/jobs/{job_id}")

    # -- system ----------------------------------------------------------------------------
    @app.get("/admin/system", response_class=HTMLResponse)
    def system_page(request: Request, p: AdminDep) -> Response:
        logs, log_err = attempt(state.services.logs.list_logs)
        journal, j_err = attempt(state.services.logs.journal)
        return render(
            request,
            "system.html",
            p,
            page="system",
            logs=logs or [],
            logs_error=log_err,
            journal=journal or [],
            journal_error=j_err,
            audit=state.audit.tail(50),
        )

    @app.get("/admin/system/logs/{name}", response_class=HTMLResponse)
    def log_view(request: Request, name: str, p: AdminDep) -> Response:
        lines, err = attempt(lambda: state.services.logs.read_log(name))
        return render(
            request, "log_view.html", p, page="system", name=name, lines=lines or [], error=err
        )

    # -- certificates ----------------------------------------------------------------------
    def cert_port() -> cert_view.CertPort:
        if state.certs is None:
            raise ServiceUnavailable("certificate checks are not available")
        return state.certs

    def cert_summary() -> dict[str, Any] | None:
        if state.certs is None:
            return None
        report, err = attempt(lambda: cert_port().report())
        if err:
            return {"error": err}
        return cert_view.view(report)

    def cert_context(force: bool = False) -> dict[str, Any]:
        report, err = attempt(lambda: cert_port().report(force=force))
        return {"certs": cert_view.view(report), "certs_error": err}

    @app.get("/admin/certificates", response_class=HTMLResponse)
    def certificates_page(request: Request, p: AdminDep) -> Response:
        return render(
            request,
            "certificates.html",
            p,
            page="certificates",
            rate_limits=certrenew.RATE_LIMIT_NOTES,
            staging_note=certrenew.STAGING_NOTE,
            **cert_context(),
        )

    @app.post("/admin/certificates/check", response_class=HTMLResponse)
    def certificates_check(request: Request, p: CsrfDep) -> Response:
        context = cert_context(force=True)
        audit(request, p, "cert.check", "failed" if context["certs_error"] else "ok")
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(
                request,
                "_certificates.html",
                {"csrf": p.session.csrf if p.session else "", "web": state.settings, **context},
            )
        if context["certs_error"]:
            flash(p, "error", context["certs_error"])
        return back("/admin/certificates")

    @app.post("/admin/certificates/renew")
    async def certificates_renew(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        site = form.get("site", "console")
        if site not in ("console", "api"):
            raise HTTPException(400, gettext("Unknown site (console or api)."))
        force = form.get("force") == "1"
        port = cert_port()
        if state.settings.tls_mode != "letsencrypt":
            raise HTTPException(
                400,
                gettext("Nothing to renew with tls_mode=%(mode)s.", mode=state.settings.tls_mode),
            )
        warnings, _ = attempt(port.preflight)
        detail = "\n".join(
            [
                gettext(
                    "Caddy renews automatically; use this only if renewal is overdue or the "
                    "certificate must be replaced now."
                ),
                "",
                *(
                    [
                        gettext(
                            "FORCED: the stored certificate is backed up and removed, Caddy is "
                            "restarted and must obtain a new one; the old one is restored if the "
                            "new certificate is not served."
                        ),
                        gettext(certrenew.RATE_LIMIT_NOTES),
                    ]
                    if force
                    else [
                        gettext(
                            "Caddy is restarted (a few seconds of downtime) and renews the "
                            "certificate at start-up if it is in its renewal window."
                        )
                    ]
                ),
                "",
                gettext(certrenew.STAGING_NOTE),
                *[gettext("pre-flight: %(warning)s", warning=w) for w in (warnings or [])],
            ]
        )
        page = confirm_page(
            request,
            p,
            form,
            title=(
                gettext("Force renewal of the %(site)s certificate", site=site)
                if force
                else gettext("Renewal of the %(site)s certificate", site=site)
            ),
            message=gettext(
                "Restart Caddy so that the certificate of %(name)s is renewed now?",
                name=state.settings.server_names()[0],
            ),
            danger=force,
            detail=detail,
        )
        if page is not None:
            return page
        actor = p.user

        def work(job: JobHandle) -> None:
            port.renew(job, actor, site, force=force)

        jid = submit_job(
            request, p, "cert-renew", f"Certificate renewal ({site})", work, site=site, force=force
        )
        return back(f"/admin/jobs/{jid}")

    @app.post("/admin/certificates/upload")
    async def certificates_upload(request: Request, p: CsrfDep) -> Response:
        if state.settings.tls_mode != "provided":
            raise HTTPException(400, gettext("Uploads apply to tls_mode=provided only."))
        form = await request.form()
        if form.get("confirmed") != "1":
            flash(p, "error", gettext("Tick the confirmation box: Caddy is restarted."))
            return back("/admin/certificates")
        parts: dict[str, bytes] = {}
        for name in ("cert", "key"):
            item = form.get(name)
            if item is None or isinstance(item, str):
                flash(
                    p,
                    "error",
                    gettext("Missing certificate file.")
                    if name == "cert"
                    else gettext("Missing private key file."),
                )
                return back("/admin/certificates")
            data = await item.read(certrenew.MAX_PEM_BYTES + 1)
            if len(data) > certrenew.MAX_PEM_BYTES:
                flash(
                    p,
                    "error",
                    gettext("Certificate file larger than 256 KiB.")
                    if name == "cert"
                    else gettext("Private key file larger than 256 KiB."),
                )
                return back("/admin/certificates")
            parts[name] = data
        port = cert_port()
        info, err = await run_in_threadpool(
            attempt, lambda: port.validate_upload(parts["cert"], parts["key"])
        )
        if err:
            audit(request, p, "cert.upload", "rejected", error=err)
            flash(p, "error", gettext("Certificate rejected: %(error)s", error=err))
            return back("/admin/certificates")
        actor = p.user

        def work(job: JobHandle) -> None:
            port.upload(job, actor, parts["cert"], parts["key"])

        jid = submit_job(
            request,
            p,
            "cert-upload",
            "Install the provided certificate",
            work,
            sha256=str(info.get("sha256", "")),
        )
        return back(f"/admin/jobs/{jid}")

    def _credentials_view() -> Any:
        from local_ai_infra.webadmin import (
            credentials_view,
        )  # lazy: credentials_view imports this module

        return credentials_view

    # -- settings ------------------------------------------------------------------------
    @app.get("/admin/settings", response_class=HTMLResponse)
    def settings_page(request: Request, p: AdminDep) -> Response:
        admins = state.admins.load()
        me = admins.get(p.user)
        console_default = state.settings.default_language
        try:
            chat_default: str | None = state.ctx.settings.chat.default_language
        except (AttributeError, LocalAIError, OSError, ValueError):
            chat_default = None
        return render(
            request,
            "settings.html",
            p,
            page="settings",
            admins=sorted(admins),
            admin_language=(me.language if me is not None else None) or "",
            console_default_language=console_default,
            console_default_language_name=LANGUAGE_NAMES.get(console_default, console_default),
            chat_default_language=chat_default,
            chat_default_language_name=LANGUAGE_NAMES.get(chat_default or "", chat_default),
            url=state.settings.public_url(),
            **admin_mfa.settings_context(state, p.user),
            **_credentials_view().settings_context(state, p.user),
        )

    @app.post("/admin/settings/password", response_class=HTMLResponse)
    async def change_password(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        if p.via != "session":
            raise HTTPException(403, gettext("Password changes need an interactive session."))
        current, new, again = form.get("current", ""), form.get("new", ""), form.get("confirm", "")
        ok = await run_in_threadpool(state.admins.authenticate, p.user, current)
        problems = [] if ok else [gettext("current password is wrong")]
        if new != again:
            problems.append(gettext("the two new passwords differ"))
        problems += check_password_policy(p.user, new)
        if problems:
            audit(request, p, "admin.password", "rejected", target=p.user)
            flash(
                p,
                "error",
                gettext("Password not changed: %(problems)s.", problems="; ".join(problems)),
            )
            return back("/admin/settings")

        def save() -> bool:
            with state.ctx.transaction("web-set-password") as tx:
                outcome = state.admins.set_password(tx, p.user, new)
            return outcome

        _, err = await run_in_threadpool(attempt, save)
        if not err:
            state.sessions.destroy_user(p.user, keep=p.session)
        audit(request, p, "admin.password", "failed" if err else "ok", target=p.user, error=err)
        flash(
            p,
            "error" if err else "ok",
            err or gettext("Password changed. Other sessions of this account were closed."),
        )
        return back("/admin/settings")

    admin_mfa.register(app, state, render=render, confirm_page=confirm_page)

    # -- JSON API ------------------------------------------------------------------------
    def api_call(fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except ServiceUnavailable as exc:
            raise HTTPException(503, exc.message) from exc
        except UsageError as exc:
            raise HTTPException(400, exc.message) from exc
        except LocalAIError as exc:
            raise HTTPException(500, exc.message) from exc

    async def api_body(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        if body.get("confirm") is not True:
            raise HTTPException(400, 'mutating API calls require "confirm": true')
        return body

    @app.get("/admin/api/status")
    def api_status(_p: AdminDep) -> dict[str, Any]:
        snap, snap_err = attempt(state.latest_snapshot)
        runtimes, rt_err = attempt(state.services.runtimes.list)
        return {
            "snapshot": snap,
            "runtimes": runtimes,
            "errors": [e for e in (snap_err, rt_err) if e],
        }

    @app.get("/admin/api/certificates")
    def api_certificates(_p: AdminDep) -> Any:
        return api_call(lambda: cert_port().report().to_dict())

    @app.post("/admin/api/certificates/check")
    async def api_certificates_check(request: Request, p: CsrfDep) -> Any:
        report = api_call(lambda: cert_port().report(force=True))
        audit(request, p, "cert.check")
        return report.to_dict()

    @app.get("/admin/api/inventory")
    def api_inventory(_p: AdminDep) -> Any:
        record = state.inventory.load()
        if not record:
            raise HTTPException(
                404, "inventory not collected yet: POST /admin/api/inventory/refresh"
            )
        record["age_seconds"] = state.inventory.age(record)
        return record

    @app.post("/admin/api/inventory/refresh", status_code=202)
    async def api_inventory_refresh(request: Request, p: CsrfDep) -> Any:
        job = state.refresher.refresh(p.user)
        audit(request, p, "inventory.refresh", job=job.id)
        return {"job": job.id}

    @app.get("/admin/api/live")
    def api_live(_p: AdminDep) -> Any:
        return api_call(lambda: state.latest_snapshot(max_age=1.5))

    @app.get("/admin/api/security/latest")
    def api_security_latest(_p: AdminDep) -> Any:
        latest = api_call(lambda: security_port().latest())
        return {
            "overview": {
                k: v
                for k, v in security_view.overview(latest, time.time()).items()
                if k not in ("findings", "unconfirmed", "models")
            },
            "latest": latest,
        }

    @app.post("/admin/api/security/scan", status_code=202)
    async def api_security_scan(request: Request, p: CsrfDep) -> Any:
        body = await api_body(request)
        offline = bool(body.get("offline", False))
        return {
            "job": submit_job(
                request,
                p,
                "security-scan",
                "Vulnerability scan",
                scan_work(offline),
                offline=offline,
            )
        }

    @app.post("/admin/api/security/sbom", status_code=202)
    async def api_security_sbom(request: Request, p: CsrfDep) -> Any:
        body = await api_body(request)
        fmt = str(body.get("format", "cyclonedx"))
        include_os = bool(body.get("include_os_packages", True))
        return {
            "job": submit_job(
                request,
                p,
                "sbom-generate",
                f"Generate SBOM ({fmt})",
                sbom_work(fmt, include_os),
                format=fmt,
                include_os=include_os,
            )
        }

    @app.get("/admin/api/security/sbom/{sbom}/download")
    def api_security_sbom_download(request: Request, sbom: str, p: AdminDep) -> Response:
        return sbom_download(request, p, sbom)

    @app.get("/admin/api/models")
    def api_models(_p: AdminDep) -> Any:
        return api_call(state.services.models.installed)

    @app.get("/admin/api/catalog")
    def api_catalog(_p: AdminDep, q: str = "") -> Any:
        return api_call(lambda: state.services.models.catalog(q[:100]))

    @app.get("/admin/api/runtimes")
    def api_runtimes(_p: AdminDep) -> Any:
        return api_call(state.services.runtimes.list)

    @app.get("/admin/api/gpu")
    def api_gpu(_p: AdminDep) -> Any:
        snap = api_call(state.latest_snapshot)
        procs, err = attempt(state.services.metrics.gpu_processes)
        return {"gpus": snap.get("gpus", []), "processes": procs or [], "error": err}

    @app.get("/admin/api/usage")
    def api_usage(_p: AdminDep) -> Any:
        return api_call(state.services.usage.usage)

    @app.get("/admin/api/jobs")
    def api_jobs(_p: AdminDep) -> Any:
        return [j.to_dict(with_lines=False) for j in state.jobs.list()]

    @app.get("/admin/api/jobs/{job_id}")
    def api_job(job_id: str, _p: AdminDep) -> Any:
        job = state.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "unknown job")
        return job.to_dict()

    @app.post("/admin/api/models/install", status_code=202)
    async def api_install(request: Request, p: CsrfDep) -> Any:
        body = await api_body(request)
        model_id = str(body.get("model_id", "")).strip()
        if not model_id:
            raise HTTPException(400, "model_id is required")
        title, work = model_job("install", model_id)
        return {"job": submit_job(request, p, "model-install", title, work, model=model_id)}

    @app.post("/admin/api/runtimes/{name}/switch", status_code=202)
    async def api_switch(request: Request, name: str, p: CsrfDep) -> Any:
        body = await api_body(request)
        model_id = str(body.get("model_id", "")).strip()
        if not model_id:
            raise HTTPException(400, "model_id is required")
        jid = submit_job(
            request,
            p,
            "model-switch",
            f"Switch {name} to {model_id}",
            _switch_work(state, name, model_id),
            runtime=name,
            model=model_id,
        )
        return {"job": jid}

    @app.post("/admin/api/runtimes/{name}/{action}")
    async def api_runtime_action(request: Request, name: str, action: str, p: CsrfDep) -> Any:
        await api_body(request)
        if action not in RUNTIME_ACTIONS:
            raise HTTPException(400, "invalid action")

        def run() -> str:
            with state.ctx.transaction(f"web-runtime-{action}") as tx:
                outcome = state.services.runtimes.action(tx, name, action)
            return outcome

        try:
            result = await run_in_threadpool(api_call, run)
        except HTTPException as exc:
            audit(request, p, f"runtime.{action}", "failed", target=name, error=exc.detail)
            raise
        audit(request, p, f"runtime.{action}", target=name)
        return {"result": result}

    @app.post("/admin/api/tokens", status_code=201)
    async def api_token_create(request: Request, p: CsrfDep) -> Any:
        body = await api_body(request)
        client = str(body.get("client", ""))
        scope = str(body.get("scope", "inference"))

        def create() -> tuple[Any, str]:
            with state.ctx.transaction("web-token-create") as tx:
                outcome = state.tokens.create(tx, client, scope, p.user)
            return outcome

        record, secret = await run_in_threadpool(api_call, create)
        audit(request, p, "token.create", target=record.id, client=client, token_scope=scope)
        return {
            "token": record.public(),
            "secret": secret,
            "note": "the secret is shown only once; store it now",
        }

    @app.post("/admin/api/tokens/{token_id}/revoke")
    async def api_token_revoke(request: Request, token_id: str, p: CsrfDep) -> Any:
        await api_body(request)

        def revoke() -> Any:
            with state.ctx.transaction("web-token-revoke") as tx:
                outcome = state.tokens.revoke(tx, token_id)
            return outcome

        record = await run_in_threadpool(api_call, revoke)
        audit(request, p, "token.revoke", target=token_id)
        return {"token": record.public()}

    from local_ai_infra.webadmin import chat_users_view, credentials_view, guide_view, smtp_view

    chat_ops = chat_users_view.register(app, state, render=render, confirm_page=confirm_page)
    credentials_view.register(app, state, render=render, confirm_page=confirm_page, chat=chat_ops)
    smtp_view.register(app, state, render=render)
    guide_view.register(app, state, render=render)
    ai.register(app, state, render=render, confirm_page=confirm_page, submit_job=submit_job)
    from local_ai_infra.webadmin import updates_view  # OS updates (/admin/updates)

    updates_view.register(
        app, state, render=render, confirm_page=confirm_page, submit_job=submit_job
    )
    from local_ai_infra.webadmin import time_view  # Date & time page (timesync)

    time_view.register(app, state, render=render, confirm_page=confirm_page,
                       submit_job=submit_job, templates=templates)  # fmt: skip
    from local_ai_infra.webadmin import component_updates_view  # Models & components page

    component_updates_view.register(app, state, render=render, confirm_page=confirm_page,
                                    submit_job=submit_job)  # fmt: skip
    return app


DEFAULT_WORKSTATION_TOKEN = "/home/YOUR_USER/.config/local-ai/token"  # noqa: S105 - a path
_TOKEN_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]{1,255}$")


def updates_banner(ctx: AppContext) -> dict[str, Any] | None:
    """Global OS-updates regression banner (``updates.status.banner``), never fatal.

    The message is translated when it is a catalog key (with its ``params`` when given);
    a composed diagnostic stays as is. Any failure only drops the banner."""
    try:
        from local_ai_infra.updates import status as updates_status

        found = updates_status.banner(ctx)
        if not found or not found.get("message"):
            return None
        message = str(found["message"])
        params = found.get("params")
        text = gettext(message, **params) if isinstance(params, dict) else translate_known(message)
        href = str(found.get("href") or "/admin/updates")
        return {
            "kind": "warn" if found.get("kind") == "warn" else "error",
            "level": str(found.get("level") or "CRITICAL"),
            "message": text,
            "href": href if href.startswith("/admin/") else "/admin/updates",
        }
    except Exception:  # noqa: BLE001 - a banner must never break a page
        return None


def _clean_token_path(value: str | None) -> str | None:
    """Absolute workstation path of the token file (no shell metacharacters)."""
    if not value:
        return None
    value = value.strip()
    if not _TOKEN_PATH_RE.match(value) or ".." in value.split("/"):
        raise HTTPException(
            400, gettext("Token file path: absolute path, letters/digits/._-/ only.")
        )
    return value


def embed_token(content: str, token_path: str, secret: str) -> str:
    """Inline the token where a file references the token file (explicit operator choice)."""
    quoted = shlex.quote(token_path)
    replacements = {
        f'"$(cat {quoted})"': shlex.quote(secret),
        f"$(cat {quoted})": shlex.quote(secret),
        f"{{file:{token_path}}}": secret,
    }
    for old, new in replacements.items():
        content = content.replace(old, new)
    # Wrapper scripts read the token from "token_file=...": point them at an inline value.
    if f"token_file={quoted}" in content:
        content = content.replace(
            'local_ai_token="$(cat "$token_file")"', f"local_ai_token={shlex.quote(secret)}"
        ).replace('if [ ! -r "$token_file" ]; then', "if false; then")
    return content


def _switch_work(state: WebState, runtime: str, model_id: str) -> Callable[[JobHandle], None]:
    def work(job: JobHandle) -> None:
        operations.switch_model(
            state.ctx,
            state.services,
            runtime,
            model_id,
            job,
            health_timeout=state.health_timeout,
            health_interval=state.health_interval,
        )

    return work


def _set_cookie(response: Response, state: WebState, value: str) -> None:
    response.set_cookie(
        state.cookie_name,
        value,
        max_age=state.settings.session_absolute_hours * 3600,
        path="/",
        secure=state.cookie_secure,
        httponly=True,
        samesite="strict",
    )


def _safe_cert_check(state: WebState) -> None:
    if state.certs is None:
        return
    try:
        state.certs.report()
    except (LocalAIError, OSError) as exc:
        state.ctx.console.warn(f"certificate check: {exc}")


def _lifespan(state: WebState) -> Callable[[FastAPI], Any]:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        if state.sampler_interval > 0:
            threading.Thread(target=state.sample_forever, name="lai-sampler", daemon=True).start()
        if state.certs is not None and state.scheduler_enabled:
            # First certificate check in the background (feeds the global banner).
            threading.Thread(target=_safe_cert_check, args=(state,), daemon=True).start()
        if state.scheduler_enabled:
            # Inventory refresh at start, then every web.inventory_refresh_minutes.
            threading.Thread(target=state.scheduler.run, name="lai-inventory", daemon=True).start()
        try:
            yield
        finally:
            state._stop.set()
            state.scheduler.stop()
            state.jobs.shutdown()

    return lifespan
