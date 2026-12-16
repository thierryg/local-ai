"""Console page "Models & components" (``/admin/components``) and its JSON API
(``/admin/api/components``).

Tabs: Models / Runtimes / Chat front ends / Monitoring & TLS / local-ai tool. Each item shows
the current pin, the newest candidate (date, security and license-change badges, disk check),
the changelog (escaped Markdown, links to https only), provenance and integrity data. Flow
of an update::

    Update -> review page (pins diff, restarts, disk, rollback plan, license checkbox when the
    license changed, reason) -> confirm (CSRF) -> background job -> privilege bridge
    (local-ai-component-update.service, root) -> safe apply -> result on the Jobs page + audit

"Check now" refreshes the cache as a job (read-only, as the console account). Every action
is audited (``components.update`` rejected / ``job.components-*`` submitted, succeeded,
failed). Tests replace the host adapter with ``app.state.components_port``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import Markup

from local_ai_infra.components.model import COMPONENT_ID_RE, KIND_LABELS, KINDS, Status, UpdatePlan
from local_ai_infra.components.sources import render_changelog
from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n import N_, gettext
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, WebState, client_ip
from local_ai_infra.webadmin.navigation import register_nav

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.webadmin.jobs import JobHandle

PAGE = "/admin/components"
KIND_LABEL_MESSAGES = (
    N_("Models"), N_("Runtimes"), N_("Chat front ends"), N_("Monitoring & TLS"),
    N_("local-ai tool"),
)  # fmt: skip
"""Marks ``components.model.KIND_LABELS`` for extraction (that module stays i18n-free)."""
API = "/admin/api/components"
MAX_REASON = 500


class ComponentsPort(Protocol):
    def statuses(self) -> list[Status]: ...
    def summary(self) -> dict[str, Any]: ...
    def check(self, job: JobHandle) -> None: ...
    def plan(self, component_id: str, version: str | None) -> UpdatePlan: ...
    def rollback_plan(self, component_id: str) -> UpdatePlan: ...
    def update(self, job: JobHandle, actor: str, component_id: str, *, version: str,
               fingerprint: str, reason: str, accept_license: bool) -> None: ...  # fmt: skip
    def rollback(self, job: JobHandle, actor: str, component_id: str, reason: str) -> None: ...


class HostComponentsPort:
    """Reads in-process (unprivileged); updates and rollbacks through the root unit."""

    def __init__(self, ctx: AppContext, requests: Any = None) -> None:
        from local_ai_infra.components.bridge import ComponentRequests  # noqa: PLC0415

        self.ctx = ctx
        self.requests = requests or ComponentRequests(ctx)

    def statuses(self) -> list[Status]:
        from local_ai_infra.components import updates  # noqa: PLC0415

        return updates.statuses(self.ctx)

    def summary(self) -> dict[str, Any]:
        from local_ai_infra.components import updates  # noqa: PLC0415

        return updates.component_updates_summary(self.ctx)

    def check(self, job: JobHandle) -> None:
        from local_ai_infra.components import updates  # noqa: PLC0415

        items = updates.check(self.ctx, force=True, log=job.log)
        failed = [s.component for s in items.values() if s.error]
        job.set_result(components=len(items), failed=len(failed))
        for component in failed:
            job.log(f"{component}: {items[component].error}")

    def plan(self, component_id: str, version: str | None) -> UpdatePlan:
        from local_ai_infra.components import updates  # noqa: PLC0415

        return updates.plan_update(self.ctx, component_id, version)

    def rollback_plan(self, component_id: str) -> UpdatePlan:
        from local_ai_infra.components import updates  # noqa: PLC0415

        return updates.plan_rollback(self.ctx, component_id)

    def _run(self, job: JobHandle, rid: str) -> None:
        from local_ai_infra.components.bridge import UPDATE_UNIT  # noqa: PLC0415

        job.log(f"request {rid} queued; starting {UPDATE_UNIT}")
        self.requests.start()
        result = self.requests.follow(rid, job.log, job.cancelled)
        if not result.get("ok"):
            raise LocalAIError(str(result.get("error") or "failed"), hint=result.get("hint"))
        job.set_result(**{k: v for k, v in result.items() if isinstance(v, str | int | bool)})

    def update(self, job: JobHandle, actor: str, component_id: str, *, version: str,
               fingerprint: str, reason: str, accept_license: bool) -> None:  # fmt: skip
        rid = self.requests.submit("update", actor, component_id, version=version,
                                   fingerprint=fingerprint, reason=reason,
                                   accept_license=accept_license)  # fmt: skip
        self._run(job, rid)

    def rollback(self, job: JobHandle, actor: str, component_id: str, reason: str) -> None:
        self._run(job, self.requests.submit("rollback", actor, component_id, reason=reason))


# -- view model ----------------------------------------------------------------------------------
def _short(value: Any) -> str:
    text = "" if value is None else str(value)
    if len(text) == 40 and all(c in "0123456789abcdef" for c in text):
        return text[:12]
    if text.startswith("sha256:"):
        return text[:19] + "…"
    return text or "-"


def _changelog(text: str | None) -> Markup | None:
    # core.markdown escapes the source; render_changelog keeps https links only.
    return Markup(render_changelog(text)) if text else None  # noqa: S704


def _https(url: str | None) -> str | None:
    return url if (url or "").startswith("https://") else None


def item_view(status: Status) -> dict[str, Any]:
    latest = status.latest
    candidates = []
    for cand in status.candidates:
        candidates.append({
            "version": cand.version, "short": _short(cand.version), "title": cand.title,
            "published": cand.published, "security": cand.security, "cves": cand.cves,
            "breaking": cand.breaking, "license_changed": cand.license_changed,
            "license_old": cand.license_old, "license_new": cand.license_new,
            "changelog_html": _changelog(cand.changelog),
            "changelog_url": _https(cand.changelog_url),
            "provenance": [u for u in cand.provenance if u.startswith("https://")],
            "integrity": cand.integrity, "size": cand.size_bytes, "size_delta": cand.size_delta,
            "files_changed": cand.files_changed[:30], "readme_diff": cand.readme_diff,
            "prerelease": cand.prerelease,
        })  # fmt: skip
    return {
        "id": status.component, "name": status.name, "kind": status.kind,
        "apply_mode": status.apply_mode, "current": status.current,
        "current_short": _short(status.current.version), "latest": latest,
        "latest_short": _short(latest.version) if latest else None,
        "candidates": candidates, "checked_at": status.checked_at,
        "attempted_at": status.attempted_at, "error": status.error,
        "security": any(c.security for c in status.candidates),
        "license_changed": bool(latest and latest.license_changed),
    }  # fmt: skip


def tabs_view(statuses: list[Status]) -> list[dict[str, Any]]:
    out = []
    for kind in KINDS:
        items = [item_view(s) for s in statuses if s.kind == kind]
        out.append({"key": kind, "label": gettext(KIND_LABELS[kind]), "rows": items,
                    "updates": sum(1 for i in items if i["latest"] is not None)})  # fmt: skip
    return out


def plan_view(plan: UpdatePlan) -> dict[str, Any]:
    cand = plan.candidate
    item = item_view(Status(plan.component, plan.name, plan.kind, plan.apply_mode,
                            plan.current, [cand]))  # fmt: skip
    return {"plan": plan, "item": item, "candidate": item["candidates"][0],
            "current_pin": plan.current.pin, "new_pin": cand.pin,
            "fingerprint": cand.fingerprint}  # fmt: skip


# -- routes ---------------------------------------------------------------------------------------
def register(  # noqa: PLR0915 - route table
    app: FastAPI,
    state: WebState,
    *,
    render: Callable[..., Response],
    confirm_page: Callable[..., Response | None],
    submit_job: Callable[..., str],
    port: ComponentsPort | None = None,
) -> None:
    register_nav("components", N_("Models & components"), PAGE, section="operations", order=15)
    app.state.components_port = port or HostComponentsPort(state.ctx)

    def components_port(request: Request) -> ComponentsPort:
        current: ComponentsPort = request.app.state.components_port
        return current

    def audit(request: Request, p: Principal, action: str, result: str = "ok", **kw: Any) -> None:
        state.audit.record(actor=p.user, action=action, result=result, ip=client_ip(request), **kw)

    def flash(p: Principal, kind: str, message: str) -> None:
        if p.session is not None:
            p.session.flash.append((kind, message))

    def valid_id(component_id: str) -> str:
        if not COMPONENT_ID_RE.match(component_id):
            raise HTTPException(400, gettext("invalid component id"))
        return component_id

    def load(request: Request) -> tuple[list[Status], str | None]:
        try:
            return components_port(request).statuses(), None
        except (LocalAIError, OSError) as exc:
            return [], exc.message if isinstance(exc, LocalAIError) else str(exc)

    def submit_check(request: Request, p: Principal) -> str:
        port_ = components_port(request)
        return submit_job(request, p, "components-check",
                          gettext("Check model and component updates"), port_.check)  # fmt: skip

    def submit_update(request: Request, p: Principal, plan: UpdatePlan, reason: str,
                      accept_license: bool) -> str:  # fmt: skip
        port_ = components_port(request)
        actor, cand = p.user, plan.candidate

        def work(job: JobHandle) -> None:
            port_.update(job, actor, plan.component, version=cand.version,
                         fingerprint=cand.fingerprint, reason=reason,
                         accept_license=accept_license)  # fmt: skip

        title = gettext("Update %(name)s to %(version)s", name=plan.name,
                        version=_short(cand.version))  # fmt: skip
        return submit_job(request, p, "components-update", title, work, target=plan.component,
                          version=cand.version, reason=reason,
                          license_accepted=accept_license)  # fmt: skip

    def checked_plan(request: Request, p: Principal, component_id: str, version: str | None,
                     form: dict[str, str]) -> tuple[UpdatePlan, str, bool]:  # fmt: skip
        """Re-plan and enforce fingerprint, blockers and license acceptance."""
        try:
            plan = components_port(request).plan(component_id, version)
        except LocalAIError as exc:
            audit(request, p, "components.update", "rejected", target=component_id,
                  error=exc.message)  # fmt: skip
            raise HTTPException(400, exc.message) from exc
        reason = form.get("reason", "").strip()[:MAX_REASON]
        accept = form.get("accept_license") == "1"
        problem = None
        if form.get("fingerprint") != plan.candidate.fingerprint:
            problem = gettext("the candidate changed since the review: review it again")
        elif not plan.allowed:
            problem = "; ".join(plan.blockers)
        elif plan.needs_license_acceptance and not accept:
            problem = gettext("the license changed: tick the acceptance checkbox to continue")
        if problem:
            audit(request, p, "components.update", "rejected", target=component_id,
                  version=plan.candidate.version, error=problem)  # fmt: skip
            raise HTTPException(400, problem)
        return plan, reason, accept

    # -- pages --------------------------------------------------------------------------------
    @app.get(PAGE, response_class=HTMLResponse)
    def components_page(request: Request, p: AdminDep, tab: str = "models") -> Response:
        statuses, error = load(request)
        tab = tab if tab in KINDS else "models"
        try:
            summary = components_port(request).summary()
        except (LocalAIError, OSError):
            summary = {}
        return render(request, "component_updates.html", p, page="components",
                      tabs=tabs_view(statuses), tab=tab, error=error, summary=summary)  # fmt: skip

    @app.get(PAGE + "/review", response_class=HTMLResponse)
    def components_review(request: Request, p: AdminDep, id: str = "",
                          version: str = "") -> Response:  # fmt: skip
        component_id = valid_id(id)
        try:
            plan = components_port(request).plan(component_id, version[:128] or None)
        except LocalAIError as exc:
            flash(p, "error", exc.message)
            return RedirectResponse(PAGE, status_code=303)
        return render(request, "component_review.html", p, page="components", rollback=False,
                      **plan_view(plan))  # fmt: skip

    @app.post(PAGE + "/check")
    def components_check(request: Request, p: CsrfDep) -> Response:
        jid = submit_check(request, p)
        return RedirectResponse(f"/admin/jobs/{jid}", status_code=303)

    @app.post(PAGE + "/update")
    async def components_update(request: Request, p: CsrfDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        component_id = valid_id(form.get("id", ""))
        try:
            plan, reason, accept = await run_in_threadpool(
                checked_plan, request, p, component_id, form.get("version") or None, form
            )
        except HTTPException as exc:
            flash(p, "error", str(exc.detail))
            target = f"{PAGE}/review?id={component_id}"
            return RedirectResponse(target, status_code=303)
        jid = submit_update(request, p, plan, reason, accept)
        return RedirectResponse(f"/admin/jobs/{jid}", status_code=303)

    @app.post(PAGE + "/rollback")
    async def components_rollback(request: Request, p: CsrfDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        component_id = valid_id(form.get("id", ""))
        try:
            plan = await run_in_threadpool(components_port(request).rollback_plan, component_id)
        except LocalAIError as exc:
            flash(p, "error", exc.message)
            return RedirectResponse(PAGE, status_code=303)
        if not plan.allowed:
            flash(p, "error", "; ".join(plan.blockers))
            return RedirectResponse(PAGE, status_code=303)
        page = confirm_page(
            request, p, form, title=gettext("Roll back %(name)s", name=plan.name),
            message=gettext("Restore the pin %(version)s of %(name)s?",
                            version=_short(plan.candidate.version), name=plan.name),
            detail=gettext("Same safe apply as an update: the pin is written to config.yaml "
                           "(configuration history), the component is reinstalled and restarted, "
                           "health checks run, and a failure keeps the current pin."),
            danger=True,
        )  # fmt: skip
        if page is not None:
            return page
        reason = form.get("reason", "").strip()[:MAX_REASON]
        port_, actor = components_port(request), p.user

        def work(job: JobHandle) -> None:
            port_.rollback(job, actor, component_id, reason)

        jid = submit_job(request, p, "components-rollback",
                         gettext("Roll back %(name)s", name=plan.name), work,
                         target=component_id)  # fmt: skip
        return RedirectResponse(f"/admin/jobs/{jid}", status_code=303)

    # -- JSON API -----------------------------------------------------------------------------
    @app.get(API)
    def api_components(request: Request, _p: AdminDep) -> Any:
        statuses, error = load(request)
        return {"summary": components_port(request).summary(), "error": error,
                "components": [s.to_dict() for s in statuses]}  # fmt: skip

    @app.get(API + "/{component_id}")
    def api_component(request: Request, _p: AdminDep, component_id: str,
                      version: str | None = None) -> Any:  # fmt: skip
        valid_id(component_id)
        statuses, _error = load(request)
        status = next((s for s in statuses if s.component == component_id), None)
        if status is None:
            raise HTTPException(404, gettext("unknown component"))
        plan = None
        if status.candidates:
            try:
                plan = components_port(request).plan(component_id, version).to_dict()
            except LocalAIError as exc:
                plan = {"error": exc.message}
        return {"component": status.to_dict(), "plan": plan}

    @app.post(API + "/check")
    def api_check(request: Request, p: CsrfDep) -> Any:
        return {"job": submit_check(request, p)}

    @app.post(API + "/{component_id}/update")
    async def api_update(request: Request, p: CsrfDep, component_id: str) -> Any:
        valid_id(component_id)
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body expected") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object expected")
        form = {"fingerprint": str(body.get("fingerprint", "")),
                "reason": str(body.get("reason", "")),
                "accept_license": "1" if body.get("accept_license") is True else ""}  # fmt: skip
        version = body.get("version")
        plan, reason, accept = await run_in_threadpool(
            checked_plan, request, p, component_id,
            str(version) if isinstance(version, str) else None, form)  # fmt: skip
        return {"job": submit_update(request, p, plan, reason, accept)}


__all__ = ["API", "PAGE", "ComponentsPort", "HostComponentsPort", "item_view", "register"]
