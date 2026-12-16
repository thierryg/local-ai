"""Open WebUI front end (``chat.frontend: openwebui``), ``docs/architecture/web-chat.md`` §7.2.

Authentication (decision C-2): Open WebUI's **trusted-header** mode. Caddy asks
``local-ai-chat.service`` (``forward_auth``) before every request, strips client copies of
``X-Local-AI-*`` and passes ``X-Local-AI-Email`` / ``X-Local-AI-Name`` from the chat
service's answer. Open WebUI (``WEBUI_AUTH_TRUSTED_EMAIL_HEADER``) signs the user in, or
creates the account (role ``DEFAULT_USER_ROLE=user``) on first visit, and rejects any
request whose session belongs to another e-mail than the header (``User mismatch``).
Sign-up and the login form are disabled; ``ENABLE_PASSWORD_AUTH`` stays at its default
because Open WebUI's trusted-header sign-in goes through the same endpoint.

First admin: Open WebUI makes the first account an admin. A service admin with a random
address in a reserved domain (``admin-<random>@openwebui-admin.local-ai.invalid``, RFC 2606)
is created at first start (``WEBUI_ADMIN_EMAIL``/``WEBUI_ADMIN_PASSWORD``), so no chat user
can ever be the first account. It is only used on loopback by
:meth:`OpenWebUIFrontend.sync_user`; admin accounts are never modified by the mirror.

Models: ``OPENAI_API_BASE_URL`` is the API front (loopback) with this front end's gateway
token (client ``chat-gateway-openwebui``); ``ENABLE_FORWARD_USER_INFO_HEADERS`` makes Open
WebUI send ``X-OpenWebUI-User-Email``, which is the gateway token's identity header. The
API front re-checks the user and applies ``allowed_models`` (C-4).
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from local_ai_infra.webchat.frontends import containers as c
from local_ai_infra.webchat.frontends.base import (
    EMAIL_HEADER,
    NAME_HEADER,
    ChatCheck,
    ChatPlan,
    PlannedChatStep,
)
from local_ai_infra.webchat.gateway import (
    ensure_gateway_token,
    gateway_token_file,
    revoke_gateway_token,
)
from local_ai_infra.webchat.users import ChatUserStore

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webchat.users import ChatUser

NAME = "openwebui"
UNIT = "local-ai-openwebui.service"
CONTAINER = "local-ai-openwebui"
IMAGE_KEY = "openwebui"
GATEWAY_CLIENT = "chat-gateway-openwebui"
FORWARD_EMAIL_HEADER = "X-OpenWebUI-User-Email"
"""Open WebUI's default ``FORWARD_USER_INFO_HEADER_USER_EMAIL``: the identity header the
gateway token of this front end is bound to (value: the chat user's e-mail address)."""
ADMIN_DOMAIN = "openwebui-admin.local-ai.invalid"
DATA_DIR = f"{c.CHAT_STATE}/{NAME}"
ETC_DIR = f"{c.CHAT_ETC}/{NAME}"
ENV_FILE = f"{ETC_DIR}/{NAME}.env"
CONTAINER_DATA = "/app/backend/data"
ACCOUNT_PATH = "/_auth/account"
LOGOUT_PATH = "/_auth/logout"
"""Where Open WebUI's "Sign out" lands: the chat service's sign-out confirmation page (GET;
its form POSTs with the session's CSRF token and ends the local-ai session)."""
GUIDE_PATH = "/_auth/guide"
GROUP_MARK = "Mirrored from the local-ai chat groups (managed by local-ai, do not edit)"
"""Description of the Open WebUI groups ``sync_user`` manages; other groups are never touched."""
BANNER = {
    "id": "local-ai-account",
    "type": "info",
    "title": "",
    "content": (
        f"Password, two-factor authentication, personal API tokens: [My account]({ACCOUNT_PATH})"
        f" · [User guide]({GUIDE_PATH})"
    ),
    "dismissible": True,
    "timestamp": 1765756800,
}
DRY_RUN_TOKEN = "<generated-at-install>"  # noqa: S105 - placeholder shown in dry-run only


def openwebui_env(
    *,
    bind: str,
    port: int,
    public_url: str,
    api_base_url: str,
    gateway_token: str,
    secret_key: str,
    admin_email: str,
    admin_password: str,
) -> dict[str, str]:
    """Environment of the Open WebUI container (pure; unit-tested and used by the
    integration test). Variable names verified against Open WebUI v0.14.0
    ``backend/open_webui/env.py`` and ``config.py`` (docs/research/chat-frontends.md)."""
    return {
        # Listener and URLs
        "HOST": bind,
        "PORT": str(port),
        "WEBUI_URL": public_url,
        "DATA_DIR": CONTAINER_DATA,
        "FORWARDED_ALLOW_IPS": "127.0.0.1",
        # Sessions
        "WEBUI_SECRET_KEY": secret_key,
        "WEBUI_SESSION_COOKIE_SECURE": "true",
        "WEBUI_AUTH_COOKIE_SECURE": "true",
        # Login owned by local-ai-chat.service (C-2): trusted headers only
        "WEBUI_AUTH": "true",
        "WEBUI_AUTH_TRUSTED_EMAIL_HEADER": EMAIL_HEADER,
        "WEBUI_AUTH_TRUSTED_NAME_HEADER": NAME_HEADER,
        "WEBUI_AUTH_SIGNOUT_REDIRECT_URL": LOGOUT_PATH,
        "WEBUI_BANNERS": json.dumps([BANNER], separators=(",", ":")),
        "ENABLE_SIGNUP": "false",
        "ENABLE_LOGIN_FORM": "false",
        "ENABLE_OAUTH_SIGNUP": "false",
        "ENABLE_API_KEYS": "false",
        "DEFAULT_USER_ROLE": "user",
        "WEBUI_ADMIN_EMAIL": admin_email,
        "WEBUI_ADMIN_PASSWORD": admin_password,
        "WEBUI_ADMIN_NAME": "local-ai service admin",
        "ENABLE_ADMIN_CHAT_ACCESS": "false",
        "ENABLE_ADMIN_EXPORT": "false",
        # Settings come from this file at every start; admin-side edits do not persist
        "ENABLE_PERSISTENT_CONFIG": "false",
        # Models only through the API front (D-02, C-4)
        "ENABLE_OLLAMA_API": "false",
        "ENABLE_OPENAI_API": "true",
        "OPENAI_API_BASE_URL": api_base_url,
        "OPENAI_API_KEY": gateway_token,
        "ENABLE_FORWARD_USER_INFO_HEADERS": "true",
        "BYPASS_MODEL_ACCESS_CONTROL": "true",
        "ENABLE_EVALUATION_ARENA_MODELS": "false",
        # No outbound features, no telemetry, no model downloads
        "OFFLINE_MODE": "true",
        "HF_HUB_OFFLINE": "1",
        "ENABLE_VERSION_UPDATE_CHECK": "false",
        "ANONYMIZED_TELEMETRY": "false",
        "DO_NOT_TRACK": "true",
        "SCARF_NO_ANALYTICS": "true",
        "ENABLE_COMMUNITY_SHARING": "false",
        "ENABLE_WEB_SEARCH": "false",
        "ENABLE_IMAGE_GENERATION": "false",
        "ENABLE_CODE_EXECUTION": "false",
        "ENABLE_CODE_INTERPRETER": "false",
        "ENABLE_USER_WEBHOOKS": "false",
    }


class OpenWebUIFrontend:
    name = NAME
    title = "Open WebUI"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport
        """HTTP transport of :meth:`verify` / :meth:`sync_user` (tests inject a mock)."""

    # -- paths -------------------------------------------------------------------------
    @staticmethod
    def _etc(ctx: AppContext) -> Path:
        return ctx.paths.host(ETC_DIR)

    @staticmethod
    def _data(ctx: AppContext) -> Path:
        return ctx.paths.host(DATA_DIR)

    def _base_url(self, ctx: AppContext) -> str:
        chat = ctx.settings.chat
        return f"http://{c.loopback_host(chat.bind)}:{chat.frontend_port}"

    # -- plan / install ------------------------------------------------------------------
    def plan(self, ctx: AppContext) -> ChatPlan:
        spec = c.image_spec(IMAGE_KEY)
        engine = c.detect_engine(ctx)
        chat = ctx.settings.chat
        present = c.image_present(ctx, engine, spec.ref)
        steps = [
            PlannedChatStep(
                f"{'use' if present else 'pull'} {spec.name} {spec.version} image",
                f"{spec.ref} via {c.engine_name(engine)}",
            ),
            PlannedChatStep(
                "chat gateway token for Open WebUI",
                f"client {GATEWAY_CLIENT}, identity header {FORWARD_EMAIL_HEADER}",
            ),
            PlannedChatStep(
                "generate secrets and the container environment",
                f"{ENV_FILE} (0600): WEBUI_SECRET_KEY, service admin, gateway token",
            ),
            PlannedChatStep("create the data directory", f"{DATA_DIR} (0700)"),
            PlannedChatStep(
                f"install and start {UNIT}",
                f"listens on {chat.bind}:{chat.frontend_port}; login by trusted headers from "
                "local-ai-chat.service (forward_auth)",
            ),
        ]
        return ChatPlan(
            frontend=NAME, steps=steps, units=[UNIT], images=[spec.ref], data_dirs=[DATA_DIR]
        )

    def install(self, ctx: AppContext, tx: Transaction, plan: ChatPlan) -> None:
        ctx.require_root("installing the Open WebUI chat front end")
        spec = c.image_spec(IMAGE_KEY)
        engine = c.detect_engine(ctx)
        c.pull_images(ctx, tx, engine, NAME, [spec.ref])
        token_path = ensure_gateway_token(
            ctx, tx, client=GATEWAY_CLIENT, user_header=FORWARD_EMAIL_HEADER
        )
        token = _read(token_path) or DRY_RUN_TOKEN
        etc = self._etc(ctx)
        server = ctx.settings.server
        changed = c.ensure_dir(ctx, tx, etc, mode=0o750, owner=f"root:{server.service_group}")
        secret_key = c.ensure_secret(ctx, tx, etc / "secrets" / "webui-secret-key")
        admin_password = c.ensure_secret(ctx, tx, etc / "secrets" / "admin-password")
        admin_email = self._ensure_admin_email(ctx, tx)
        chat, front = ctx.settings.chat, ctx.settings.api_front
        env = openwebui_env(
            bind=chat.bind,
            port=chat.frontend_port,
            public_url=c.chat_public_url(ctx),
            api_base_url=f"http://{c.loopback_host(front.bind)}:{front.internal_port}/v1",
            gateway_token=token,
            secret_key=secret_key,
            admin_email=admin_email,
            admin_password=admin_password,
        )
        header = (
            f"Open WebUI {spec.version} environment. Managed by local-ai-infra: edits are\n"
            "overwritten by `local-ai chat setup`. Contains secrets (mode 0600)."
        )
        changed |= c.write_secret_file(
            tx, ctx.paths.host(ENV_FILE), c.render_env_file(env, header=header)
        )
        changed |= c.ensure_dir(ctx, tx, self._data(ctx), mode=0o700)
        unit = c.render_unit(
            UNIT,
            {
                "VERSION": spec.version,
                "ENGINE": engine,
                "IMAGE": spec.ref,
                "ENV_FILE": ENV_FILE,
                "DATA_DIR": DATA_DIR,
                "BIND": chat.bind,
                "PORT": str(chat.frontend_port),
            },
        )
        changed |= c.write_unit(ctx, tx, UNIT, unit)
        c.enable_units(ctx, tx, [UNIT], changed=changed)

    def _ensure_admin_email(self, ctx: AppContext, tx: Transaction) -> str:
        """Random service-admin address, readable by the service user (``sync_user`` runs in
        the console). Outside the chat domain: no chat user can ever map to it."""
        path = self._etc(ctx) / "admin-email"
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
        value = f"admin-{secrets.token_hex(8)}@{ADMIN_DOMAIN}"
        tx.write_file(path, (value + "\n").encode(), mode=0o600)
        server = ctx.settings.server
        tx.run(
            ["chown", f"{server.service_user}:{server.service_group}", str(path)],
            description="Open WebUI service-admin address readable by the console",
        )
        return value

    # -- verify ------------------------------------------------------------------------------
    def verify(self, ctx: AppContext, plan: ChatPlan) -> list[ChatCheck]:
        checks: list[ChatCheck] = []
        try:
            engine = c.detect_engine(ctx)
        except Exception as exc:  # noqa: BLE001 - reported as a failed check
            checks.append(ChatCheck("container engine", False, str(exc)))
        else:
            checks.append(c.check_container(ctx, engine, CONTAINER))
        base = self._base_url(ctx)
        with httpx.Client(transport=self.transport, timeout=5.0) as client:
            checks.append(
                c.check_http(
                    client,
                    "Open WebUI health (loopback)",
                    f"{base}/health",
                    accept=_health_ok,
                    describe='200 {"status": true}',
                )
            )
            checks.append(_check_auth_config(client, base))
        checks.append(c.check_login_gate(ctx, transport=self.transport))
        checks.append(
            c.check_gateway_models(
                ctx,
                token=_read(gateway_token_file(ctx.paths, GATEWAY_CLIENT)),
                user_header=FORWARD_EMAIL_HEADER,
                user_value=_first_enabled_email(ctx),
                transport=self.transport,
            )
        )
        return checks

    # -- uninstall --------------------------------------------------------------------------
    def uninstall(self, ctx: AppContext, tx: Transaction, *, keep_data: bool) -> None:
        ctx.require_root("removing the Open WebUI chat front end")
        c.remove_units(ctx, tx, [UNIT])
        try:
            engine: str | None = c.detect_engine(ctx)
        except Exception as exc:  # noqa: BLE001 - nothing to remove without an engine
            ctx.console.warn(f"Open WebUI: {exc}; container and image left as they are")
            engine = None
        if engine:
            c.remove_container(ctx, tx, engine, CONTAINER)
            c.remove_pulled_images(ctx, tx, engine, NAME)
        revoke_gateway_token(ctx, tx, GATEWAY_CLIENT)
        tx.remove_file(ctx.paths.host(ENV_FILE))
        if keep_data:
            ctx.console.info(f"kept {DATA_DIR} and the secrets in {ETC_DIR} (--keep-data)")
            return
        for directory in (self._etc(ctx), self._data(ctx)):
            c.remove_tree(ctx, tx, directory)

    # -- account mirror ----------------------------------------------------------------------
    def sync_user(self, ctx: AppContext, username: str, user: ChatUser | None) -> None:
        """Mirror a deletion, a disable/enable and the display name through Open WebUI's admin
        API (best effort: never raises). See ``docs/administration/chat-frontends.md``."""
        if not (ctx.paths.systemd_units / UNIT).exists():
            return
        try:
            self._sync(ctx, username, user)
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
            ctx.console.warn(
                f"Open WebUI: account change of {username!r} not mirrored ({exc}); access is "
                "still decided by local-ai-chat and the API front at every request"
            )

    def _sync(self, ctx: AppContext, username: str, user: ChatUser | None) -> None:
        admin_email = (self._etc(ctx) / "admin-email").read_text(encoding="utf-8").strip()
        base = self._base_url(ctx)
        with httpx.Client(base_url=base, transport=self.transport, timeout=10.0) as client:
            signin = client.post(
                "/api/v1/auths/signin",
                headers={EMAIL_HEADER: admin_email},
                json={"email": admin_email, "password": "unused-trusted-header"},
            )
            signin.raise_for_status()
            auth = {"Authorization": f"Bearer {signin.json()['token']}"}
            listing = client.get("/api/v1/users/all", headers=auth)
            listing.raise_for_status()
            accounts = _accounts(listing.json(), admin_email)
            if user is None:
                self._delete_orphans(ctx, client, auth, accounts)
                return
            match = accounts.get(user.email.lower())
            if match is None:
                ctx.console.verbose(f"Open WebUI: no account for {username!r} yet")
                return
            update: dict[str, Any] = {}
            role = "pending" if user.disabled else "user"
            if match.get("role") != role:
                update["role"] = role
            if match.get("name") != user.display_name:
                update["name"] = user.display_name
            user_id = str(match["id"])
            if update:
                client.post(
                    f"/api/v1/users/{user_id}/update", headers=auth, json=update
                ).raise_for_status()
                if user.disabled:
                    client.post(f"/api/v1/users/{user_id}/sessions/revoke", headers=auth)
                ctx.console.ok(f"Open WebUI: account of {username!r} updated ({', '.join(update)})")
            self._sync_groups(ctx, client, auth, user_id, user)

    @staticmethod
    def _sync_groups(
        ctx: AppContext,
        client: httpx.Client,
        auth: dict[str, str],
        user_id: str,
        user: ChatUser,
    ) -> None:
        """Mirror the user's chat groups into Open WebUI groups marked :data:`GROUP_MARK`
        (created on demand). A same-named group created by hand in Open WebUI is left alone.
        Membership only: model access stays enforced by the API front."""
        listing = client.get("/api/v1/groups/", headers=auth)
        listing.raise_for_status()
        groups = [g for g in listing.json() if isinstance(g, dict)]
        managed = {
            str(g["name"]): str(g["id"]) for g in groups if g.get("description") == GROUP_MARK
        }
        foreign = {str(g["name"]) for g in groups} - set(managed)
        wanted = set(user.groups)
        for name in sorted(wanted - set(managed) - foreign):
            created = client.post(
                "/api/v1/groups/create",
                headers=auth,
                json={"name": name, "description": GROUP_MARK},
            )
            created.raise_for_status()
            managed[name] = str(created.json()["id"])
            ctx.console.ok(f"Open WebUI: group {name!r} created (mirror)")
        for name, group_id in sorted(managed.items()):
            action = "add" if name in wanted else "remove"
            client.post(
                f"/api/v1/groups/id/{group_id}/users/{action}",
                headers=auth,
                json={"user_ids": [user_id]},
            ).raise_for_status()

    @staticmethod
    def _delete_orphans(
        ctx: AppContext,
        client: httpx.Client,
        auth: dict[str, str],
        accounts: dict[str, dict[str, Any]],
    ) -> None:
        """A deleted user's e-mail is no longer known: delete every Open WebUI account whose
        e-mail is not in the chat user store any more (reconciliation, also catches earlier
        missed deletions). An unreadable store deletes nothing."""
        emails = {u.email.lower() for u in ChatUserStore(ctx.paths).all()}
        for email, account in sorted(accounts.items()):
            if email in emails:
                continue
            client.delete(f"/api/v1/users/{account['id']}", headers=auth).raise_for_status()
            ctx.console.ok(f"Open WebUI: account {email} deleted (no such chat user any more)")


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _health_ok(response: httpx.Response) -> bool:
    try:
        return response.status_code == 200 and response.json().get("status") is True
    except ValueError:
        return False


def _check_auth_config(client: httpx.Client, base: str) -> ChatCheck:
    """``/api/config`` (public): trusted-header auth on, sign-up and login form off."""
    name = "Open WebUI sign-up and login form disabled"
    try:
        response = client.get(f"{base}/api/config")
        features = response.json().get("features", {})
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        return ChatCheck(name, False, f"{base}/api/config: {exc}")
    wanted = {"auth": True, "auth_trusted_header": True, "enable_signup": False}
    wrong = {k: features.get(k) for k, v in wanted.items() if features.get(k) is not v}
    if features.get("enable_login_form") is True:
        wrong["enable_login_form"] = True
    if wrong:
        return ChatCheck(name, False, f"unexpected features: {wrong}")
    return ChatCheck(name, True, "trusted-header login only")


def _first_enabled_email(ctx: AppContext) -> str | None:
    try:
        users = ChatUserStore(ctx.paths).all()
    except Exception:  # noqa: BLE001 - an unreadable store only skips the probe
        return None
    for user in users:
        if not user.disabled:
            return user.email
    return None


def _accounts(payload: Any, admin_email: str) -> dict[str, dict[str, Any]]:
    """Open WebUI accounts by lowercase e-mail, without admins (never touched)."""
    users = payload.get("users", []) if isinstance(payload, dict) else payload
    out: dict[str, dict[str, Any]] = {}
    for item in users or []:
        if not isinstance(item, dict) or item.get("role") == "admin":
            continue
        email = str(item.get("email", "")).lower()
        if email and email != admin_email.lower():
            out[email] = item
    return out


FRONTEND = OpenWebUIFrontend()

__all__ = ["FRONTEND", "OpenWebUIFrontend", "openwebui_env"]
