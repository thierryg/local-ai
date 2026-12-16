"""Credentials page of the console (``/admin/credentials``, ``/admin/api/credentials``).

One place that lists every credential local-ai stores or reads, with the actions an
administrator may take. Secret values are never displayed back: a new secret is shown once
at creation (personal and client tokens), file-based secrets are write-only (replace or
clear), service secrets are rotated in place and their consumers restarted.

Inventory (see ``docs/administration/credentials.md``):

1. Console administrators (``/etc/local-ai/web/admins.json``, Argon2id) and their second
   factor (``admins-mfa.json``; reset by another admin).
2. Chat users and their personal API tokens (``/admin/chat-users`` for the accounts).
3. Client API tokens (``api-tokens.json`` records without an owner).
4. Service tokens: the chat gateway token(s) and the installer bootstrap token
   (``/etc/local-ai/tokens/api.token``, also the runtimes' own API key).
5. Integration secrets read by the code: Hugging Face token, NVD API key, GitHub token
   (replaceable); Grafana admin password and the console session key (status only).
6. TLS private keys: never exposed here (Certificates page).
"""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from local_ai_infra.core.errors import ConflictError, LocalAIError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.i18n import N_, gettext, translate_known
from local_ai_infra.webadmin import security
from local_ai_infra.webadmin.admin_mfa import AdminMfaStore
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, WebState, client_ip
from local_ai_infra.webadmin.chat_users_view import ChatAdmin, ConfirmPage, Render
from local_ai_infra.webadmin.jobs import JobHandle
from local_ai_infra.webadmin.stores import (
    PUBLIC_SCOPES,
    USERNAME_RE,
    session_key_file,
)
from local_ai_infra.webchat.frontends.base import CHAT_UNIT, GATEWAY_CLIENT, GATEWAY_SCOPE
from local_ai_infra.webchat.gateway import gateway_token_file, rotate_gateway_token
from local_ai_infra.webchat.personal_tokens import owner_of

BASE = "/admin/credentials"
API = "/admin/api/credentials"
API_UNIT = "local-ai-api.service"
MAX_SECRET_LENGTH = 4096

Translate = Callable[[str], str]
"""Translation of the labels of a credential row: :func:`same` for the JSON API (English,
machine clients), :func:`~local_ai_infra.i18n.translate_known` for the HTML page (labels
are marked ``N_``; paths and unit names pass through unchanged)."""


def same(text: str) -> str:
    return text


@dataclass(frozen=True)
class SecretFile:
    """A file-based secret local-ai reads (never displayed back). ``name``, ``purpose``,
    ``used_by`` and ``note`` are English (``N_``-marked), translated where shown."""

    id: str
    name: str
    purpose: str
    path: Path
    used_by: str
    replaceable: bool
    note: str = ""


def file_status(path: Path) -> dict[str, Any]:
    """``set``, mode, owner uid/gid and last modification of a secret file (never its value)."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return {"set": False, "modified": None, "mode": None}
    except OSError as exc:
        return {"set": None, "modified": None, "mode": None, "error": exc.strerror}
    return {
        "set": st.st_size > 0,
        "modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime)),
        "mode": f"{stat.S_IMODE(st.st_mode):04o}",
        "uid": st.st_uid,
        "gid": st.st_gid,
    }


def integration_secrets(state: WebState) -> list[SecretFile]:
    ctx = state.ctx
    etc = ctx.paths.etc
    nvd = "/etc/local-ai/security/nvd-api-key"
    github = "/etc/local-ai/security/github-token"
    try:
        from local_ai_infra.security.config import load_sources  # noqa: PLC0415

        sources = load_sources(etc)
        nvd = str(sources.get("nvd", {}).get("api_key_file") or nvd)
        github = str(sources.get("ghsa", {}).get("token_file") or github)
    except (LocalAIError, OSError, AttributeError, ImportError):
        pass

    def host(path: str) -> Path:
        return ctx.paths.host(path) if path.startswith("/") else Path(path)

    return [
        SecretFile("hf-token", N_("Hugging Face token"), N_("Download gated models"),
                   etc / "tokens" / "hf_token",
                   N_("local-ai models install (HF_TOKEN overrides it)"), True),
        SecretFile("nvd-api-key", N_("NVD API key"), N_("Faster CVE lookups (NVD API 2.0)"),
                   host(nvd), N_("local-ai security scan (NVD_API_KEY overrides it)"), True),
        SecretFile("github-token", N_("GitHub token"), N_("GitHub Security Advisories rate limit"),
                   host(github), N_("local-ai security scan (GITHUB_TOKEN overrides it)"), True),
        SecretFile("smtp-password", N_("SMTP password"), N_("Sending invitation and reset e-mails"),
                   etc / "secrets" / "smtp.password", "local-ai-web.service (/admin/smtp)", True),
        SecretFile("grafana-admin", N_("Grafana admin password"), N_("Grafana 'admin' account"),
                   etc / "tokens" / "grafana-admin", N_("Grafana (monitoring stack)"), False,
                   N_("Grafana keeps its own hash after the first start: change it in Grafana "
                      "(grafana-cli admin reset-admin-password), then update this file as "
                      "root.")),
        SecretFile("session-key", N_("Console session key"), N_("Signs console session cookies"),
                   session_key_file(ctx.paths), "local-ai-web.service", False,
                   N_("Rotate as root: delete the file, run 'local-ai web setup', restart "
                      "local-ai-web (every admin is signed out).")),
        *_sso_secrets(state),
    ]  # fmt: skip


def _sso_secrets(state: WebState) -> list[SecretFile]:
    """Client secrets of the chat's single sign-on (paths from the effective settings)."""
    from local_ai_infra.settings.chat import SsoSettings  # noqa: PLC0415
    from local_ai_infra.webchat.sso_config import host_path, load_sso_settings  # noqa: PLC0415

    paths = state.ctx.paths
    try:
        sso = load_sso_settings(paths, state.ctx.settings.chat.sso)
    except (LocalAIError, OSError, AttributeError):
        sso = SsoSettings()
    client = sso.client_secret_file or SsoSettings().client_secret_file
    return [
        SecretFile("chat-sso-client-secret", N_("Chat SSO client secret"),
                   N_("OpenID Connect client of the chat at the IdP"), host_path(paths, client),
                   N_("local-ai-chat.service (/admin/sso; read at each sign-in)"), True),
        SecretFile("chat-sso-sync-secret", N_("Chat SSO sync secret"),
                   N_("Service account of the SSO pull synchronization"),
                   host_path(paths, sso.sync.client_secret_file),
                   "local-ai-chat.service, local-ai chat sso sync (/admin/sso)", True),
    ]  # fmt: skip


# Gateway clients of the chat front ends (``webchat/frontends/*.GATEWAY_CLIENT``).
GATEWAY_USERS: dict[str, str] = {
    GATEWAY_CLIENT: N_("local-ai-chat.service (built-in chat)"),
    "chat-gateway-openwebui": "local-ai-openwebui.service (Open WebUI)",
    "chat-gateway-librechat": "local-ai-librechat.service (LibreChat)",
}

FRONTEND_GATEWAY_NOTE = N_(
    "Embedded in the front end's env file: rotate as root with 'rm %(path)s' then "
    "'local-ai chat setup' (new token, old one revoked, env file rewritten, front end restarted)."
)

_FRONTEND_ROTATE = N_(
    "No rotation command yet: as root, delete the file, re-run 'local-ai chat setup' (it "
    "generates a new value) and restart %(unit)s. %(impact)s"
)


def frontend_secrets(paths: Paths, tr: Translate = same) -> list[dict[str, Any]]:
    """Secrets generated by the chat front ends (status only, never the value).

    The front-end modules expose no rotation function, so rotation is documented rather
    than offered as a job (``docs/administration/credentials.md``).
    """
    chat = paths.etc / "chat"
    owui = chat / "openwebui" / "secrets"
    libre = chat / "librechat" / "secrets"
    oidc = chat / "oidc"
    owui_unit, libre_unit = "local-ai-openwebui.service", "local-ai-librechat.service"
    specs = [
        (
            "openwebui-secret-key",
            "WEBUI_SECRET_KEY",
            owui / "webui-secret-key",
            "Open WebUI",
            owui_unit,
            N_("Every Open WebUI session ends."),
        ),
        (
            "openwebui-admin-password",
            N_("Open WebUI service admin password"),
            owui / "admin-password",
            N_("Open WebUI (user sync from the console)"),
            owui_unit,
            N_("None for chat users."),
        ),
        (
            "librechat-jwt",
            N_("LibreChat JWT secret"),
            libre / "jwt-secret",
            "LibreChat",
            libre_unit,
            N_("Every LibreChat session ends."),
        ),
        (
            "librechat-jwt-refresh",
            N_("LibreChat JWT refresh secret"),
            libre / "jwt-refresh-secret",
            "LibreChat",
            libre_unit,
            N_("Every LibreChat session ends."),
        ),
        (
            "librechat-creds-key",
            "LibreChat CREDS_KEY",
            libre / "creds-key",
            "LibreChat",
            libre_unit,
            N_("Stored user credentials encrypted with it become unreadable."),
        ),
        (
            "librechat-creds-iv",
            "LibreChat CREDS_IV",
            libre / "creds-iv",
            "LibreChat",
            libre_unit,
            N_("Stored user credentials encrypted with it become unreadable."),
        ),
        (
            "librechat-mongodb",
            N_("LibreChat MongoDB password"),
            libre / "mongodb-password",
            N_("LibreChat, its MongoDB"),
            f"{libre_unit}, local-ai-librechat-mongodb.service",
            N_("The MongoDB user must be updated too: prefer reinstalling the front end."),
        ),
        (
            "librechat-oidc-client",
            N_("OIDC client secret (LibreChat)"),
            libre / "openid-client-secret",
            N_("LibreChat, local-ai chat (OIDC provider)"),
            f"{libre_unit}, {CHAT_UNIT}",
            N_("Users sign in again."),
        ),
        (
            "librechat-oidc-session",
            N_("OIDC session secret (LibreChat)"),
            libre / "openid-session-secret",
            "LibreChat",
            libre_unit,
            N_("Users sign in again."),
        ),
        (
            "oidc-signing-key",
            N_("OIDC signing key"),
            oidc / "signing-key.pem",
            N_("local-ai chat (OIDC provider)"),
            CHAT_UNIT,
            N_("Users of OIDC front ends sign in again."),
        ),
    ]
    rows = []
    for sid, name, path, used_by, unit, impact in specs:
        status = file_status(path)
        if not status["set"] and not path.parent.exists():
            continue  # front end not installed
        rows.append(
            {
                "id": sid,
                "name": tr(name),
                "path": str(path),
                "used_by": tr(used_by),
                "note": tr(_FRONTEND_ROTATE) % {"unit": unit, "impact": tr(impact)},
                **status,
            }
        )
    return rows  # fmt: skip


class Credentials:
    def __init__(self, state: WebState, chat: ChatAdmin) -> None:
        self.state = state
        self.chat = chat

    # -- summary (never a secret) -----------------------------------------------------------
    def secrets(self, tr: Translate = same) -> list[dict[str, Any]]:
        rows = []
        for spec in integration_secrets(self.state):
            rows.append({"id": spec.id, "name": tr(spec.name), "purpose": tr(spec.purpose),
                         "path": str(spec.path), "used_by": tr(spec.used_by),
                         "replaceable": spec.replaceable,
                         "note": tr(spec.note) if spec.note else "",
                         **file_status(spec.path)})  # fmt: skip
        return rows

    def secret_spec(self, secret_id: str) -> SecretFile:
        for spec in integration_secrets(self.state):
            if spec.id == secret_id:
                return spec
        raise HTTPException(404, "unknown secret")

    def service_tokens(self, records: list[Any], tr: Translate = same) -> list[dict[str, Any]]:
        ctx = self.state.ctx
        rows: list[dict[str, Any]] = []
        gateways = [r for r in records if r.scope == GATEWAY_SCOPE and r.active]
        on_disk = {c for c in GATEWAY_USERS if gateway_token_file(ctx.paths, c).exists()}
        clients = sorted({r.client for r in gateways} | on_disk) or [GATEWAY_CLIENT]
        for client in clients:
            active = [r for r in gateways if r.client == client]
            path = gateway_token_file(ctx.paths, client)
            rows.append({
                "id": f"gateway:{client}",
                "name": tr(N_("Chat gateway token (%(client)s)")) % {"client": client},
                "path": str(path),
                "used_by": tr(GATEWAY_USERS.get(client) or N_("a chat front end")),
                "record": active[-1].public() if active else None, **file_status(path),
                "rotatable": bool(active) and client == GATEWAY_CLIENT,
                "note": "" if client == GATEWAY_CLIENT
                else tr(FRONTEND_GATEWAY_NOTE) % {"path": path},
            })  # fmt: skip
        boot = ctx.paths.etc / "tokens" / "api.token"
        accepted = True
        try:
            section = getattr(ctx.settings, "api_front", None)
            accepted = bool(getattr(section, "accept_bootstrap_token", True))
        except LocalAIError:
            pass
        rows.append({
            "id": "bootstrap", "name": tr(N_("Installer bootstrap token")), "path": str(boot),
            "used_by": tr(N_("runtimes (their own API key), API front (client 'bootstrap' when "
                             "api_front.accept_bootstrap_token is true)")),
            "record": None, "accepted": accepted, "rotatable": True, **file_status(boot),
        })  # fmt: skip
        return rows

    def summary(self, *, localized: bool = False) -> dict[str, Any]:
        """Everything the page shows; ``localized``: labels in the current language (HTML
        page), else English (JSON API)."""
        tr: Translate = translate_known if localized else same
        state = self.state
        errors: list[str] = []

        def safe(fn: Callable[[], Any], default: Any) -> Any:
            try:
                return fn()
            except (LocalAIError, OSError) as exc:
                errors.append(getattr(exc, "message", str(exc)))
                return default

        admins = safe(state.admins.load, {})
        records = safe(state.tokens.load, [])
        users = safe(self.chat.store.all, [])
        personal: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            owner = owner_of(record)
            if owner:
                personal.setdefault(owner, []).append(ChatAdmin.token_view(record))
        return {
            "admins": [
                {
                    "username": a.username,
                    "created": a.created,
                    "updated": a.updated,
                    "email": a.email,
                }
                for a in admins.values()
            ],
            "chat": self.chat.chat_info(),
            "chat_users": [
                {
                    "username": u.username,
                    "display_name": u.display_name,
                    "disabled": u.disabled,
                    "tokens": personal.get(u.username, []),
                }
                for u in users
            ],
            "orphan_personal_tokens": [
                t
                for owner, items in personal.items()
                if owner not in {u.username for u in users}
                for t in items
                if t["active"]
            ],
            "client_tokens": [
                r.public() for r in records if not owner_of(r) and r.scope in PUBLIC_SCOPES
            ],
            "service_tokens": self.service_tokens(records, tr),
            "secrets": self.secrets(tr),
            "frontend_secrets": safe(lambda: frontend_secrets(state.ctx.paths, tr), []),
            "admin_mfa": safe(lambda: AdminMfaStore(state.ctx.paths).status(), {}),
            "admin_mfa_policy": state.settings.admin_mfa,
            "tls": {"exposed": False, "page": "/admin/certificates"},
            "errors": errors,
        }

    # -- mutations ---------------------------------------------------------------------------
    def tx(self, name: str) -> Transaction:
        """A transaction that may replace files not created by local-ai (explicit admin
        action on a secret the operator wrote by hand); a backup is always kept."""
        ctx = self.state.ctx
        return Transaction(ctx.paths, ctx.console, ctx.cmd, name=name, dry_run=ctx.dry_run,
                           overwrite=True, rollback_on_error=ctx.rollback)  # fmt: skip

    def admin_create(self, username: str, password: str) -> None:
        with self.state.ctx.transaction("web-admin-create") as tx:
            self.state.admins.create(tx, username, password)

    def admin_password(self, username: str, password: str) -> None:
        if username not in self.state.admins.load():
            raise UsageError(f"no administrator named {username!r}")
        with self.state.ctx.transaction("web-admin-password") as tx:
            self.state.admins.set_password(tx, username, password)

    def admin_email(self, username: str, email: str) -> None:
        with self.state.ctx.transaction("web-admin-email") as tx:
            self.state.admins.set_email(tx, username, email)

    def admin_delete(self, username: str) -> None:
        with self.state.ctx.transaction("web-admin-delete") as tx:
            self.state.admins.delete(tx, username)

    def replace_secret(self, spec: SecretFile, value: str) -> str | None:
        """Write the new value (mode and, when possible, owner kept). Returns a warning."""
        value = value.strip()
        if not value or len(value) > MAX_SECRET_LENGTH or any(c in value for c in "\r\n\x00"):
            raise UsageError(N_("the value must be one line of 1 to 4096 characters"))
        before = file_status(spec.path)
        mode = int(before["mode"], 8) if before.get("mode") else 0o600
        with self.tx(f"web-secret-{spec.id}") as tx:
            tx.mkdir(spec.path.parent, mode=0o700)
            tx.write_file(spec.path, value.encode("utf-8") + b"\n", mode=mode)
        return _restore_owner(spec.path, before)

    def clear_secret(self, spec: SecretFile) -> None:
        with self.tx(f"web-secret-{spec.id}-clear") as tx:
            tx.remove_file(spec.path)

    def rotation_work(self, service_id: str) -> tuple[str, Callable[[JobHandle], None]]:
        state, ctx = self.state, self.state.ctx
        if service_id == "bootstrap":
            path = ctx.paths.etc / "tokens" / "api.token"

            def bootstrap(job: JobHandle) -> None:
                before = file_status(path)
                mode = int(before["mode"], 8) if before.get("mode") else 0o600
                with self.tx("web-bootstrap-rotate") as tx:
                    tx.write_file(path, security.new_token().encode() + b"\n", mode=mode)
                    job.log(f"new secret written to {path} (not displayed)")
                    warning = _restore_owner(path, before)
                    if warning:
                        job.log(warning)
                    restarted = [API_UNIT]
                    tx.run(["systemctl", "restart", API_UNIT], description=f"restart {API_UNIT}")
                    for row in state.services.runtimes.list():
                        if row.get("state") == "active":
                            job.log(state.services.runtimes.action(tx, str(row["name"]),
                                                                   "restart"))  # fmt: skip
                            restarted.append(str(row["name"]))
                    # LoadCredential= copies of this key: Prometheus (llama.cpp /metrics) and
                    # the metrics agent (synthetic probes call the runtimes).
                    for unit in ("local-ai-prometheus.service", "local-ai-agent.service"):
                        res = ctx.cmd.run(
                            ["systemctl", "is-active", unit], mutating=False, check=False
                        )
                        if res.stdout.strip() == "active":
                            tx.run(["systemctl", "restart", unit], description=f"restart {unit}")
                            restarted.append(unit)
                job.log("restarted: " + ", ".join(restarted))

            return "Rotate the bootstrap token", bootstrap
        if service_id.startswith("gateway:"):
            client = service_id.split(":", 1)[1]
            if client not in GATEWAY_USERS:
                raise HTTPException(404, "unknown service token")
            if client != GATEWAY_CLIENT:
                # Open WebUI / LibreChat embed the token in their env file, which only
                # 'local-ai chat setup' (root) rewrites: rotating the file alone would cut them.
                raise HTTPException(
                    400, FRONTEND_GATEWAY_NOTE % {"path": gateway_token_file(ctx.paths, client)}
                )

            def gateway(job: JobHandle) -> None:
                with ctx.transaction("web-gateway-rotate") as tx:
                    path = rotate_gateway_token(ctx, tx, client, actor="web-console")
                    job.log(f"new gateway token written to {path} (not displayed)")
                    for unit in _chat_units(state):
                        tx.run(["systemctl", "restart", unit], description=f"restart {unit}")
                        job.log(f"restarted {unit}")

            return f"Rotate the chat gateway token ({client})", gateway
        raise HTTPException(404, "unknown service token")


def _chat_units(state: WebState) -> list[str]:
    try:
        chat = state.ctx.settings.chat
    except LocalAIError:
        return []
    if not chat.enabled:
        return []
    units = [CHAT_UNIT]
    try:
        from local_ai_infra.webchat.frontends import get_frontend  # noqa: PLC0415

        units += get_frontend(chat.frontend).plan(state.ctx).units
    except (ImportError, LocalAIError, AttributeError):
        pass
    return list(dict.fromkeys(units))


def _restore_owner(path: Path, before: dict[str, Any]) -> str | None:
    uid, gid = before.get("uid"), before.get("gid")
    if uid is None or gid is None:
        return None
    try:
        st = path.stat()
        if (st.st_uid, st.st_gid) != (uid, gid):
            os.chown(path, uid, gid)
    except PermissionError:
        return f"{path}: owner could not be restored (uid {uid}); fix it as root"
    except OSError as exc:
        return f"{path}: {exc.strerror}"
    return None


def _error_text(exc: LocalAIError) -> str:
    """Flash text of an error (constant ``N_``-marked messages translated)."""
    return translate_known(exc.message) + (f" ({exc.hint})" if exc.hint else "")


def settings_context(state: WebState, user: str | None) -> dict[str, Any]:
    """The signed-in admin's alert e-mail, for the Settings page."""
    try:
        admin = state.admins.load().get(user or "")
    except (LocalAIError, OSError, ValueError):
        admin = None
    return {"admin_email": admin.email if admin else ""}


def register(  # noqa: PLR0915 - route table
    app: FastAPI,
    state: WebState,
    *,
    render: Render,
    confirm_page: ConfirmPage,
    chat: ChatAdmin,
) -> Credentials:
    creds = Credentials(state, chat)
    audit = chat.audit

    def flash(principal: Principal, kind: str, message: str) -> None:
        if principal.session is not None:
            principal.session.flash.append((kind, message))

    def back() -> RedirectResponse:
        return RedirectResponse(BASE, status_code=303)

    async def form_of(request: Request) -> dict[str, str]:
        form = await request.form()
        return {k: str(v) for k, v in form.items() if isinstance(v, str)}

    def admin_name(name: str) -> str:
        if not USERNAME_RE.match(name):
            raise HTTPException(404, "no such administrator")
        return name

    def submit_rotation(request: Request, p: Principal, service_id: str) -> str:
        title, work = creds.rotation_work(service_id)
        ip = client_ip(request)

        def wrapped(job: JobHandle) -> None:
            try:
                work(job)
            except BaseException as exc:
                state.audit.record(
                    actor=p.user, action="credential.rotate", result="failed", ip=ip,
                    target=service_id, job=job.id, error=str(exc),
                )  # fmt: skip
                raise
            state.audit.record(actor=p.user, action="credential.rotate", result="succeeded",
                               ip=ip, target=service_id, job=job.id)  # fmt: skip

        job = state.jobs.submit("credential-rotate", title, p.user, wrapped)
        audit(request, p, "credential.rotate", "submitted", target=service_id, job=job.id)
        return job.id

    # -- page ------------------------------------------------------------------------------------
    @app.get(BASE, response_class=HTMLResponse)
    def credentials_page(request: Request, p: AdminDep) -> Response:
        return render(request, "credentials.html", p, page="credentials",
                      c=creds.summary(localized=True))  # fmt: skip

    @app.post(BASE + "/admins/create")
    async def admin_create(request: Request, p: CsrfDep) -> Response:
        form = await form_of(request)
        name = form.get("username", "").strip().lower()[:64]
        password = form.get("password", "")
        if password != form.get("password_confirm", ""):
            flash(p, "error", gettext("The two passwords differ."))
            return back()
        try:
            await run_in_threadpool(creds.admin_create, name, password)
        except LocalAIError as exc:
            audit(request, p, "admin.create", "failed", target=name, error=exc.message)
            flash(p, "error", _error_text(exc))
            return back()
        audit(request, p, "admin.create", target=name)
        flash(p, "ok", gettext("Administrator %(user)s created.", user=name))
        return back()

    @app.post(BASE + "/admins/{name}/password")
    async def admin_password(request: Request, name: str, p: CsrfDep) -> Response:
        admin_name(name)
        form = await form_of(request)
        password = form.get("password", "")
        if password != form.get("password_confirm", ""):
            flash(p, "error", gettext("The two passwords differ."))
            return back()
        try:
            await run_in_threadpool(creds.admin_password, name, password)
        except LocalAIError as exc:
            audit(request, p, "admin.password", "failed", target=name, error=exc.message)
            flash(p, "error", _error_text(exc))
            return back()
        state.sessions.destroy_user(name, keep=p.session if name == p.user else None)
        audit(request, p, "admin.password", target=name, by_other_admin=name != p.user)
        flash(p, "ok", gettext("Password of %(user)s changed; its other sessions were closed.",
                               user=name))  # fmt: skip
        return back()

    @app.post(BASE + "/admins/{name}/email")
    async def admin_email(request: Request, name: str, p: CsrfDep) -> Response:
        admin_name(name)
        form = await form_of(request)
        email = form.get("email", "").strip()[:254]
        target = "/admin/settings" if form.get("back") == "/admin/settings" else BASE
        try:
            await run_in_threadpool(creds.admin_email, name, email)
        except LocalAIError as exc:
            audit(request, p, "admin.email", "failed", target=name, error=exc.message)
            flash(p, "error", _error_text(exc))
        else:
            audit(request, p, "admin.email", target=name, email=email or None)
            if email:
                flash(p, "ok", gettext("Alert e-mail of %(user)s set.", user=name))
            else:
                flash(p, "ok", gettext("Alert e-mail of %(user)s cleared.", user=name))
        return RedirectResponse(target, status_code=303)

    @app.post(BASE + "/admins/{name}/delete")
    async def admin_delete(request: Request, name: str, p: CsrfDep) -> Response:
        admin_name(name)
        form = await form_of(request)
        message = gettext("Delete the administrator %(user)s?", user=name)
        if name == p.user:
            message = gettext(
                "Delete YOUR OWN administrator account? You will be signed out at once."
            )
        page = confirm_page(request, p, form, title=gettext("Delete administrator"),
                            message=message, danger=True)  # fmt: skip
        if page is not None:
            return page
        try:
            await run_in_threadpool(creds.admin_delete, name)
        except LocalAIError as exc:
            audit(request, p, "admin.delete", "failed", target=name, error=exc.message)
            flash(p, "error", _error_text(exc))
            return back()
        state.sessions.destroy_user(name)
        audit(request, p, "admin.delete", target=name, self_delete=name == p.user)
        if name == p.user:
            return RedirectResponse("/admin/login", status_code=303)
        flash(p, "ok", gettext("Administrator %(user)s deleted.", user=name))
        return back()

    @app.post(BASE + "/service/{service_id}/rotate")
    async def service_rotate(request: Request, service_id: str, p: CsrfDep) -> Response:
        creds.rotation_work(service_id)  # 404 on unknown ids before any confirmation
        form = await form_of(request)
        detail = (
            gettext("The bootstrap token is also the runtimes' API key: the API front and every "
                    "active runtime are restarted, and clients configured with it must be "
                    "updated.")
            if service_id == "bootstrap"
            else gettext("The chat service and the front end are restarted; open chats "
                         "reconnect.")
        )  # fmt: skip
        page = confirm_page(request, p, form, title=gettext("Rotate service token"),
                            message=gettext("Generate a new secret for %(id)s?", id=service_id),
                            detail=detail, danger=True)  # fmt: skip
        if page is not None:
            return page
        job_id = submit_rotation(request, p, service_id)
        return RedirectResponse(f"/admin/jobs/{job_id}", status_code=303)

    @app.post(BASE + "/secrets/{secret_id}")
    async def secret_replace(request: Request, secret_id: str, p: CsrfDep) -> Response:
        spec = creds.secret_spec(secret_id)
        form = await form_of(request)
        if not spec.replaceable:
            raise HTTPException(400, gettext("This secret is not managed from the console."))
        try:
            warning = await run_in_threadpool(creds.replace_secret, spec, form.get("value", ""))
        except (LocalAIError, OSError) as exc:
            text = (
                _error_text(exc)
                if isinstance(exc, LocalAIError)
                else gettext(
                    "%(path)s: %(error)s; as root: local-ai CLI or edit the file",
                    path=str(spec.path),
                    error=exc.strerror,
                )
            )
            audit(request, p, "secret.replace", "failed", target=secret_id, error=text)
            flash(p, "error", text)
            return back()
        audit(request, p, "secret.replace", target=secret_id, path=str(spec.path))
        flash(p, "warn" if warning else "ok",
              warning or gettext("%(secret)s replaced.", secret=gettext(spec.name)))  # fmt: skip
        return back()

    @app.post(BASE + "/secrets/{secret_id}/clear")
    async def secret_clear(request: Request, secret_id: str, p: CsrfDep) -> Response:
        spec = creds.secret_spec(secret_id)
        if not spec.replaceable:
            raise HTTPException(400, gettext("This secret is not managed from the console."))
        form = await form_of(request)
        page = confirm_page(request, p, form,
                            title=gettext("Clear %(secret)s", secret=gettext(spec.name)),
                            message=gettext("Delete %(path)s? %(used_by)s will run without it.",
                                            path=str(spec.path),
                                            used_by=translate_known(spec.used_by)),
                            danger=True)  # fmt: skip
        if page is not None:
            return page
        try:
            await run_in_threadpool(creds.clear_secret, spec)
        except (LocalAIError, OSError) as exc:
            text = _error_text(exc) if isinstance(exc, LocalAIError) else str(exc.strerror)
            audit(request, p, "secret.clear", "failed", target=secret_id, error=text)
            flash(p, "error", text)
            return back()
        audit(request, p, "secret.clear", target=secret_id, path=str(spec.path))
        flash(p, "ok", gettext("%(secret)s cleared.", secret=gettext(spec.name)))
        return back()

    # -- JSON API -------------------------------------------------------------------------------
    async def body_of(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        if body.get("confirm") is not True:
            raise HTTPException(400, 'mutating API calls require "confirm": true')
        return body

    async def run(request: Request, p: Principal, action: str, target: str,
                  fn: Callable[[], Any]) -> Any:  # fmt: skip
        try:
            result = await run_in_threadpool(fn)
        except (LocalAIError, OSError) as exc:
            message = exc.message if isinstance(exc, LocalAIError) else str(exc.strerror)
            audit(request, p, action, "failed", target=target, error=message)
            status = 409 if isinstance(exc, ConflictError) else 400
            status = status if isinstance(exc, (UsageError, ConflictError)) else 500
            raise HTTPException(status, message) from exc
        audit(request, p, action, target=target)
        return result

    @app.get(API)
    def api_credentials(_p: AdminDep) -> Any:
        return creds.summary()

    @app.post(API + "/admins", status_code=201)
    async def api_admin_create(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        name = str(body.get("username", "")).strip().lower()[:64]
        password = str(body.get("password", ""))
        await run(request, p, "admin.create", name, lambda: creds.admin_create(name, password))
        return {"created": name}

    @app.post(API + "/admins/{name}/email")
    async def api_admin_email(request: Request, name: str, p: CsrfDep) -> Any:
        admin_name(name)
        body = await body_of(request)
        email = str(body.get("email") or "").strip()
        await run(request, p, "admin.email", name, lambda: creds.admin_email(name, email))
        return {"updated": name, "email": email or None}

    @app.post(API + "/admins/{name}/password")
    async def api_admin_password(request: Request, name: str, p: CsrfDep) -> Any:
        admin_name(name)
        body = await body_of(request)
        password = str(body.get("password", ""))
        await run(request, p, "admin.password", name,
                  lambda: creds.admin_password(name, password))  # fmt: skip
        state.sessions.destroy_user(name, keep=p.session if name == p.user else None)
        return {"updated": name}

    @app.post(API + "/admins/{name}/delete")
    async def api_admin_delete(request: Request, name: str, p: CsrfDep) -> Any:
        admin_name(name)
        await body_of(request)
        await run(request, p, "admin.delete", name, lambda: creds.admin_delete(name))
        state.sessions.destroy_user(name)
        return {"deleted": name}

    @app.post(API + "/service/{service_id}/rotate", status_code=202)
    async def api_service_rotate(request: Request, service_id: str, p: CsrfDep) -> Any:
        creds.rotation_work(service_id)
        await body_of(request)
        return {"job": submit_rotation(request, p, service_id)}

    @app.post(API + "/secrets/{secret_id}")
    async def api_secret_replace(request: Request, secret_id: str, p: CsrfDep) -> Any:
        spec = creds.secret_spec(secret_id)
        if not spec.replaceable:
            raise HTTPException(400, "this secret is not managed from the console")
        body = await body_of(request)
        value = body.get("value")
        if not isinstance(value, str):
            raise HTTPException(400, '"value" (string) is required')
        warning = await run(request, p, "secret.replace", secret_id,
                            lambda: creds.replace_secret(spec, value))  # fmt: skip
        return {"secret": spec.id, **file_status(spec.path), "warning": warning}

    @app.post(API + "/secrets/{secret_id}/clear")
    async def api_secret_clear(request: Request, secret_id: str, p: CsrfDep) -> Any:
        spec = creds.secret_spec(secret_id)
        if not spec.replaceable:
            raise HTTPException(400, "this secret is not managed from the console")
        await body_of(request)
        await run(request, p, "secret.clear", secret_id, lambda: creds.clear_secret(spec))
        return {"secret": spec.id, **file_status(spec.path)}

    return creds
