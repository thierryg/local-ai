"""Console page and JSON API of the automatic OS updates (``/admin/updates``).

Read side (in-process, unprivileged): status (mechanism, policy, holds, next/last run, reboot,
pending counts), cached pending package list, cached changelogs, history.

Write side: every action goes through the privilege bridge
(:mod:`local_ai_infra.updates.bridge`): a validated request file plus ``systemctl start`` of a
root oneshot allowed by the polkit rule, followed by a console job (Jobs page) that streams
the root unit's progress. Package names are accepted only when they are in the root-owned
pending list; held packages (GPU stack, kernel, operator holds) need an explicit
confirmation. Every action is audited (``updates.*``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n import N_
from local_ai_infra.i18n import gettext as _
from local_ai_infra.settings.updates import MODES, NOTIFY_POLICIES, REBOOT_POLICIES
from local_ai_infra.updates import bridge, status, store
from local_ai_infra.updates.bridge import CONFIG_UNIT, UPDATE_UNIT, UpdateRequests
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, WebState, client_ip
from local_ai_infra.webadmin.jobs import JobHandle
from local_ai_infra.webadmin.navigation import register_nav

PAGE = "/admin/updates"
API = "/admin/api/updates"
CONFIG_TIMEOUT = 1800.0
RUN_TIMEOUT = 5 * 3600.0
SETTING_KEYS = (
    "mode",
    "schedule",
    "random_delay_minutes",
    "hold_gpu_stack",
    "hold_kernel",
    "hold",
    "reboot",
    "reboot_window",
    "notify",
    "max_runtime_minutes",
)
BOOL_KEYS = ("hold_gpu_stack", "hold_kernel")
SCOPE_OF_ACTION = {
    "run": "default",
    "security": "security",
    "all": "all",
    "selected": "packages",
    "held": "packages",
}


def _settings_from_form(form: dict[str, str], current: dict[str, Any]) -> dict[str, Any]:
    data = dict(current)
    for key in SETTING_KEYS:
        if key in BOOL_KEYS:
            data[key] = form.get(key) == "1"
        elif key in form:
            data[key] = form[key].strip()
    return data


def view(state: WebState) -> dict[str, Any]:
    ctx = state.ctx
    try:
        info: dict[str, Any] | None = status.status(ctx, live=False)
        error = None
    except LocalAIError as exc:
        info, error = None, exc.message
    pending = store.read_json(store.pending_file(ctx.paths)) or {}
    return {
        "info": info,
        "error": error,
        "pending": pending,
        "packages": pending.get("packages") or [],
        "patches": pending.get("patches") or [],
        "history": store.list_reports(ctx.paths, 30),
        "updates_banner": status.banner(ctx),
        "doctor": status.updates_status(ctx) if info else None,
        "modes": MODES,
        "reboot_policies": REBOOT_POLICIES,
        "notify_policies": NOTIFY_POLICIES,
    }


def register(  # noqa: PLR0915 - route table
    app: FastAPI,
    state: WebState,
    *,
    render: Callable[..., Response],
    confirm_page: Callable[..., Response | None],
    submit_job: Callable[..., str],
    requests: UpdateRequests | None = None,
) -> None:
    register_nav("updates", N_("OS updates"), PAGE, section="operations", order=30)
    bridge_requests = requests or UpdateRequests(state.ctx)

    def audit(request: Request, p: Principal, action: str, result: str = "ok", **kw: Any) -> None:
        state.audit.record(actor=p.user, action=action, result=result, ip=client_ip(request), **kw)

    def flash(p: Principal, kind: str, message: str) -> None:
        if p.session is not None:
            p.session.flash.append((kind, message))

    def follow(rid: str, unit: str, timeout: float) -> Callable[[JobHandle], None]:
        def work(job: JobHandle) -> None:
            job.log(f"request {rid}: started {unit}")
            result = bridge_requests.follow(rid, job.log, job.cancelled, timeout=timeout, unit=unit)
            if not result.get("ok"):
                raise LocalAIError(str(result.get("error") or "failed"), hint=result.get("hint"))
            job.set_result(
                **{k: v for k, v in result.items() if isinstance(v, str | int | bool | float)}
            )

        return work

    async def submit(
        request: Request, p: Principal, action: str, title: str, **payload: Any
    ) -> tuple[str | None, str | None, str | None]:
        """(request id, job id, error) for a configure/refresh/changelog/reboot request."""
        actor = p.user or "-"
        try:
            rid = await run_in_threadpool(bridge_requests.submit, action, actor, **payload)
            await run_in_threadpool(bridge_requests.start, CONFIG_UNIT)
        except LocalAIError as exc:
            message = exc.message + (f" ({exc.hint})" if exc.hint else "")
            audit(request, p, f"updates.{action}", "failed", error=message)
            return None, None, message
        detail = {k: v for k, v in payload.items() if k != "settings"}
        job = submit_job(
            request,
            p,
            f"updates.{action}",
            title,
            follow(rid, CONFIG_UNIT, CONFIG_TIMEOUT),
            request_id=rid,
            **detail,
        )
        audit(request, p, f"updates.{action}", "submitted", request_id=rid, job=job, **detail)
        return rid, job, None

    async def submit_run(
        request: Request, p: Principal, scope: str, names: list[str], allow_held: bool
    ) -> tuple[str | None, str | None, str | None]:
        actor = p.user or "-"
        try:
            rid = await run_in_threadpool(
                lambda: bridge_requests.submit_run(actor, scope, names, allow_held=allow_held)
            )
            await run_in_threadpool(bridge_requests.start, UPDATE_UNIT)
        except LocalAIError as exc:
            message = exc.message + (f" ({exc.hint})" if exc.hint else "")
            audit(
                request, p, "updates.run", "failed", scope=scope, packages=names[:50], error=message
            )
            return None, None, message
        title = {
            "default": "OS updates: run now",
            "security": "OS updates: security updates",
            "all": "OS updates: update all",
        }.get(scope, f"OS updates: {len(names)} package(s)")
        job = submit_job(
            request,
            p,
            "updates.run",
            title,
            follow(rid, UPDATE_UNIT, RUN_TIMEOUT),
            request_id=rid,
            scope=scope,
        )
        audit(
            request,
            p,
            "updates.run",
            "submitted",
            request_id=rid,
            job=job,
            scope=scope,
            packages=names[:50],
            allow_held=allow_held,
        )
        return rid, job, None

    def job_flash(p: Principal, job: str | None, error: str | None, ok_text: str) -> Response:
        if error:
            flash(p, "error", error)
            return RedirectResponse(PAGE, status_code=303)
        flash(p, "ok", ok_text)
        return RedirectResponse(f"/admin/jobs/{job}", status_code=303)

    # -- pages ------------------------------------------------------------------------------
    @app.get(PAGE, response_class=HTMLResponse)
    def updates_page(request: Request, p: AdminDep) -> Response:
        return render(request, "updates.html", p, page="updates", **view(state))

    @app.get(PAGE + "/history/{run_id}", response_class=HTMLResponse)
    def updates_run_page(request: Request, run_id: str, p: AdminDep) -> Response:
        report = store.load_report(state.ctx.paths, run_id)
        if report is None:
            raise HTTPException(404, "no such run")
        return render(request, "updates_run.html", p, page="updates", report=report)

    @app.get(PAGE + "/changelog", response_class=HTMLResponse)
    def updates_changelog_page(request: Request, p: AdminDep, package: str = "") -> Response:
        pending = bridge.pending_names(state.ctx)
        if package not in pending:
            raise HTTPException(404, "not in the pending updates list")
        cached = store.read_json(bridge.changelog_file(state.ctx, package))
        return render(
            request,
            "updates_changelog.html",
            p,
            page="updates",
            package=package,
            entry=pending[package],
            changelog=cached,
        )

    @app.post(PAGE + "/settings")
    async def updates_settings(request: Request, p: CsrfDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        current = view(state)["info"]
        base = dict((current or {}).get("settings") or {})
        data = _settings_from_form(form, base)
        _rid, job, error = await submit(
            request, p, "configure", "OS updates: apply settings", settings=data
        )
        return job_flash(p, job, error, _("Update settings submitted."))

    @app.post(PAGE + "/refresh")
    async def updates_refresh(request: Request, p: CsrfDep) -> Response:
        _rid, job, error = await submit(request, p, "refresh", "OS updates: refresh pending list")
        return job_flash(p, job, error, _("Refreshing the pending updates list."))

    @app.post(PAGE + "/changelog")
    async def updates_changelog_fetch(request: Request, p: CsrfDep) -> Response:
        form = await request.form()
        package = str(form.get("package") or "")
        _rid, job, error = await submit(
            request, p, "changelog", f"OS updates: changelog {package}", package=package
        )
        return job_flash(p, job, error, _("Fetching the changelog."))

    @app.post(PAGE + "/run")
    async def updates_run(request: Request, p: CsrfDep) -> Response:
        raw = await request.form()
        action = str(raw.get("action") or "run")
        if action not in SCOPE_OF_ACTION:
            raise HTTPException(400, "unknown action")
        names = [str(v) for v in raw.getlist("package") if isinstance(v, str)]
        if not names and raw.get("packages"):
            names = [n for n in str(raw.get("packages")).split(",") if n]
        allow_held = action == "held"
        if allow_held and raw.get("confirm_held") != "1":
            flash(p, "error", _("Updating a held package needs the confirmation checkbox."))
            return RedirectResponse(PAGE, status_code=303)
        scope = SCOPE_OF_ACTION[action]
        if scope == "packages" and not names:
            flash(p, "error", _("Select at least one package."))
            return RedirectResponse(PAGE, status_code=303)
        form = {
            "action": action,
            "packages": ",".join(names),
            "confirm_held": str(raw.get("confirm_held") or ""),
            "confirmed": str(raw.get("confirmed") or ""),
        }
        message = {
            "run": _("Run the OS updates now with the configured policy?"),
            "security": _("Install every pending security update (held packages excluded)?"),
            "all": _("Install every pending update (held packages excluded)?"),
            "selected": _("Update the selected packages?"),
            "held": _(
                "Update HELD packages? A GPU driver/CUDA/ROCm or kernel update can break "
                "inference until a reboot or a driver rebuild."
            ),
        }[action]
        page = confirm_page(
            request,
            p,
            form,
            title=_("OS updates"),
            message=message,
            danger=allow_held,
            detail="\n".join(names) or None,
        )
        if page is not None:
            return page
        _rid, job, error = await submit_run(request, p, scope, names, allow_held)
        return job_flash(p, job, error, _("Update run started."))

    @app.post(PAGE + "/reboot")
    async def updates_reboot(request: Request, p: CsrfDep) -> Response:
        raw = await request.form()
        form = {
            "force": "1" if raw.get("force") == "1" else "",
            "confirmed": str(raw.get("confirmed") or ""),
        }
        page = confirm_page(
            request,
            p,
            form,
            title=_("Reboot the server"),
            danger=True,
            message=_(
                "Reboot the server in one minute? Models are unloaded and every service "
                "restarts. Refused while inference requests are in flight unless forced."
            ),
        )
        if page is not None:
            return page
        _rid, job, error = await submit(
            request, p, "reboot", "OS updates: reboot", force=form["force"] == "1"
        )
        return job_flash(p, job, error, _("Reboot requested."))

    # -- JSON API -----------------------------------------------------------------------------
    async def body_of(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict) or body.get("confirm") is not True:
            raise HTTPException(400, 'a JSON object with "confirm": true is required')
        return body

    def accepted(rid: str | None, job: str | None, error: str | None) -> dict[str, Any]:
        if error:
            raise HTTPException(400, error)
        return {"request": rid, "job": job}

    @app.get(API)
    def api_updates(_p: AdminDep) -> Any:
        data = view(state)
        return {
            k: data[k] for k in ("info", "error", "pending", "history", "updates_banner", "doctor")
        }

    @app.get(API + "/pending")
    def api_pending(_p: AdminDep) -> Any:
        return store.read_json(store.pending_file(state.ctx.paths)) or {"packages": []}

    @app.get(API + "/history")
    def api_history(_p: AdminDep, limit: int = 50) -> Any:
        return {"runs": store.list_reports(state.ctx.paths, max(1, min(limit, 500)))}

    @app.get(API + "/history/{run_id}")
    def api_history_run(run_id: str, _p: AdminDep) -> Any:
        report = store.load_report(state.ctx.paths, run_id)
        if report is None:
            raise HTTPException(404, "no such run")
        return report

    @app.get(API + "/changelog/{package}")
    def api_changelog(package: str, _p: AdminDep) -> Any:
        if package not in bridge.pending_names(state.ctx):
            raise HTTPException(404, "not in the pending updates list")
        return store.read_json(bridge.changelog_file(state.ctx, package)) or {
            "package": package,
            "text": None,
        }

    @app.get(API + "/requests/{rid}")
    def api_request(rid: str, _p: AdminDep) -> Any:
        result = bridge_requests.result(rid)
        return result or {"id": rid, "pending": True}

    @app.post(API + "/settings")
    async def api_settings(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        current = (view(state)["info"] or {}).get("settings") or {}
        data = {**current, **{k: v for k, v in body.items() if k in SETTING_KEYS}}
        return accepted(
            *await submit(request, p, "configure", "OS updates: apply settings", settings=data)
        )

    @app.post(API + "/refresh")
    async def api_refresh(request: Request, p: CsrfDep) -> Any:
        await body_of(request)
        return accepted(*await submit(request, p, "refresh", "OS updates: refresh pending list"))

    @app.post(API + "/changelog")
    async def api_changelog_fetch(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        package = str(body.get("package") or "")
        return accepted(
            *await submit(
                request, p, "changelog", f"OS updates: changelog {package}", package=package
            )
        )

    @app.post(API + "/run")
    async def api_run(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        scope = str(body.get("scope") or "default")
        names = body.get("packages") or []
        if not isinstance(names, list):
            raise HTTPException(400, '"packages" must be a list')
        return accepted(
            *await submit_run(
                request, p, scope, [str(n) for n in names], body.get("allow_held") is True
            )
        )

    @app.post(API + "/reboot")
    async def api_reboot(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        return accepted(
            *await submit(
                request, p, "reboot", "OS updates: reboot", force=body.get("force") is True
            )
        )


__all__ = ["API", "PAGE", "register", "view"]
