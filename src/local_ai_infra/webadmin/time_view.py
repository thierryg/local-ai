"""Console page "Date & time" (``/admin/time``) and its JSON API (``/admin/api/time``).

Shows the server clock (refreshed by htmx), the time zone (UTC offset, DST), the NTP client
and its synchronization state, and warnings. Changing the time zone or the NTP servers goes
through the privilege bridge (:mod:`local_ai_infra.timesync.bridge`): the console validates
the input, writes a request and starts ``local-ai-time-apply.service`` (root oneshot) as a
job of the Jobs page; the root service re-validates and applies it through a Transaction.
Every action is audited (``job.time-apply`` submitted/succeeded/failed, ``time.change``
rejected).

Tests replace the host adapter with ``app.state.time_port``.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n import N_, gettext
from local_ai_infra.timesync import bridge
from local_ai_infra.timesync.display import install_template_globals
from local_ai_infra.timesync.service import time_status
from local_ai_infra.timesync.zones import grouped_zones, zone_details
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, WebState, client_ip
from local_ai_infra.webadmin.navigation import register_nav

if TYPE_CHECKING:
    from fastapi.templating import Jinja2Templates

    from local_ai_infra.core.context import AppContext
    from local_ai_infra.webadmin.jobs import JobHandle

PAGE = "/admin/time"
API = "/admin/api/time"
JOB_KIND = "time-apply"
MAX_FORM_SERVERS_CHARS = 4096


class TimePort(Protocol):
    def status(self, *, force: bool = False) -> dict[str, Any]: ...
    def apply(
        self,
        job: JobHandle,
        actor: str,
        *,
        timezone: str | None,
        servers: list[str] | None,
        default: bool,
    ) -> None: ...


class HostTimePort:
    """Status in-process (read-only, unprivileged); changes through the root unit."""

    ttl = 5.0

    def __init__(self, ctx: AppContext, *, requests: bridge.TimeRequests | None = None) -> None:
        self.ctx = ctx
        self.requests = requests or bridge.TimeRequests(ctx)
        self._cache: tuple[float, dict[str, Any]] | None = None

    def status(self, *, force: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if force or self._cache is None or now - self._cache[0] > self.ttl:
            self._cache = (now, time_status(self.ctx))
        return self._cache[1]

    def apply(
        self,
        job: JobHandle,
        actor: str,
        *,
        timezone: str | None,
        servers: list[str] | None,
        default: bool,
    ) -> None:
        rid = self.requests.submit(actor, timezone=timezone, servers=servers, default=default)
        job.log(f"request {rid} queued; starting {bridge.TIME_APPLY_UNIT}")
        self.requests.start()
        result = self.requests.follow(rid, job.log, job.cancelled)
        self._cache = None
        if not result.get("ok"):
            raise LocalAIError(str(result.get("error") or "failed"), hint=result.get("hint"))
        job.set_result(op_id=str(result.get("op_id", "")), timezone=timezone or "",
                       servers=" ".join(servers or []), default=default)  # fmt: skip


def parse_servers(text: str) -> list[str]:
    """Servers typed in the form: one per line, or separated by commas/spaces."""
    return [s for s in re.split(r"[\s,]+", text[:MAX_FORM_SERVERS_CHARS]) if s]


def register(  # noqa: PLR0915 - route table
    app: FastAPI,
    state: WebState,
    *,
    render: Callable[..., Response],
    confirm_page: Callable[..., Response | None],
    submit_job: Callable[..., str],
    templates: Jinja2Templates | None = None,
    port: TimePort | None = None,
) -> None:
    register_nav("time", N_("Date & time"), PAGE, section="settings", order=30)
    app.state.time_port = port or HostTimePort(state.ctx)
    if templates is not None:
        install_template_globals(templates.env, state.ctx, chat=False)

    def time_port(request: Request) -> TimePort:
        current: TimePort = request.app.state.time_port
        return current

    def audit(request: Request, p: Principal, action: str, result: str = "ok", **kw: Any) -> None:
        state.audit.record(actor=p.user, action=action, result=result, ip=client_ip(request), **kw)

    def flash(p: Principal, kind: str, message: str) -> None:
        if p.session is not None:
            p.session.flash.append((kind, message))

    def status_or_error(
        request: Request, force: bool = False
    ) -> tuple[dict[str, Any] | None, str | None]:
        try:
            return time_port(request).status(force=force), None
        except (LocalAIError, OSError) as exc:
            return None, exc.message if isinstance(exc, LocalAIError) else str(exc)

    def submit(request: Request, p: Principal, change: dict[str, Any]) -> str:
        port_ = time_port(request)
        actor = p.user
        parts = []
        if change["timezone"]:
            parts.append(f"time zone {change['timezone']}")
        if change["servers"]:
            parts.append("NTP servers " + ", ".join(change["servers"]))
        if change["default"]:
            parts.append("default NTP servers")

        def work(job: JobHandle) -> None:
            port_.apply(job, actor, timezone=change["timezone"], servers=change["servers"],
                        default=change["default"])  # fmt: skip

        details = {k: v for k, v in change.items() if v not in (None, False)}
        return submit_job(request, p, JOB_KIND, "Date & time: " + "; ".join(parts), work, **details)

    def validated(
        request: Request, p: Principal, timezone: Any, servers: Any, default: Any
    ) -> dict[str, Any]:
        try:
            return bridge.validate_change(timezone, servers, default)
        except LocalAIError as exc:
            audit(request, p, "time.change", "rejected", error=exc.message)
            raise HTTPException(400, exc.message) from exc

    # -- pages ----------------------------------------------------------------------------
    @app.get(PAGE, response_class=HTMLResponse)
    def time_page(request: Request, p: AdminDep) -> Response:
        status, error = status_or_error(request)
        current = (status or {}).get("timezone", {}).get("name") or "UTC"
        return render(
            request,
            "time.html",
            p,
            page="time",
            status=status,
            error=error,
            zones=grouped_zones(),
            selected=current,
            preview=zone_details(current),
            unit=bridge.TIME_APPLY_UNIT,
        )

    @app.get(PAGE + "/partials/clock", response_class=HTMLResponse)
    def time_clock(request: Request, p: AdminDep) -> Response:
        status, error = status_or_error(request)
        return render(request, "_time_clock.html", p, status=status, error=error)

    @app.get(PAGE + "/partials/zones", response_class=HTMLResponse)
    def time_zones(
        request: Request,
        p: AdminDep,
        filter: str = "",
        timezone: str = "",
    ) -> Response:
        return render(request, "_time_zones.html", p, zones=grouped_zones(filter[:64]),
                      selected=timezone[:64])  # fmt: skip

    @app.get(PAGE + "/partials/preview", response_class=HTMLResponse)
    def time_preview(request: Request, p: AdminDep, timezone: str = "") -> Response:
        try:
            change = bridge.validate_change(timezone[:64] or None)
        except LocalAIError:
            return render(request, "_time_preview.html", p, preview=None)
        return render(request, "_time_preview.html", p, preview=zone_details(change["timezone"]))

    @app.post(PAGE + "/timezone")
    async def time_set_zone(request: Request, p: CsrfDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        zone = form.get("timezone", "").strip()
        try:
            change = validated(request, p, zone, None, False)
        except HTTPException as exc:
            flash(p, "error", str(exc.detail))
            return RedirectResponse(PAGE, status_code=303)
        page = confirm_page(
            request,
            p,
            form,
            title=gettext("Change the time zone"),
            message=gettext("Set the time zone of the server to %(zone)s?", zone=zone),
            detail=gettext(
                "Applied by the root service %(unit)s (journaled, undoable with 'local-ai "
                "rollback') and recorded as time.timezone in config.yaml. Logs, schedules and "
                "the web UIs use the new local time; the clock itself and NTP are not changed.",
                unit=bridge.TIME_APPLY_UNIT,
            ),
        )
        if page is not None:
            return page
        jid = submit(request, p, change)
        return RedirectResponse(f"/admin/jobs/{jid}", status_code=303)

    @app.post(PAGE + "/ntp")
    async def time_set_ntp(request: Request, p: CsrfDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        default = form.get("default") == "1"
        servers = None if default else parse_servers(form.get("servers", ""))
        try:
            change = validated(request, p, None, servers, default)
        except HTTPException as exc:
            flash(p, "error", str(exc.detail))
            return RedirectResponse(PAGE, status_code=303)
        listed = ", ".join(change["servers"] or []) or gettext("the distribution's defaults")
        page = confirm_page(
            request,
            p,
            form,
            title=gettext("Change the NTP servers"),
            message=gettext("Use %(servers)s as NTP servers?", servers=listed),
            detail=gettext(
                "The NTP client's drop-in file is rewritten and the client restarted by the root "
                "service %(unit)s (journaled, undoable). Outbound UDP port 123 must be allowed "
                "to these servers.",
                unit=bridge.TIME_APPLY_UNIT,
            ),
        )
        if page is not None:
            return page
        jid = submit(request, p, change)
        return RedirectResponse(f"/admin/jobs/{jid}", status_code=303)

    # -- JSON API -------------------------------------------------------------------------
    @app.get(API)
    def api_time(request: Request, _p: AdminDep) -> Any:
        status, error = status_or_error(request, force=True)
        if status is None:
            raise HTTPException(503, error or "not available")
        return status

    @app.post(API)
    async def api_time_change(request: Request, p: CsrfDep) -> Any:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict) or body.get("confirm") is not True:
            raise HTTPException(400, 'a JSON object with "confirm": true is required')
        unknown = set(body) - {"timezone", "servers", "default", "confirm"}
        if unknown:
            raise HTTPException(400, f"unknown keys: {', '.join(sorted(unknown))}")
        change = validated(
            request, p, body.get("timezone"), body.get("servers"), body.get("default", False)
        )
        return {"job": await run_in_threadpool(submit, request, p, change)}
