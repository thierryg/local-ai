"""Console pages and JSON API of chat users and groups.

Routes: ``/admin/chat-users``, ``/admin/chat-groups`` (HTML) and ``/admin/api/chat-users``,
``/admin/api/chat-groups`` (JSON). Accounts live in ``/etc/local-ai/chat/users.json``
(:class:`~local_ai_infra.webchat.users.ChatUserStore`); this module is only the admin
surface: create (temporary password, generated password shown once, or an invitation
e-mail), reset password or send a reset link, resend an invitation, reset the second
factor, enable/disable, edit names, groups, allowed models and MFA requirement, delete,
personal API tokens, and group management.

Every POST needs an admin session and the CSRF token (or an admin bearer token on the JSON
API); every action is audited (``chat-user.*``, ``chat-group.*``, ``personal-token.*``)
without secrets. E-mail failures are reported to the admin and audited, never silent.
After a change the active front end is told best effort (``sync_user``, decision C-8).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from local_ai_infra.core.errors import ConflictError, LocalAIError, UsageError
from local_ai_infra.i18n import AVAILABLE_LANGUAGES, N_, gettext, ngettext, translate_known
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, WebState, client_ip
from local_ai_infra.webchat import admin as chat_admin
from local_ai_infra.webchat.personal_tokens import (
    create_personal_token,
    expired,
    list_personal_tokens,
    revoke_all_for_user,
    revoke_personal_token,
)
from local_ai_infra.webchat.users import (
    GROUP_RE,
    KEEP,
    USERNAME_RE,
    ChatGroup,
    ChatUser,
    ChatUserStore,
    effective_models,
)

Render = Callable[..., Response]
ConfirmPage = Callable[..., Response | None]

BASE = "/admin/chat-users"
GROUPS = "/admin/chat-groups"
API = "/admin/api/chat-users"
API_GROUPS = "/admin/api/chat-groups"
MAIL_KINDS = ("invitation", "password-reset", "mfa-reset", "account-disabled")


class ChatAdmin:
    """Operations shared by the HTML pages, the JSON API and the credentials page."""

    def __init__(self, state: WebState) -> None:
        self.state = state
        self.store = ChatUserStore(state.ctx.paths)

    # -- context -------------------------------------------------------------------------------
    def host(self) -> str:
        return self.state.settings.server_names()[0]

    def chat_info(self) -> dict[str, Any]:
        try:
            chat = self.state.ctx.settings.chat
        except LocalAIError as exc:
            return {"enabled": False, "error": exc.message}
        return {
            "enabled": chat.enabled,
            "frontend": chat.frontend,
            "url": chat.public_url(self.host()) if chat.enabled else None,
            "default_models": list(chat.default_models),
            "mfa": chat.mfa,
            "default_language": chat.default_language,
            "link_ttl_hours": chat.link_ttl_hours,
            "personal_tokens": chat.personal_tokens,
            "personal_token_max_days": chat.personal_token_max_days,
            "personal_token_max_per_user": chat.personal_token_max_per_user,
            "smtp": self.smtp_enabled(),
            "sso": self.sso_info(),
        }

    def sso_info(self) -> dict[str, Any]:
        """Single sign-on summary for the user pages (``/admin/sso`` has the details)."""
        try:
            from local_ai_infra.webchat.sso_config import load_sso_settings  # noqa: PLC0415

            sso = load_sso_settings(self.state.ctx.paths, self.state.ctx.settings.chat.sso)
        except (ImportError, LocalAIError, OSError):
            return {"enabled": False, "issuer": "", "display_name": ""}
        return {"enabled": sso.enabled, "issuer": sso.issuer, "display_name": sso.display_name,
                "allow_local_login": sso.allow_local_login}  # fmt: skip

    def smtp_enabled(self) -> bool:
        try:
            from local_ai_infra.notify.settings import load_smtp_settings  # noqa: PLC0415

            return load_smtp_settings(self.state.ctx.paths.etc).enabled
        except (ImportError, LocalAIError, OSError):
            return False

    def link_url(self, secret: str) -> str:
        try:
            from local_ai_infra.notify.chat import chat_link_url  # noqa: PLC0415

            return chat_link_url(self.state.ctx, secret)
        except (ImportError, LocalAIError):
            return self.state.ctx.settings.chat.public_url(self.host()) + "_auth/link/" + secret

    def user(self, name: str) -> ChatUser:
        user = self.store.get(name) if USERNAME_RE.match(name) else None
        if user is None:
            raise HTTPException(404, "no such chat user")
        return user

    def group(self, name: str) -> ChatGroup:
        group = self.store.load_groups().get(name) if GROUP_RE.match(name) else None
        if group is None:
            raise HTTPException(404, "no such chat group")
        return group

    def user_view(self, user: ChatUser, groups: Mapping[str, ChatGroup]) -> dict[str, Any]:
        from local_ai_infra.webadmin.sso_view import sso_user_view  # noqa: PLC0415

        data = user.public()
        data["effective_models"] = effective_models(user, dict(groups))
        data["sso"] = sso_user_view(user)
        return data

    def groups_view(self) -> list[dict[str, Any]]:
        users = self.store.all()
        rows = []
        for group in sorted(self.store.load_groups().values(), key=lambda g: g.name):
            members = [u.username for u in users if group.name in u.groups]
            rows.append({**vars(group), "members": members})
        return rows

    @staticmethod
    def token_view(record: Any) -> dict[str, Any]:
        data: dict[str, Any] = record.public()
        data["label"] = record.extra.get("label", "")
        data["expires"] = record.extra.get("expires")
        data["expired"] = expired(record)
        data["usable"] = record.active and not data["expired"]
        return data

    def tokens(self, name: str) -> list[dict[str, Any]]:
        return [self.token_view(r) for r in list_personal_tokens(self.state.ctx.paths, name)]

    # -- audit / sync / mail -------------------------------------------------------------------
    def audit(
        self,
        request: Request,
        principal: Principal,
        action: str,
        result: str = "ok",
        **details: Any,
    ) -> None:
        self.state.audit.record(
            actor=principal.user, action=action, result=result, ip=client_ip(request), **details
        )

    def sync(
        self, request: Request, principal: Principal, name: str, user: ChatUser | None
    ) -> chat_admin.SyncResult:
        result = chat_admin.sync_user(self.state.ctx, name, user)
        if result.status == "error":
            self.audit(request, principal, "chat-user.sync", "error", target=name,
                       frontend=result.frontend, error=result.detail)  # fmt: skip
        return result

    def mail(self, kind: str, user: ChatUser, secret: str | None = None) -> str | None:
        """Send one notification; returns the error text (``None`` = sent)."""
        try:
            from local_ai_infra.notify import chat as notify_chat  # noqa: PLC0415

            ctx = self.state.ctx
            if kind == "invitation" and secret:
                notify_chat.send_invitation(ctx, user, secret)
            elif kind == "password-reset" and secret:
                notify_chat.send_password_reset(ctx, user, secret)
            elif kind == "mfa-reset":
                notify_chat.send_mfa_reset(ctx, user)
            elif kind == "account-disabled":
                notify_chat.send_account_disabled(ctx, user)
            else:  # pragma: no cover - programming error
                raise UsageError(f"unknown mail kind {kind!r}")
        except ImportError as exc:
            return f"e-mail support is not available: {exc}"
        except LocalAIError as exc:
            return exc.message
        return None

    # -- mutations (worker threads: Argon2 hashing is slow on purpose) ------------------------
    def create(
        self,
        actor: str,
        name: str,
        mode: str,
        password: str | None,
        fields: dict[str, Any],
        *,
        language: str | None = None,
    ) -> tuple[ChatUser, str | None, str | None]:
        """``mode``: ``password`` (given), ``generate`` (returned once) or ``invite``
        (no password; returns the invitation link secret). ``language``: the user's language
        (``None``: automatic), stored in the same transaction so that the invitation e-mail
        is written in it."""
        generated = secret = None
        if mode == "generate":
            password = generated = chat_admin.generate_password(name)
        elif mode == "invite":
            password = None
        elif not password:
            raise UsageError(N_("a temporary password is required (or generate one, or invite)"))
        with self.state.ctx.transaction("web-chat-user-create") as tx:
            user = self.store.create(tx, name, password, actor=actor, **fields)
            if language:
                user = self.store.set_language(tx, name, language)
            if mode == "invite":
                secret = self.store.create_link(tx, name, "invite", actor=actor,
                                                ttl_hours=self.ttl())  # fmt: skip
        return user, generated, secret

    def ttl(self) -> int:
        return int(self.state.ctx.settings.chat.link_ttl_hours)

    def link(self, actor: str, name: str, purpose: str) -> str:
        user = self.user(name)
        if purpose == "invite" and user.has_password:
            raise UsageError(f"{name} already has a password: send a reset link instead")
        if user.disabled:
            raise UsageError(f"{name} is disabled: enable the account first")
        with self.state.ctx.transaction(f"web-chat-user-{purpose}") as tx:
            return self.store.create_link(tx, name, purpose, actor=actor,  # type: ignore[arg-type]
                                          ttl_hours=self.ttl())  # fmt: skip

    def reset_password(self, name: str, password: str | None) -> tuple[ChatUser, str | None]:
        generated = None
        if not password:
            password = generated = chat_admin.generate_password(name)
        with self.state.ctx.transaction("web-chat-user-password") as tx:
            user = self.store.set_password(tx, name, password, must_change=True)
        return user, generated

    def reset_mfa(self, name: str) -> ChatUser:
        with self.state.ctx.transaction("web-chat-user-reset-mfa") as tx:
            return self.store.reset_mfa(tx, name)

    def set_disabled(self, name: str, disabled: bool) -> ChatUser:
        with self.state.ctx.transaction("web-chat-user-enable") as tx:
            return self.store.update(tx, name, disabled=disabled)

    def update(self, name: str, fields: dict[str, Any], language: Any = KEEP) -> ChatUser:
        """``language``: a code, ``None`` (automatic) or :data:`KEEP`."""
        with self.state.ctx.transaction("web-chat-user-update") as tx:
            user = self.store.update(tx, name, **fields)
            if language is not KEEP:
                user = self.store.set_language(tx, name, language or None)
            return user

    def delete(self, actor: str, name: str) -> int:
        with self.state.ctx.transaction("web-chat-user-delete") as tx:
            _, revoked = chat_admin.delete_user(tx, self.state.ctx.paths, name, actor)
        return revoked

    def token_create(self, actor: str, name: str, label: str, days: int | None) -> Any:
        with self.state.ctx.transaction("web-personal-token-create") as tx:
            return create_personal_token(
                tx, self.state.ctx.paths, self.state.ctx.settings.chat, name, label,
                expires_days=days, actor=actor,
            )  # fmt: skip

    def token_revoke(self, actor: str, name: str, token_id: str) -> Any:
        with self.state.ctx.transaction("web-personal-token-revoke") as tx:
            return revoke_personal_token(tx, self.state.ctx.paths, name, token_id, actor)

    def tokens_revoke_all(self, actor: str, name: str) -> int:
        with self.state.ctx.transaction("web-personal-token-revoke-all") as tx:
            return revoke_all_for_user(tx, self.state.ctx.paths, name, actor)

    def group_create(self, name: str, fields: dict[str, Any]) -> ChatGroup:
        with self.state.ctx.transaction("web-chat-group-create") as tx:
            return self.store.create_group(tx, name, **fields)

    def group_update(self, name: str, fields: dict[str, Any]) -> ChatGroup:
        with self.state.ctx.transaction("web-chat-group-update") as tx:
            return self.store.update_group(tx, name, **fields)

    def group_delete(self, name: str) -> int:
        with self.state.ctx.transaction("web-chat-group-delete") as tx:
            return self.store.delete_group(tx, name)


# -- input parsing ------------------------------------------------------------------------------
def _days(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise UsageError(N_("validity must be a number of days")) from None


def _error_text(exc: LocalAIError) -> str:
    """Message of an error for a flash message (constant messages marked ``N_`` are
    translated; other domain messages are operator diagnostics and stay in English)."""
    return translate_known(exc.message) + (f" ({exc.hint})" if exc.hint else "")


def _form_language(form: Mapping[str, str]) -> str | None:
    """The ``language`` field: ``None`` (automatic) or a code of ``AVAILABLE_LANGUAGES``."""
    code = form.get("language", "").strip()
    if not code:
        return None
    if code not in AVAILABLE_LANGUAGES:
        raise UsageError(N_("unknown language code"))
    return code


def _form_models(form: Mapping[str, str]) -> list[str] | None:
    return chat_admin.parse_models(form.get("models"), all_models=form.get("all_models") == "1")


def _form_user_fields(form: Mapping[str, str], groups: list[str]) -> dict[str, Any]:
    return {
        "first_name": form.get("first_name", ""),
        "last_name": form.get("last_name", ""),
        "groups": groups,
        "allowed_models": _form_models(form),
        "mfa_required": form.get("mfa_required") == "1",
    }


def _json_models(body: Mapping[str, Any], default: Any) -> Any:
    if "models" not in body:
        return default
    value = body["models"]
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(m, str) for m in value):
        raise HTTPException(400, '"models" must be a list of strings or null')
    return value


def _json_str(body: Mapping[str, Any], key: str) -> str | None:
    value = body.get(key)
    if value is not None and not isinstance(value, str):
        raise HTTPException(400, f'"{key}" must be a string')
    return value


def _json_groups(body: Mapping[str, Any]) -> list[str] | None:
    value = body.get("groups")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(g, str) for g in value):
        raise HTTPException(400, '"groups" must be a list of strings')
    return value


def _json_bool(body: Mapping[str, Any], key: str) -> bool | None:
    value = body.get(key)
    if value is not None and not isinstance(value, bool):
        raise HTTPException(400, f'"{key}" must be a boolean')
    return value


def _return_to(form: Mapping[str, str], default: str) -> str:
    """Only the credentials page may be named as the page to return to (no open redirect)."""
    return "/admin/credentials" if form.get("return_to") == "/admin/credentials" else default


def register(  # noqa: PLR0915 - route table
    app: FastAPI, state: WebState, *, render: Render, confirm_page: ConfirmPage
) -> ChatAdmin:
    """Add the chat user and group pages and APIs; returns the shared operations."""
    from local_ai_infra.webadmin import sso_view  # noqa: PLC0415 - registered with the users

    ops = ChatAdmin(state)
    sso_view.register(app, state, render=render, confirm_page=confirm_page)

    def flash(principal: Principal, kind: str, message: str) -> None:
        if principal.session is not None:
            principal.session.flash.append((kind, message))

    def back(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    async def form_and_groups(request: Request) -> tuple[dict[str, str], list[str]]:
        form = await request.form()
        fields = {k: str(v) for k, v in form.items() if isinstance(v, str)}
        groups = [str(g) for g in form.getlist("groups") if isinstance(g, str) and g]
        return fields, groups

    def sync_notice(principal: Principal, result: chat_admin.SyncResult) -> None:
        if result.status == "error":
            flash(principal, "warn", gettext(
                "The %(frontend)s front end was not updated: %(error)s. Access rules apply "
                "anyway at the next request.", frontend=result.frontend, error=result.detail,
            ))  # fmt: skip

    def secret_page(request: Request, p: Principal, **context: Any) -> Response:
        return render(request, "chat_user_secret.html", p, page="chat-users", **context)

    def deliver_link(
        request: Request, p: Principal, user: ChatUser, kind: str, secret: str, *, back_to: str
    ) -> Response:
        """E-mail the link; when sending fails, report it and show the link once instead."""
        action = "chat-user.invite" if kind == "invitation" else "chat-user.send-reset"
        error = ops.mail(kind, user, secret)
        if error is None:
            ops.audit(request, p, action, target=user.username, mail="sent")
            if kind == "invitation":
                done = gettext("Invitation e-mail sent to %(email)s.", email=user.email)
            else:
                done = gettext("Password-reset e-mail sent to %(email)s.", email=user.email)
            flash(p, "ok", done)
            return back(back_to)
        ops.audit(request, p, action, "error", target=user.username, mail="failed", error=error)
        return secret_page(
            request, p, title=gettext("The e-mail to %(email)s was NOT sent", email=user.email),
            what="link", secret=ops.link_url(secret), back_to=back_to,
            chat_user=user, mail_error=error, hours=ops.ttl(),
        )  # fmt: skip

    # -- user pages --------------------------------------------------------------------------
    @app.get(BASE, response_class=HTMLResponse)
    def chat_users_page(request: Request, p: AdminDep) -> Response:
        users: list[dict[str, Any]] = []
        groups: dict[str, ChatGroup] = {}
        error = None
        try:
            groups = ops.store.load_groups()
            users = [ops.user_view(u, groups) for u in ops.store.all()]
        except LocalAIError as exc:
            error = _error_text(exc)
        info = ops.chat_info()
        return render(request, "chat_users.html", p, page="chat-users", users=users,
                      groups=sorted(groups), chat=info, error=error,
                      default_models=" ".join(info.get("default_models", [])))  # fmt: skip

    @app.get(BASE + "/{name}", response_class=HTMLResponse)
    def chat_user_page(request: Request, name: str, p: AdminDep) -> Response:
        user = ops.user(name)
        groups = ops.store.load_groups()
        return render(request, "chat_user.html", p, page="chat-users",
                      u=ops.user_view(user, groups), groups=sorted(groups),
                      models_text=" ".join(user.allowed_models or []), tokens=ops.tokens(name),
                      chat=ops.chat_info())  # fmt: skip

    @app.post(BASE)
    async def chat_user_create(request: Request, p: CsrfDep) -> Response:
        form, groups = await form_and_groups(request)
        name = form.get("username", "").strip()
        mode = form.get("mode", "password")
        if mode not in ("password", "generate", "invite"):
            raise HTTPException(400, gettext("Invalid creation mode."))
        password = form.get("password", "")
        if mode == "password" and password != form.get("password_confirm", ""):
            ops.audit(request, p, "chat-user.create", "rejected", target=name[:64])
            flash(p, "error", gettext("The two passwords differ."))
            return back(BASE)
        try:
            fields = _form_user_fields(form, groups)
            fields["email"] = form.get("email", "")
            language = _form_language(form)
            user, generated, secret = await run_in_threadpool(
                ops.create, p.user, name, mode, password or None, fields, language=language
            )
        except LocalAIError as exc:
            ops.audit(request, p, "chat-user.create", "failed", target=name[:64],
                      error=exc.message)  # fmt: skip
            flash(p, "error", _error_text(exc))
            return back(BASE)
        ops.audit(request, p, "chat-user.create", target=name, email=user.email, mode=mode,
                  groups=user.groups, models=user.allowed_models,
                  language=user.language)  # fmt: skip
        sync_notice(p, ops.sync(request, p, name, user))
        if secret is not None:
            return deliver_link(request, p, user, "invitation", secret, back_to=f"{BASE}/{name}")
        if generated is not None:
            return secret_page(request, p, title=gettext("Chat user %(user)s created", user=name),
                               what="password", secret=generated,
                               back_to=f"{BASE}/{name}", chat_user=user)  # fmt: skip
        flash(p, "ok", gettext("Chat user %(user)s created; the password must be changed at "
                               "first login.", user=name))  # fmt: skip
        return back(f"{BASE}/{name}")

    @app.post(BASE + "/{name}/password")
    async def chat_user_password(request: Request, name: str, p: CsrfDep) -> Response:
        ops.user(name)
        form, _ = await form_and_groups(request)
        password = form.get("password", "")
        generate = form.get("generate") == "1" or not password
        if not generate and password != form.get("password_confirm", ""):
            flash(p, "error", gettext("The two passwords differ."))
            return back(f"{BASE}/{name}")
        try:
            user, generated = await run_in_threadpool(
                ops.reset_password, name, None if generate else password
            )
        except LocalAIError as exc:
            ops.audit(request, p, "chat-user.reset-password", "failed", target=name,
                      error=exc.message)  # fmt: skip
            flash(p, "error", _error_text(exc))
            return back(f"{BASE}/{name}")
        ops.audit(request, p, "chat-user.reset-password", target=name,
                  generated=generated is not None)  # fmt: skip
        sync_notice(p, ops.sync(request, p, name, user))
        if generated is not None:
            return secret_page(request, p, title=gettext("Password of %(user)s reset", user=name),
                               what="password", secret=generated,
                               back_to=f"{BASE}/{name}", chat_user=user)  # fmt: skip
        flash(p, "ok", gettext("Password of %(user)s reset; it must be changed at next login. "
                               "Personal API tokens were kept (revoke them below if needed).",
                               user=name))  # fmt: skip
        return back(f"{BASE}/{name}")

    @app.post(BASE + "/{name}/{action}")
    async def chat_user_action(request: Request, name: str, action: str, p: CsrfDep) -> Response:
        actions = ("disable", "enable", "delete", "update", "revoke-tokens", "invite",
                   "send-reset", "reset-mfa")  # fmt: skip
        if action not in actions:
            raise HTTPException(404, "not found")
        current = ops.user(name)
        form, groups = await form_and_groups(request)
        texts = {
            "disable": (N_("Disable chat user %(user)s"), N_("Disable %(user)s? Open sessions "
                        "and personal tokens stop working at the next request.")),
            "delete": (N_("Delete chat user %(user)s"), N_("Delete %(user)s and revoke all of "
                       "its personal API tokens? This cannot be undone.")),
            "revoke-tokens": (N_("Revoke the tokens of %(user)s"),
                              N_("Revoke every personal API token of %(user)s?")),
            "reset-mfa": (N_("Reset the second factor of %(user)s"), N_("Remove the "
                          "authenticator of %(user)s? The user enrolls again at next login if "
                          "2FA is required.")),
        }  # fmt: skip
        if action in texts:
            title, message = texts[action]
            page = confirm_page(request, p, form, title=gettext(title, user=name),
                                message=gettext(message, user=name), danger=True)  # fmt: skip
            if page is not None:
                return page
        target = f"{BASE}/{name}"
        try:
            if action in ("invite", "send-reset"):
                purpose = "invite" if action == "invite" else "reset"
                secret = await run_in_threadpool(ops.link, p.user, name, purpose)
                kind = "invitation" if action == "invite" else "password-reset"
                return deliver_link(request, p, current, kind, secret, back_to=target)
            if action == "delete":
                revoked = await run_in_threadpool(ops.delete, p.user, name)
                ops.audit(request, p, "chat-user.delete", target=name, revoked_count=revoked)
                sync_notice(p, ops.sync(request, p, name, None))
                flash(p, "ok", ngettext("Chat user %(user)s deleted (%(num)d token revoked).",
                                        "Chat user %(user)s deleted (%(num)d tokens revoked).",
                                        revoked, user=name))  # fmt: skip
                return back(BASE)
            if action == "revoke-tokens":
                count = await run_in_threadpool(ops.tokens_revoke_all, p.user, name)
                ops.audit(request, p, "chat-user.revoke-tokens", target=name, count=count)
                flash(p, "ok", ngettext("%(num)d personal token of %(user)s revoked.",
                                        "%(num)d personal tokens of %(user)s revoked.",
                                        count, user=name))  # fmt: skip
                return back(_return_to(form, target))
            if action == "reset-mfa":
                user = await run_in_threadpool(ops.reset_mfa, name)
                error = ops.mail("mfa-reset", user)
                ops.audit(request, p, "chat-user.reset-mfa", target=name,
                          mail="sent" if error is None else "failed", error=error)  # fmt: skip
                if error is not None:
                    flash(p, "warn", gettext("The notice e-mail was not sent: %(error)s",
                                             error=error))  # fmt: skip
            elif action == "update":
                fields = _form_user_fields(form, groups)
                language = _form_language(form) if "language" in form else KEEP
                user = await run_in_threadpool(ops.update, name, fields, language)
                ops.audit(request, p, "chat-user.update", target=name, groups=user.groups,
                          models=user.allowed_models, mfa_required=user.mfa_required,
                          language=user.language)  # fmt: skip
            else:
                user = await run_in_threadpool(ops.set_disabled, name, action == "disable")
                ops.audit(request, p, f"chat-user.{action}", target=name)
                if action == "disable" and form.get("notify") == "1":
                    error = ops.mail("account-disabled", user)
                    if error is not None:
                        ops.audit(request, p, "chat-user.notify", "error", target=name,
                                  error=error)  # fmt: skip
                        flash(p, "warn", gettext("The notice e-mail was not sent: %(error)s",
                                                 error=error))  # fmt: skip
        except LocalAIError as exc:
            ops.audit(request, p, f"chat-user.{action}", "failed", target=name,
                      error=exc.message)  # fmt: skip
            flash(p, "error", _error_text(exc))
            return back(target)
        sync_notice(p, ops.sync(request, p, name, user))
        done = {
            "update": N_("Chat user %(user)s updated."),
            "reset-mfa": N_("Chat user %(user)s: second factor reset."),
            "disable": N_("Chat user %(user)s disabled."),
            "enable": N_("Chat user %(user)s enabled."),
        }
        flash(p, "ok", gettext(done[action], user=name))
        return back(target)

    @app.post(BASE + "/{name}/tokens/create")
    async def personal_token_create(request: Request, name: str, p: CsrfDep) -> Response:
        ops.user(name)
        form, _ = await form_and_groups(request)
        try:
            record, secret = await run_in_threadpool(
                ops.token_create, p.user, name, form.get("label", ""), _days(form.get("days"))
            )
        except LocalAIError as exc:
            ops.audit(request, p, "personal-token.create", "failed", target=name,
                      error=exc.message)  # fmt: skip
            flash(p, "error", _error_text(exc))
            return back(_return_to(form, f"{BASE}/{name}"))
        ops.audit(request, p, "personal-token.create", target=record.id, owner=name,
                  label=record.extra.get("label"), expires=record.extra.get("expires"))  # fmt: skip
        return secret_page(request, p, title=gettext("Personal token created for %(user)s",
                                                     user=name),
                           what="token", secret=secret,
                           back_to=_return_to(form, f"{BASE}/{name}"),
                           token=ops.token_view(record))  # fmt: skip

    @app.post(BASE + "/{name}/tokens/{token_id}/revoke")
    async def personal_token_revoke(
        request: Request, name: str, token_id: str, p: CsrfDep
    ) -> Response:
        ops.user(name)
        form, _ = await form_and_groups(request)
        page = confirm_page(request, p, form, title=gettext("Revoke personal token"),
                            message=gettext("Revoke token %(id)s of %(user)s?", id=token_id,
                                            user=name), danger=True)  # fmt: skip
        if page is not None:
            return page
        try:
            await run_in_threadpool(ops.token_revoke, p.user, name, token_id)
        except LocalAIError as exc:
            ops.audit(request, p, "personal-token.revoke", "failed", target=token_id[:32],
                      owner=name, error=exc.message)  # fmt: skip
            flash(p, "error", _error_text(exc))
        else:
            ops.audit(request, p, "personal-token.revoke", target=token_id, owner=name)
            flash(p, "ok", gettext("Token %(id)s revoked.", id=token_id))
        return back(_return_to(form, f"{BASE}/{name}"))

    # -- group pages ---------------------------------------------------------------------------
    @app.get(GROUPS, response_class=HTMLResponse)
    def chat_groups_page(request: Request, p: AdminDep) -> Response:
        rows: list[dict[str, Any]] = []
        error = None
        try:
            rows = ops.groups_view()
        except LocalAIError as exc:
            error = _error_text(exc)
        return render(request, "chat_groups.html", p, page="chat-users", groups=rows,
                      error=error, chat=ops.chat_info())  # fmt: skip

    def group_fields(form: Mapping[str, str]) -> dict[str, Any]:
        return {
            "description": form.get("description", ""),
            "allowed_models": _form_models(form),
            "mfa_required": form.get("mfa_required") == "1",
        }

    @app.post(GROUPS)
    async def chat_group_create(request: Request, p: CsrfDep) -> Response:
        form, _ = await form_and_groups(request)
        name = form.get("name", "").strip()
        try:
            group = await run_in_threadpool(ops.group_create, name, group_fields(form))
        except LocalAIError as exc:
            ops.audit(request, p, "chat-group.create", "failed", target=name[:32],
                      error=exc.message)  # fmt: skip
            flash(p, "error", _error_text(exc))
            return back(GROUPS)
        ops.audit(request, p, "chat-group.create", target=name, models=group.allowed_models,
                  mfa_required=group.mfa_required)  # fmt: skip
        flash(p, "ok", gettext("Group %(group)s created.", group=name))
        return back(GROUPS)

    @app.post(GROUPS + "/{name}/{action}")
    async def chat_group_action(request: Request, name: str, action: str, p: CsrfDep) -> Response:
        if action not in ("update", "delete"):
            raise HTTPException(404, "not found")
        ops.group(name)
        form, _ = await form_and_groups(request)
        if action == "delete":
            title = gettext("Delete group %(group)s", group=name)
            page = confirm_page(request, p, form, title=title,
                                message=gettext("Delete the group %(group)s? Members stay, "
                                                "without it.", group=name),
                                danger=True)  # fmt: skip
            if page is not None:
                return page
        try:
            if action == "delete":
                members = await run_in_threadpool(ops.group_delete, name)
                ops.audit(request, p, "chat-group.delete", target=name, members=members)
                flash(p, "ok", ngettext("Group %(group)s deleted (%(num)d member updated).",
                                        "Group %(group)s deleted (%(num)d members updated).",
                                        members, group=name))  # fmt: skip
            else:
                group = await run_in_threadpool(ops.group_update, name, group_fields(form))
                ops.audit(request, p, "chat-group.update", target=name,
                          models=group.allowed_models, mfa_required=group.mfa_required)  # fmt: skip
                flash(p, "ok", gettext("Group %(group)s updated.", group=name))
        except LocalAIError as exc:
            ops.audit(request, p, f"chat-group.{action}", "failed", target=name,
                      error=exc.message)  # fmt: skip
            flash(p, "error", _error_text(exc))
        return back(GROUPS)

    # -- JSON API ------------------------------------------------------------------------------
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

    async def api_run(
        request: Request, p: Principal, action: str, target: str, fn: Callable[[], Any]
    ) -> Any:
        try:
            return await run_in_threadpool(fn)
        except LocalAIError as exc:
            ops.audit(request, p, action, "failed", target=target[:64], error=exc.message)
            if isinstance(exc, ConflictError):
                status = 409
            elif isinstance(exc, UsageError):
                status = 400
            else:
                status = 500
            raise HTTPException(status, exc.message) from exc

    def api_link(p: Principal, request: Request, user: ChatUser, kind: str, secret: str) -> Any:
        action = "chat-user.invite" if kind == "invitation" else "chat-user.send-reset"
        error = ops.mail(kind, user, secret)
        ops.audit(request, p, action, "ok" if error is None else "error", target=user.username,
                  mail="sent" if error is None else "failed", error=error)  # fmt: skip
        result: dict[str, Any] = {"mail": "sent" if error is None else "failed"}
        if error is not None:
            result["mail_error"] = error
            result["link"] = ops.link_url(secret)
            result["note"] = "the e-mail was not sent: deliver this one-time link yourself"
        return result

    @app.get(API)
    def api_chat_users(_p: AdminDep) -> Any:
        try:
            groups = ops.store.load_groups()
            users = [ops.user_view(u, groups) for u in ops.store.all()]
        except LocalAIError as exc:
            raise HTTPException(500, exc.message) from exc
        return {"chat": ops.chat_info(), "users": users, "groups": sorted(groups)}

    @app.get(API + "/{name}")
    def api_chat_user(name: str, _p: AdminDep) -> Any:
        user = ops.user(name)
        return {"user": ops.user_view(user, ops.store.load_groups()), "tokens": ops.tokens(name)}

    @app.post(API, status_code=201)
    async def api_chat_user_create(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        name = str(body.get("username", ""))
        password = _json_str(body, "password")
        mode = "invite" if body.get("invite") is True else (
            "generate" if body.get("generate") is True else "password")  # fmt: skip
        fields = {
            "email": _json_str(body, "email") or "",
            "first_name": _json_str(body, "first_name") or "",
            "last_name": _json_str(body, "last_name") or "",
            "groups": _json_groups(body) or [],
            "allowed_models": _json_models(body, chat_admin.default_models(state.ctx)),
            "mfa_required": bool(_json_bool(body, "mfa_required")),
        }
        user, generated, secret = await api_run(
            request, p, "chat-user.create", name,
            lambda: ops.create(p.user, name, mode, password, fields),
        )  # fmt: skip
        ops.audit(request, p, "chat-user.create", target=name, email=user.email, mode=mode,
                  groups=user.groups, models=user.allowed_models)  # fmt: skip
        result: dict[str, Any] = {"user": user.public(),
                                  "sync": ops.sync(request, p, name, user).status}  # fmt: skip
        if generated is not None:
            result["password"] = generated
            result["note"] = "the temporary password is shown only once"
        if secret is not None:
            result.update(api_link(p, request, user, "invitation", secret))
        return result

    @app.post(API + "/{name}/password")
    async def api_chat_user_password(request: Request, name: str, p: CsrfDep) -> Any:
        ops.user(name)
        body = await body_of(request)
        password = _json_str(body, "password")
        if body.get("generate") is True:
            password = None
        elif not password:
            raise HTTPException(400, 'give "password" or "generate": true')
        user, generated = await api_run(request, p, "chat-user.reset-password", name,
                                        lambda: ops.reset_password(name, password))  # fmt: skip
        ops.audit(request, p, "chat-user.reset-password", target=name,
                  generated=generated is not None)  # fmt: skip
        result: dict[str, Any] = {"user": user.public(),
                                  "sync": ops.sync(request, p, name, user).status}  # fmt: skip
        if generated is not None:
            result["password"] = generated
        return result

    async def api_update(request: Request, name: str, p: Principal) -> Any:
        ops.user(name)
        body = await body_of(request)
        fields: dict[str, Any] = {
            "first_name": _json_str(body, "first_name"),
            "last_name": _json_str(body, "last_name"),
            "groups": _json_groups(body),
            "mfa_required": _json_bool(body, "mfa_required"),
            "allowed_models": _json_models(body, KEEP),
        }
        user = await api_run(request, p, "chat-user.update", name,
                             lambda: ops.update(name, fields))  # fmt: skip
        ops.audit(request, p, "chat-user.update", target=name, groups=user.groups,
                  models=user.allowed_models, mfa_required=user.mfa_required)  # fmt: skip
        return {"user": user.public(), "sync": ops.sync(request, p, name, user).status}

    @app.patch(API + "/{name}")
    async def api_chat_user_patch(request: Request, name: str, p: CsrfDep) -> Any:
        return await api_update(request, name, p)

    async def api_delete(request: Request, name: str, p: Principal) -> Any:
        ops.user(name)
        await body_of(request)
        revoked = await api_run(request, p, "chat-user.delete", name,
                                lambda: ops.delete(p.user, name))  # fmt: skip
        ops.audit(request, p, "chat-user.delete", target=name, revoked_count=revoked)
        return {"deleted": name, "tokens_revoked": revoked,
                "sync": ops.sync(request, p, name, None).status}  # fmt: skip

    @app.delete(API + "/{name}")
    async def api_chat_user_delete(request: Request, name: str, p: CsrfDep) -> Any:
        return await api_delete(request, name, p)

    @app.get(API + "/{name}/tokens")
    def api_personal_tokens(name: str, _p: AdminDep) -> Any:
        ops.user(name)
        return {"tokens": ops.tokens(name)}

    @app.post(API + "/{name}/tokens", status_code=201)
    async def api_personal_token_create(request: Request, name: str, p: CsrfDep) -> Any:
        ops.user(name)
        body = await body_of(request)
        label = str(body.get("label", ""))
        days = _days(body.get("days"))
        record, secret = await api_run(
            request, p, "personal-token.create", name,
            lambda: ops.token_create(p.user, name, label, days),
        )  # fmt: skip
        ops.audit(request, p, "personal-token.create", target=record.id, owner=name,
                  label=label, expires=record.extra.get("expires"))  # fmt: skip
        return {"token": ops.token_view(record), "secret": secret,
                "note": "the secret is shown only once; store it now"}  # fmt: skip

    @app.post(API + "/{name}/tokens/{token_id}/revoke")
    async def api_personal_token_revoke(
        request: Request, name: str, token_id: str, p: CsrfDep
    ) -> Any:
        ops.user(name)
        await body_of(request)
        record = await api_run(request, p, "personal-token.revoke", token_id,
                               lambda: ops.token_revoke(p.user, name, token_id))  # fmt: skip
        ops.audit(request, p, "personal-token.revoke", target=token_id, owner=name)
        return {"token": ops.token_view(record)}

    @app.post(API + "/{name}/{action}")
    async def api_chat_user_action(request: Request, name: str, action: str, p: CsrfDep) -> Any:
        if action == "delete":
            return await api_delete(request, name, p)
        if action == "update":
            return await api_update(request, name, p)
        if action not in ("disable", "enable", "revoke-tokens", "invite", "send-reset",
                          "reset-mfa"):  # fmt: skip
            raise HTTPException(404, "not found")
        user = ops.user(name)
        await body_of(request)
        if action == "revoke-tokens":
            count = await api_run(request, p, "chat-user.revoke-tokens", name,
                                  lambda: ops.tokens_revoke_all(p.user, name))  # fmt: skip
            ops.audit(request, p, "chat-user.revoke-tokens", target=name, count=count)
            return {"revoked": count}
        if action in ("invite", "send-reset"):
            purpose = "invite" if action == "invite" else "reset"
            secret = await api_run(request, p, f"chat-user.{action}", name,
                                   lambda: ops.link(p.user, name, purpose))  # fmt: skip
            kind = "invitation" if action == "invite" else "password-reset"
            return api_link(p, request, user, kind, secret)
        if action == "reset-mfa":
            user = await api_run(request, p, "chat-user.reset-mfa", name,
                                 lambda: ops.reset_mfa(name))  # fmt: skip
            error = ops.mail("mfa-reset", user)
            ops.audit(request, p, "chat-user.reset-mfa", target=name,
                      mail="sent" if error is None else "failed", error=error)  # fmt: skip
            return {"user": user.public(), "mail": "sent" if error is None else "failed",
                    "mail_error": error}  # fmt: skip
        user = await api_run(request, p, f"chat-user.{action}", name,
                             lambda: ops.set_disabled(name, action == "disable"))  # fmt: skip
        ops.audit(request, p, f"chat-user.{action}", target=name)
        return {"user": user.public(), "sync": ops.sync(request, p, name, user).status}

    @app.post(API + "/{name}")
    async def api_chat_user_post_update(request: Request, name: str, p: CsrfDep) -> Any:
        return await api_update(request, name, p)

    # -- groups API ----------------------------------------------------------------------------
    @app.get(API_GROUPS)
    def api_chat_groups(_p: AdminDep) -> Any:
        try:
            return {"groups": ops.groups_view()}
        except LocalAIError as exc:
            raise HTTPException(500, exc.message) from exc

    def json_group_fields(body: Mapping[str, Any], *, partial: bool) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "description": _json_str(body, "description"),
            "mfa_required": _json_bool(body, "mfa_required"),
            "allowed_models": _json_models(body, KEEP if partial else None),
        }
        if not partial:
            fields["description"] = fields["description"] or ""
            fields["mfa_required"] = bool(fields["mfa_required"])
        return fields

    @app.post(API_GROUPS, status_code=201)
    async def api_chat_group_create(request: Request, p: CsrfDep) -> Any:
        body = await body_of(request)
        name = str(body.get("name", ""))
        fields = json_group_fields(body, partial=False)
        group = await api_run(request, p, "chat-group.create", name,
                              lambda: ops.group_create(name, fields))  # fmt: skip
        ops.audit(request, p, "chat-group.create", target=name, models=group.allowed_models,
                  mfa_required=group.mfa_required)  # fmt: skip
        return {"group": vars(group)}

    async def api_group_update(request: Request, name: str, p: Principal) -> Any:
        ops.group(name)
        body = await body_of(request)
        fields = json_group_fields(body, partial=True)
        group = await api_run(request, p, "chat-group.update", name,
                              lambda: ops.group_update(name, fields))  # fmt: skip
        ops.audit(request, p, "chat-group.update", target=name, models=group.allowed_models,
                  mfa_required=group.mfa_required)  # fmt: skip
        return {"group": vars(group)}

    async def api_group_delete(request: Request, name: str, p: Principal) -> Any:
        ops.group(name)
        await body_of(request)
        members = await api_run(request, p, "chat-group.delete", name,
                                lambda: ops.group_delete(name))  # fmt: skip
        ops.audit(request, p, "chat-group.delete", target=name, members=members)
        return {"deleted": name, "members": members}

    @app.patch(API_GROUPS + "/{name}")
    async def api_chat_group_patch(request: Request, name: str, p: CsrfDep) -> Any:
        return await api_group_update(request, name, p)

    @app.delete(API_GROUPS + "/{name}")
    async def api_chat_group_delete(request: Request, name: str, p: CsrfDep) -> Any:
        return await api_group_delete(request, name, p)

    @app.post(API_GROUPS + "/{name}/{action}")
    async def api_chat_group_action(request: Request, name: str, action: str, p: CsrfDep) -> Any:
        if action == "update":
            return await api_group_update(request, name, p)
        if action == "delete":
            return await api_group_delete(request, name, p)
        raise HTTPException(404, "not found")

    return ops
