"""Console page and JSON API of the outgoing e-mail settings (``/admin/smtp``).

Settings live in ``/etc/local-ai/smtp.yaml`` and the password, write-only, in
``/etc/local-ai/secrets/smtp.password`` (0600) — see :mod:`local_ai_infra.notify`. The page
never displays the password: it shows "set / not set" and accepts a new value or a clear.
"Send a test e-mail" reports success or the exact failure (never silently), audited.

The ``alerts`` section (recipients and CVE alert policy, :mod:`local_ai_infra.notify.cve`) is
edited on the same page (``POST /admin/smtp/alerts``, ``/admin/api/smtp/alerts``); "Send test
CVE alert" sends a clearly marked fake finding to every recipient.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n import N_, get_language, gettext
from local_ai_infra.notify import chat as notify_chat
from local_ai_infra.notify import cve as notify_cve
from local_ai_infra.notify.settings import (
    AlertSettings,
    SmtpSettings,
    load_alert_settings,
    load_smtp_settings,
    save_alert_settings,
    save_smtp_settings,
    set_smtp_password,
    smtp_password_file,
    smtp_password_set,
    smtp_settings_file,
)
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, WebState, client_ip
from local_ai_infra.webadmin.navigation import register_nav

PAGE = "/admin/smtp"
API = "/admin/api/smtp"
FIELDS = ("enabled", "host", "port", "security", "username", "from_address", "from_name",
          "reply_to", "timeout", "verify_tls", "ca_file")  # fmt: skip


def _validation_text(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in err['loc']) or 'smtp'}: {err['msg']}" for err in exc.errors()
    )


def _from_form(form: dict[str, str], current: SmtpSettings) -> SmtpSettings:
    data = current.model_dump()
    for key in FIELDS:
        if key in ("enabled", "verify_tls"):
            data[key] = form.get(key) == "1"
        elif key in form:
            data[key] = form[key].strip() or (None if key == "ca_file" else "")
    return SmtpSettings.model_validate(data)


def _alerts_from(values: dict[str, Any], current: AlertSettings) -> AlertSettings:
    """Merge form/JSON values into the alert settings (absent keys keep their value)."""
    data = current.model_dump()
    cve = data["cve"]
    if "recipients" in values:
        raw = values["recipients"]
        data["recipients"] = (
            [r for r in str(raw).replace(",", "\n").splitlines()] if isinstance(raw, str)
            else list(raw or [])
        )  # fmt: skip
    if "cve_enabled" in values:
        choice = values["cve_enabled"]
        cve["enabled"] = {"auto": None, "on": True, "off": False}.get(str(choice), choice)
    for key in ("min_severity", "digest", "max_per_day", "include_model_findings"):
        if key in values:
            cve[key] = values[key]
    return AlertSettings.model_validate(data)


def register(  # noqa: PLR0915 - route table
    app: FastAPI, state: WebState, *, render: Callable[..., Response]
) -> None:
    register_nav("smtp", N_("E-mail (SMTP)"), PAGE, section="settings", order=10)
    etc = state.ctx.paths.etc

    def audit(request: Request, p: Principal, action: str, result: str = "ok", **kw: Any) -> None:
        state.audit.record(actor=p.user, action=action, result=result, ip=client_ip(request), **kw)

    def flash(p: Principal, kind: str, message: str) -> None:
        if p.session is not None:
            p.session.flash.append((kind, message))

    def current() -> tuple[SmtpSettings | None, str | None]:
        try:
            return load_smtp_settings(etc), None
        except LocalAIError as exc:
            return None, exc.message

    def view() -> dict[str, Any]:
        settings, error = current()
        return {
            "settings": settings.model_dump() if settings else None,
            "error": error,
            "password_set": smtp_password_set(etc),
            "settings_file": str(smtp_settings_file(etc)),
            "password_file": str(smtp_password_file(etc)),
            **alerts_view(),
        }

    def alerts_view() -> dict[str, Any]:
        try:
            alerts = load_alert_settings(etc)
        except LocalAIError as exc:
            return {"alerts": None, "alerts_error": exc.message, "admin_alert_addresses": 0}
        return {
            "alerts": alerts.model_dump(),
            "alerts_error": None,
            "admin_alert_addresses": len(notify_cve.admin_addresses(state.ctx.paths)),
            "cve_alerts": notify_cve.status(state.ctx),
        }

    async def apply_alerts(request: Request, p: Principal, values: dict[str, Any]) -> str | None:
        error: str | None = None
        try:
            try:
                base = load_alert_settings(etc)
            except LocalAIError:
                base = AlertSettings()
            alerts = _alerts_from(values, base)

            def write() -> None:
                with state.ctx.transaction("web-smtp-alerts") as tx:
                    save_alert_settings(tx, etc, alerts)

            await run_in_threadpool(write)
        except ValidationError as exc:
            error = _validation_text(exc)
        except (LocalAIError, OSError) as exc:
            error = exc.message if isinstance(exc, LocalAIError) else str(exc)
        audit(request, p, "smtp.alerts-update", "failed" if error else "ok", error=error)
        return error

    async def test_cve(request: Request, p: Principal) -> str | None:
        try:
            await run_in_threadpool(
                lambda: notify_cve.send_test_alert(state.ctx, actor=p.user or "-")
            )
        except LocalAIError as exc:
            return exc.message  # audited by send_test_alert when a send was attempted
        return None

    def save(settings: SmtpSettings, password: str | None, clear: bool) -> None:
        with state.ctx.transaction("web-smtp") as tx:
            save_smtp_settings(tx, etc, settings)
            if clear:
                set_smtp_password(tx, etc, None)
            elif password:
                set_smtp_password(tx, etc, password)

    async def apply(
        request: Request, p: Principal, values: dict[str, str], password: str | None, clear: bool
    ) -> str | None:
        """Validate and save; returns the error text (``None`` = saved)."""
        base, error = current()
        if base is None:
            base = SmtpSettings()
        try:
            settings = _from_form(values, base)
            await run_in_threadpool(save, settings, password, clear)
        except ValidationError as exc:
            error = _validation_text(exc)
        except (LocalAIError, OSError) as exc:
            error = exc.message if isinstance(exc, LocalAIError) else (
                f"{exc.strerror}: run 'sudo local-ai web setup' to fix the ownership of "
                f"{etc} or edit {smtp_settings_file(etc)} as root")  # fmt: skip
        else:
            error = None
        audit(request, p, "smtp.update", "failed" if error else "ok", error=error,
              password_changed=bool(password) or clear)  # fmt: skip
        return error

    async def test(request: Request, p: Principal, to: str) -> str | None:
        try:
            lang = get_language()  # the acting admin's language
            await run_in_threadpool(lambda: notify_chat.send_test(state.ctx, to, lang=lang))
        except LocalAIError as exc:
            audit(request, p, "smtp.test", "error", target=to[:254], error=exc.message)
            return exc.message
        audit(request, p, "smtp.test", target=to[:254])
        return None

    @app.get(PAGE, response_class=HTMLResponse)
    def smtp_page(request: Request, p: AdminDep) -> Response:
        return render(request, "smtp.html", p, page="smtp", **view())

    @app.post(PAGE)
    async def smtp_save(request: Request, p: CsrfDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        password = form.get("password") or None
        error = await apply(request, p, form, password, form.get("clear_password") == "1")
        if error:
            flash(p, "error", gettext("SMTP settings not saved: %(error)s", error=error))
        else:
            flash(p, "ok", gettext("SMTP settings saved."))
        return RedirectResponse(PAGE, status_code=303)

    @app.post(PAGE + "/test")
    async def smtp_test(request: Request, p: CsrfDep) -> Response:
        form = await request.form()
        to = str(form.get("to") or "").strip()
        error = await test(request, p, to)
        message = (
            gettext("Test e-mail NOT sent: %(error)s", error=error)
            if error
            else gettext("Test e-mail sent to %(to)s.", to=to)
        )
        flash(p, "error" if error else "ok", message)
        return RedirectResponse(PAGE, status_code=303)

    @app.post(PAGE + "/alerts")
    async def smtp_alerts(request: Request, p: CsrfDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items() if isinstance(v, str)}
        values: dict[str, Any] = {
            "recipients": form.get("recipients", ""),
            "cve_enabled": form.get("cve_enabled", "auto"),
            "min_severity": form.get("min_severity", "high"),
            "digest": form.get("digest") == "1",
            "max_per_day": form.get("max_per_day") or "6",
            "include_model_findings": form.get("include_model_findings") == "1",
        }
        error = await apply_alerts(request, p, values)
        if error:
            flash(p, "error", gettext("Alert settings not saved: %(error)s", error=error))
        else:
            flash(p, "ok", gettext("Alert settings saved."))
        return RedirectResponse(PAGE + "#alerts", status_code=303)

    @app.post(PAGE + "/test-cve")
    async def smtp_test_cve(request: Request, p: CsrfDep) -> Response:
        form = await request.form()
        back = "/admin/security" if form.get("back") == "/admin/security" else PAGE + "#alerts"
        error = await test_cve(request, p)
        flash(p, "error" if error else "ok",
              gettext("Test CVE alert NOT sent: %(error)s", error=error) if error
              else gettext("Test CVE alert sent."))  # fmt: skip
        return RedirectResponse(back, status_code=303)

    async def body_of(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict) or body.get("confirm") is not True:
            raise HTTPException(400, 'a JSON object with "confirm": true is required')
        return body

    @app.get(API)
    def api_smtp(_p: AdminDep) -> Any:
        return view()

    @app.post(API)
    async def api_smtp_update(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        values: dict[str, str] = {}
        for key in FIELDS:
            if key in body:
                value = body[key]
                if key in ("enabled", "verify_tls"):
                    values[key] = "1" if value is True else ""
                else:
                    values[key] = "" if value is None else str(value)
        base, _ = current()
        for key in ("enabled", "verify_tls"):  # absent booleans keep their value
            if key not in body and base is not None:
                values[key] = "1" if getattr(base, key) else ""
        password = body.get("password")
        if password is not None and not isinstance(password, str):
            raise HTTPException(400, '"password" must be a string')
        error = await apply(request, p, values, password, body.get("clear_password") is True)
        if error:
            raise HTTPException(400, error)
        return view()

    @app.post(API + "/test")
    async def api_smtp_test(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        to = str(body.get("to", "")).strip()
        error = await test(request, p, to)
        if error:
            raise HTTPException(502, f"test e-mail not sent: {error}")
        return {"sent": True, "to": to}

    @app.get(API + "/alerts")
    def api_alerts(_p: AdminDep) -> Any:
        return alerts_view()

    @app.post(API + "/alerts")
    async def api_alerts_update(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        values = {k: v for k, v in body.items() if k != "confirm"}
        if isinstance(values.get("cve"), dict):  # nested form, as in smtp.yaml
            nested = values.pop("cve")
            values.update({("cve_enabled" if k == "enabled" else k): v for k, v in nested.items()})
        error = await apply_alerts(request, p, values)
        if error:
            raise HTTPException(400, error)
        return alerts_view()

    @app.post(API + "/test-cve")
    async def api_test_cve(request: Request, p: CsrfDep) -> Any:
        await body_of(request)
        error = await test_cve(request, p)
        if error:
            raise HTTPException(502, f"test CVE alert not sent: {error}")
        return {"sent": True}
