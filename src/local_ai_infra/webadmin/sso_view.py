"""Console page and JSON API "Identity provider (SSO)" (``/admin/sso``).

Settings of the chat's single sign-on (:class:`~local_ai_infra.settings.chat.SsoSettings`)
live in ``/etc/local-ai/chat/sso.yaml`` (:mod:`local_ai_infra.webchat.sso_config`); the
chat service re-reads the file when it changes. The client secret and the pull-sync
service-account secret are write-only (0600 files; "set / not set" only). The page offers:

* the settings form (claims, group mapping editor, local login / break-glass, MFA,
  provisioning, logout, HTTP/TLS options), validated as a whole before saving;
* "Test discovery": fetch the discovery document and the JWKS now (issuer, endpoints,
  algorithms, key ids) - no secret is shown;
* "Preview mapping": paste a sample ID-token payload (JSON, or a JWT whose signature is
  *not* checked) and see the resulting user name, e-mail, groups and refusal reason. The
  sample is never stored nor logged;
* the last pull-synchronization report and "Synchronize now";
* link / unlink of a chat account to an IdP identity (routes under ``/admin/chat-users``).

JSON API parity: ``GET|POST /admin/api/sso``, ``POST /admin/api/sso/{test,preview,sync}``,
``POST /admin/api/chat-users/<name>/sso/{link,unlink}``. CLI parity: ``local-ai chat sso``.
Every change is audited (``sso.*``) without secrets, tokens or the preview payload.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from local_ai_infra.core.errors import ConflictError, LocalAIError, UsageError
from local_ai_infra.i18n import N_, gettext, ngettext, translate_known
from local_ai_infra.settings.chat import SsoSettings
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, WebState, client_ip
from local_ai_infra.webadmin.navigation import register_nav
from local_ai_infra.webchat import jose
from local_ai_infra.webchat.sso import RelyingParty, SsoError, map_identity
from local_ai_infra.webchat.sso_config import (
    dump_settings,
    host_path,
    load_sso_settings,
    read_sync_report,
    save_sso_settings,
    secret_mode,
    secret_set,
    sso_settings_file,
    validation_text,
    write_secret,
)
from local_ai_infra.webchat.users import USERNAME_RE, ChatUserStore, split_external_id

Render = Callable[..., Response]
ConfirmPage = Callable[..., Response | None]

PAGE = "/admin/sso"
API = "/admin/api/sso"
USERS = "/admin/chat-users"
API_USERS = "/admin/api/chat-users"
TEXT = (
    "issuer",
    "client_id",
    "client_secret_file",
    "client_auth",
    "display_name",
    "base_url",
    "username_claim",
    "email_claim",
    "given_name_claim",
    "family_name_claim",
    "groups_claim",
    "roles_claim",
    "mfa",
    "provisioning",
    "ca_file",
)
BOOLS = (
    "enabled",
    "require_email_verified",
    "allow_unmapped",
    "link_existing_by_email",
    "allow_local_login",
    "request_acr_values",
    "userinfo",
    "allow_insecure_loopback",
)
LISTS = ("scopes", "default_groups", "break_glass_users", "required_acr", "mfa_amr", "allowed_algs")
NUMBERS = (
    "clock_skew_seconds",
    "reauth_max_age_seconds",
    "login_timeout_seconds",
    "http_timeout_seconds",
)
SYNC_TEXT = (
    "adapter",
    "client_id",
    "client_secret_file",
    "admin_url",
    "realm",
    "interval_minutes",
    "max_disable_ratio",
)
LOGOUT_BOOLS = ("rp_initiated", "backchannel")
MAX_PREVIEW = 65536


def split_list(text: str) -> list[str]:
    return [item for item in text.replace(",", " ").split() if item]


def parse_mapping(text: str) -> dict[str, list[str]]:
    """``idp-group = local1 local2`` per line (``#`` comments, blank lines ignored)."""
    mapping: dict[str, list[str]] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, targets = line.rpartition("=")
        if not sep or not name.strip():
            raise UsageError(f"group mapping line {number}: expected 'idp-group = local-group'")
        mapping.setdefault(name.strip(), []).extend(split_list(targets))
    return mapping


def mapping_text(mapping: Mapping[str, Any]) -> str:
    return "\n".join(f"{key} = {' '.join(value)}" for key, value in sorted(mapping.items()))


def settings_from_form(form: Mapping[str, str], current: SsoSettings) -> SsoSettings:
    data = dump_settings(current)
    for key in TEXT:
        if key in form:
            value = form[key].strip()
            data[key] = (value or None) if key == "ca_file" else value
    for key in BOOLS:
        data[key] = form.get(key) == "1"
    for key in LISTS:
        if key in form:
            data[key] = split_list(form[key])
    for key in NUMBERS:
        if form.get(key, "").strip():
            data[key] = form[key].strip()
    if "group_mapping" in form:
        data["group_mapping"] = parse_mapping(form["group_mapping"])
    for key in SYNC_TEXT:
        if f"sync.{key}" in form:
            data["sync"][key] = form[f"sync.{key}"].strip()
    for key in LOGOUT_BOOLS:
        data["logout"][key] = form.get(f"logout.{key}") == "1"
    return SsoSettings.model_validate(data)


def settings_from_json(body: Mapping[str, Any], current: SsoSettings) -> SsoSettings:
    data = dump_settings(current)
    for key, value in body.items():
        if key in (
            "confirm",
            "client_secret",
            "clear_client_secret",
            "sync_secret",
            "clear_sync_secret",
        ):
            continue
        if key in ("sync", "logout"):
            if not isinstance(value, dict):
                raise HTTPException(400, f'"{key}" must be an object')
            data[key].update(value)
        elif key in data:
            data[key] = value
        else:
            raise HTTPException(400, f"unknown setting {key!r}")
    return SsoSettings.model_validate(data)


class SsoAdmin:
    """Operations shared by the page, the JSON API (and mirrored by the CLI)."""

    def __init__(self, state: WebState) -> None:
        self.state = state
        self.paths = state.ctx.paths
        self.store = ChatUserStore(self.paths)

    def base(self) -> SsoSettings:
        try:
            return self.state.ctx.settings.chat.sso
        except (LocalAIError, AttributeError):
            return SsoSettings()

    def current(self) -> tuple[SsoSettings | None, str | None]:
        try:
            return load_sso_settings(self.paths, self.base()), None
        except LocalAIError as exc:
            return None, exc.message

    def transport(self) -> Any:
        return getattr(self.state, "sso_transport", None)

    def public_base(self, settings: SsoSettings) -> str | None:
        if settings.base_url:
            return settings.base_url.rstrip("/") + "/"
        try:
            return self.state.ctx.settings.chat.public_url(self.state.settings.server_names()[0])
        except (LocalAIError, IndexError, AttributeError):
            return None

    def view(self) -> dict[str, Any]:
        settings, error = self.current()
        shown = settings or SsoSettings()
        base = self.public_base(shown)
        client_secret = host_path(self.paths, shown.client_secret_file or "/nonexistent")
        sync_secret = host_path(self.paths, shown.sync.client_secret_file)
        return {
            "settings": dump_settings(settings) if settings else None,
            "error": error,
            "settings_file": str(sso_settings_file(self.paths)),
            "client_secret": {
                "path": shown.client_secret_file,
                "set": secret_set(client_secret),
                "mode": secret_mode(client_secret),
            },
            "sync_secret": {
                "path": shown.sync.client_secret_file,
                "set": secret_set(sync_secret),
                "mode": secret_mode(sync_secret),
            },
            "redirect_uri": f"{base}_auth/sso/callback" if base else None,
            "post_logout_redirect_uri": f"{base}_auth/login" if base else None,
            "backchannel_logout_uri": f"{base}_auth/sso/backchannel-logout" if base else None,
            "last_sync": read_sync_report(self.paths),
            "sso_users": self.sso_users(),
        }

    def sso_users(self) -> int:
        try:
            return sum(1 for u in self.store.all() if u.is_sso)
        except LocalAIError:
            return 0

    def save(self, settings: SsoSettings, secrets: Mapping[str, str | None]) -> None:
        """``secrets``: ``client`` / ``sync`` -> new value, or ``None`` to clear."""
        with self.state.ctx.transaction("web-sso") as tx:
            save_sso_settings(tx, self.paths, settings)
            if "client" in secrets:
                write_secret(
                    tx, host_path(self.paths, settings.client_secret_file), secrets["client"]
                )
            if "sync" in secrets:
                write_secret(
                    tx, host_path(self.paths, settings.sync.client_secret_file), secrets["sync"]
                )

    def test(self, settings: SsoSettings) -> dict[str, Any]:
        if not settings.issuer:
            raise UsageError(N_("set the issuer first"))
        try:
            return RelyingParty(settings, self.paths, transport=self.transport()).test()
        except SsoError as exc:
            return {"ok": False, "error": exc.reason, "message": exc.message}

    def preview(self, settings: SsoSettings, sample: str) -> dict[str, Any]:
        """Mapping of a sample payload (signature NOT checked; never stored nor logged)."""
        if len(sample) > MAX_PREVIEW:
            raise UsageError(N_("the sample is too large"))
        try:
            claims = jose.decode_unverified_payload(sample)
        except jose.JoseError as exc:
            raise UsageError(f"cannot read the sample: {exc.reason}") from exc
        identity = map_identity(settings, claims)
        try:
            existing = set(self.store.load_groups())
        except LocalAIError:
            existing = set()
        missing = [g for g in identity.groups if g not in existing]
        return {"claims": sorted(claims), **identity.public(), "missing_groups": missing}

    def sync(self, settings: SsoSettings, actor: str, ip: str | None) -> dict[str, Any]:
        from local_ai_infra.webchat.sso_sync import run_sync  # noqa: PLC0415

        def audit(action: str, result: str, details: dict[str, Any]) -> None:
            self.state.audit.record(actor=actor, action=action, result=result, ip=ip, **details)

        return run_sync(
            self.state.ctx, settings, transport=self.transport(), audit=audit, trigger="console"
        )

    def link(self, name: str, subject: str, issuer: str | None) -> Any:
        settings, error = self.current()
        iss = (issuer or (settings.issuer if settings else "")).strip()
        if not iss:
            raise UsageError(error or N_("configure the issuer first (or give one)"))
        with self.state.ctx.transaction("web-sso-link") as tx:
            return self.store.sso_link(tx, name, iss, subject.strip())

    def unlink(self, name: str) -> Any:
        with self.state.ctx.transaction("web-sso-unlink") as tx:
            return self.store.sso_unlink(tx, name)


def _secret_changes(values: Mapping[str, Any]) -> dict[str, str | None]:
    changes: dict[str, str | None] = {}
    for key, field in (("client", "client_secret"), ("sync", "sync_secret")):
        if values.get(f"clear_{field}") in ("1", True):
            changes[key] = None
        elif isinstance(values.get(field), str) and values[field].strip():
            changes[key] = values[field]
    return changes


def _secret_action(changes: Mapping[str, str | None], key: str) -> str | None:
    if key not in changes:
        return None
    return "cleared" if changes[key] is None else "replaced"


def _changed_keys(before: SsoSettings | None, after: SsoSettings) -> list[str]:
    old = dump_settings(before) if before else {}
    new = dump_settings(after)
    keys = []
    for key, value in new.items():
        if isinstance(value, dict) and key in ("sync", "logout"):
            keys += [f"{key}.{k}" for k, v in value.items() if old.get(key, {}).get(k) != v]
        elif old.get(key) != value:
            keys.append(key)
    return keys


def register(  # noqa: PLR0915 - route table
    app: FastAPI, state: WebState, *, render: Render, confirm_page: ConfirmPage
) -> SsoAdmin:
    register_nav("sso", N_("Identity provider (SSO)"), PAGE, section="access", order=20)
    ops = SsoAdmin(state)

    def audit(request: Request, p: Principal, action: str, result: str = "ok", **kw: Any) -> None:
        state.audit.record(actor=p.user, action=action, result=result, ip=client_ip(request), **kw)

    def flash(p: Principal, kind: str, message: str) -> None:
        if p.session is not None:
            p.session.flash.append((kind, message))

    def invalid_settings(error: str | None) -> str:
        if error:
            return gettext("Invalid single sign-on settings: %(error)s", error=error)
        return gettext("Invalid single sign-on settings.")

    def back(path: str = PAGE) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    def page(request: Request, p: Principal, **extra: Any) -> Response:
        data = ops.view()
        shown = data["settings"] or dump_settings(SsoSettings())
        context: dict[str, Any] = {"test": None, "preview": None, **data, **extra}
        mapping = mapping_text(shown.get("group_mapping", {}))
        return render(request, "sso.html", p, page="sso", s=shown, mapping=mapping, **context)

    async def form_of(request: Request) -> dict[str, str]:
        form = await request.form()
        return {k: str(v) for k, v in form.items() if isinstance(v, str)}

    async def apply(
        request: Request,
        p: Principal,
        build: Callable[[SsoSettings], SsoSettings],
        values: Mapping[str, Any],
    ) -> str | None:
        before, _ = ops.current()
        secrets = _secret_changes(values)
        try:
            settings = build(before or SsoSettings())
            await run_in_threadpool(ops.save, settings, secrets)
        except ValidationError as exc:
            error = validation_text(exc)
        except (LocalAIError, OSError) as exc:
            error = (
                exc.message
                if isinstance(exc, LocalAIError)
                else (
                    f"{exc.strerror}: check the ownership of {sso_settings_file(ops.paths).parent}"
                )
            )
        else:
            audit(
                request,
                p,
                "sso.update",
                changed=_changed_keys(before, settings),
                enabled=settings.enabled,
                client_credential=_secret_action(secrets, "client"),
                sync_credential=_secret_action(secrets, "sync"),
            )
            return None
        audit(request, p, "sso.update", "failed", error=error[:500])
        return error

    # -- page -----------------------------------------------------------------------------------
    @app.get(PAGE, response_class=HTMLResponse)
    def sso_page(request: Request, p: AdminDep) -> Response:
        return page(request, p)

    @app.post(PAGE)
    async def sso_save(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        try:
            error = await apply(request, p, lambda cur: settings_from_form(form, cur), form)
        except UsageError as exc:
            error = translate_known(exc.message)
        if error:
            flash(p, "error", gettext("Single sign-on settings not saved: %(error)s", error=error))
        else:
            flash(p, "ok", gettext("Single sign-on settings saved. The chat service applies "
                                   "them at the next request (no restart)."))  # fmt: skip
        return back()

    @app.post(PAGE + "/test", response_class=HTMLResponse)
    async def sso_test(request: Request, p: CsrfDep) -> Response:
        settings, error = ops.current()
        if settings is None:
            flash(p, "error", invalid_settings(error))
            return back()
        try:
            result = await run_in_threadpool(ops.test, settings)
        except UsageError as exc:
            flash(p, "error", translate_known(exc.message))
            return back()
        audit(
            request,
            p,
            "sso.test",
            "ok" if result.get("ok") else "failed",
            issuer=settings.issuer,
            error=result.get("error"),
        )
        return page(request, p, test=result)

    @app.post(PAGE + "/preview", response_class=HTMLResponse)
    async def sso_preview(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        settings, error = ops.current()
        if settings is None:
            flash(p, "error", invalid_settings(error))
            return back()
        sample = form.get("sample", "")
        try:
            result = ops.preview(settings, sample)
        except UsageError as exc:
            return page(request, p, preview={"error": translate_known(exc.message)})
        return page(request, p, preview=result)

    @app.post(PAGE + "/sync")
    async def sso_sync_now(request: Request, p: CsrfDep) -> Response:
        settings, error = ops.current()
        if settings is None:
            flash(p, "error", invalid_settings(error))
            return back()
        report = await run_in_threadpool(ops.sync, settings, p.user, client_ip(request))
        if report["ok"]:
            flash(
                p,
                "ok",
                gettext(
                    "Synchronization done: %(checked)s, %(changes)s, %(errors)s.",
                    checked=ngettext("%(num)d account checked", "%(num)d accounts checked",
                                     int(report["checked"])),
                    changes=ngettext("%(num)d change", "%(num)d changes", len(report["changes"])),
                    errors=ngettext("%(num)d error", "%(num)d errors", len(report["errors"])),
                ),
            )  # fmt: skip
        else:
            flash(p, "error", gettext("Synchronization failed: %(error)s", error=report["error"]))
        return back()

    # -- link / unlink (chat user pages) ----------------------------------------------------
    def user_or_404(name: str) -> Any:
        user = ops.store.get(name) if USERNAME_RE.match(name) else None
        if user is None:
            raise HTTPException(404, "no such chat user")
        return user

    @app.post(USERS + "/{name}/sso/{action}")
    async def chat_user_sso(request: Request, name: str, action: str, p: CsrfDep) -> Response:
        if action not in ("link", "unlink"):
            raise HTTPException(404, "not found")
        user_or_404(name)
        form = await form_of(request)
        if action == "link":
            title = gettext("Link %(user)s", user=name)
            message = gettext(
                "Link %(user)s to the IdP subject %(subject)s? Its local password and pending "
                "links are removed: it will sign in with single sign-on only.",
                user=name, subject=repr(form.get("subject", "")[:80]),
            )  # fmt: skip
        else:
            title = gettext("Unlink %(user)s", user=name)
            message = gettext(
                "Unlink %(user)s from its IdP identity? It becomes a local account without "
                "password (send it a password-reset link).",
                user=name,
            )
        confirm = confirm_page(request, p, form, title=title, message=message, danger=True)
        if confirm is not None:
            return confirm
        try:
            if action == "link":
                user = await run_in_threadpool(
                    ops.link, name, form.get("subject", ""), form.get("issuer") or None
                )
                audit(request, p, "chat-user.sso-link", target=name, external_id=user.external_id)
            else:
                await run_in_threadpool(ops.unlink, name)
                audit(request, p, "chat-user.sso-unlink", target=name)
        except LocalAIError as exc:
            audit(request, p, f"chat-user.sso-{action}", "failed", target=name, error=exc.message)
            flash(p, "error", translate_known(exc.message))
            return back(f"{USERS}/{name}")
        if action == "link":
            done = gettext("Chat user %(user)s linked to the single sign-on identity.", user=name)
        else:
            done = gettext(
                "Chat user %(user)s unlinked from the single sign-on identity.", user=name
            )
        flash(p, "ok", done)
        return back(f"{USERS}/{name}")

    # -- JSON API -------------------------------------------------------------------------------
    async def body_of(request: Request, *, confirm: bool = True) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        if confirm and body.get("confirm") is not True:
            raise HTTPException(400, 'mutating API calls require "confirm": true')
        return body

    @app.get(API)
    def api_sso(_p: AdminDep) -> Any:
        return ops.view()

    @app.post(API)
    async def api_sso_update(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        error = await apply(request, p, lambda cur: settings_from_json(body, cur), body)
        if error:
            raise HTTPException(400, error)
        return ops.view()

    @app.post(API + "/test")
    async def api_sso_test(request: Request, p: CsrfDep) -> Any:
        settings, error = ops.current()
        if settings is None:
            raise HTTPException(400, error or "invalid settings")
        try:
            result = await run_in_threadpool(ops.test, settings)
        except UsageError as exc:
            raise HTTPException(400, exc.message) from exc
        audit(
            request,
            p,
            "sso.test",
            "ok" if result.get("ok") else "failed",
            issuer=settings.issuer,
            error=result.get("error"),
        )
        return result

    @app.post(API + "/preview")
    async def api_sso_preview(request: Request, _p: CsrfDep) -> Any:
        body = await body_of(request, confirm=False)
        settings, error = ops.current()
        if settings is None:
            raise HTTPException(400, error or "invalid settings")
        sample = body.get("token")
        if sample is None and isinstance(body.get("claims"), dict):
            sample = json.dumps(body["claims"])
        if not isinstance(sample, str):
            raise HTTPException(400, 'give "claims" (object) or "token" (string)')
        try:
            return ops.preview(settings, sample)
        except UsageError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.post(API + "/sync")
    async def api_sso_sync(request: Request, p: CsrfDep) -> Any:
        await body_of(request)
        settings, error = ops.current()
        if settings is None:
            raise HTTPException(400, error or "invalid settings")
        return await run_in_threadpool(ops.sync, settings, p.user, client_ip(request))

    @app.post(API_USERS + "/{name}/sso/{action}")
    async def api_chat_user_sso(request: Request, name: str, action: str, p: CsrfDep) -> Any:
        if action not in ("link", "unlink"):
            raise HTTPException(404, "not found")
        user_or_404(name)
        body = await body_of(request)
        try:
            if action == "link":
                subject = body.get("subject")
                issuer = body.get("issuer")
                if not isinstance(subject, str) or (
                    issuer is not None and not isinstance(issuer, str)
                ):
                    raise HTTPException(400, '"subject" (and optional "issuer") must be strings')
                user = await run_in_threadpool(ops.link, name, subject, issuer)
            else:
                user = await run_in_threadpool(ops.unlink, name)
        except LocalAIError as exc:
            audit(request, p, f"chat-user.sso-{action}", "failed", target=name, error=exc.message)
            status = 409 if isinstance(exc, ConflictError) else 400
            raise HTTPException(status, exc.message) from exc
        audit(request, p, f"chat-user.sso-{action}", target=name, external_id=user.external_id)
        return {"user": user.public()}

    return ops


def sso_user_view(user: Any) -> dict[str, Any]:
    """IdP fields of a chat user for the console (issuer and subject split)."""
    if not user.external_id:
        return {"issuer": None, "subject": None}
    issuer, subject = split_external_id(user.external_id)
    return {"issuer": issuer, "subject": subject}
