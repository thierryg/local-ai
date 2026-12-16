# ruff: noqa: PLC0415 - uvicorn and the app (web extra) are imported only when serving
"""Composition root of ``local-ai-chat.service`` (what ``local-ai chat serve`` runs)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from local_ai_infra.core.console import redact
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webadmin.security import LoginThrottle
from local_ai_infra.webadmin.stores import AuditLog
from local_ai_infra.webchat.auth import ChatSessionManager, read_session_key
from local_ai_infra.webchat.history import History, history_file
from local_ai_infra.webchat.upstream import ApiFrontClient
from local_ai_infra.webchat.users import ChatUserStore

if TYPE_CHECKING:
    from local_ai_infra.webchat.app import ChatState

AUDIT_FILE = "chat-audit.log"
"""``/var/log/local-ai/chat-audit.log``: same JSON-lines format as the console's audit log,
actors ``chat:<user>``. A separate file because the console's audit log is owned by the
console and the chat service must not be able to rewrite admin history."""


def audit_path(ctx: AppContext) -> Path:
    return ctx.paths.logs / AUDIT_FILE


def web_settings_or_none(ctx: AppContext) -> WebSettings | None:
    from local_ai_infra.webadmin.server import web_settings_for

    try:
        return web_settings_for(ctx)
    except (ConfigError, OSError):
        return None


def api_base_url(ctx: AppContext) -> str:
    """Loopback address of the API front (``api_front.bind:internal_port``)."""
    from local_ai_infra.apifront.server import front_settings_for

    cfg = front_settings_for(ctx)
    host = f"[{cfg.bind}]" if ":" in cfg.bind else cfg.bind
    return f"http://{host}:{cfg.internal_port}"


def public_api_base(ctx: AppContext, web: WebSettings | None) -> str | None:
    """``https://<first TLS name>:<server.api_port>`` shown to users with a personal token."""
    if web is None:
        return None
    name = web.server_names()[0]
    if ":" in name:
        name = f"[{name}]"
    return f"https://{name}:{ctx.settings.server.api_port}"


def build_state(
    ctx: AppContext,
    *,
    chat: ChatSettings | None = None,
    web: WebSettings | None = None,
    api_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    session_key: bytes | None = None,
    dev: bool = False,
    allowed_hosts: tuple[str, ...] = (),
) -> ChatState:
    from local_ai_infra.webchat.app import ChatState

    chat = chat or ctx.settings.chat
    web = web if web is not None else web_settings_or_none(ctx)
    key = session_key or read_session_key(ctx.paths)
    if key is None:
        raise ConfigError(
            "chat session signing key missing",
            hint="run 'sudo local-ai chat setup' (or the installer) to initialize the chat",
        )
    api = None
    if chat.frontend == "builtin":
        api = ApiFrontClient.from_paths(
            ctx.paths, api_url or api_base_url(ctx), transport=transport
        )
    oidc = None
    if chat.frontend == "librechat":
        from local_ai_infra.webchat.oidc import OidcProvider

        oidc = OidcProvider(ctx.paths)
    from local_ai_infra.webchat.sso import SsoService

    # Always present: SSO is enabled or not by its settings (sso.yaml is re-read on change).
    sso = SsoService(ctx.paths, chat.sso)
    return ChatState(
        ctx=ctx,
        chat=chat,
        web=web,
        sessions=ChatSessionManager(
            key,
            idle_seconds=chat.session_idle_minutes * 60,
            absolute_seconds=chat.session_absolute_hours * 3600,
        ),
        users=ChatUserStore(ctx.paths),
        history=History(history_file(ctx.paths), enabled=chat.history),
        audit=AuditLog(audit_path(ctx)),
        api=api,
        throttle=LoginThrottle(
            max_failures=chat.login_max_failures,
            base_seconds=chat.lockout_base_seconds,
            cap_seconds=chat.lockout_max_seconds,
        ),
        dev=dev,
        allowed_hosts=allowed_hosts,
        api_base=public_api_base(ctx, web),
        oidc=oidc,
        sso=sso,
    )


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def serve(ctx: AppContext, *, port: int | None = None) -> None:
    import uvicorn

    from local_ai_infra.webchat.app import create_app

    handler = logging.StreamHandler()
    handler.addFilter(_RedactFilter())
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("local_ai")
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    state = build_state(ctx)
    chat = state.chat
    listen = port or chat.internal_port
    ctx.console.info(
        f"chat service ({chat.frontend}) on http://{chat.bind}:{listen} (loopback; TLS by Caddy)"
    )
    uvicorn.run(
        create_app(state),
        host=chat.bind,
        port=listen,
        # Exactly one worker, never configurable: sessions (and their SSO index for
        # back-channel logout), throttling, stream counters, OIDC authorization codes and
        # pending SSO logins live in this process (a restart logs everybody out).
        workers=1,
        proxy_headers=False,  # X-Forwarded-For is read only from the loopback peer (Caddy)
        server_header=False,
        access_log=False,  # no URLs with conversation ids in the journal
        log_level="info",
    )
