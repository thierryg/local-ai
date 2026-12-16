# ruff: noqa: PLC0415 - Starlette/uvicorn (web extra) are imported only when serving
"""Composition root of the API front process (what ``local-ai api serve`` runs)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import httpx

from local_ai_infra.apifront.audit import AccessLog
from local_ai_infra.apifront.auth import ChatGatewayUsers, TokenAuthenticator
from local_ai_infra.apifront.config import ApiFrontSettings, load_api_front_settings
from local_ai_infra.apifront.routing import RoutingTable, Upstream, upstreams_from_settings
from local_ai_infra.core.console import redact
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError

if TYPE_CHECKING:
    from local_ai_infra.apifront.app import FrontState


def front_settings_for(ctx: AppContext) -> ApiFrontSettings:
    """``api_front:`` of config.yaml (once registered) merged with ``api-front.yaml``."""
    section: Any = getattr(ctx.settings, "api_front", None)
    base = section.model_dump() if section is not None else None
    return load_api_front_settings(ctx.paths.etc, base)


def allowed_hosts(ctx: AppContext, cfg: ApiFrontSettings) -> frozenset[str]:
    """Loopback names + the console's TLS names (Caddy keeps the client's Host) + extras."""
    from local_ai_infra.settings.web import load_web_settings

    names = {"localhost", "127.0.0.1", "::1"}
    names.update(h.lower().strip("[]") for h in cfg.allowed_hosts)
    try:
        web = load_web_settings(ctx.paths.etc, ctx.settings.web.model_dump())
        names.update(n.lower() for n in web.server_names())
    except (ConfigError, OSError) as exc:
        logging.getLogger("local_ai.apifront").warning("web settings unreadable: %s", exc)
    return frozenset(names)


def upstream_client(
    cfg: ApiFrontSettings, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    timeout = httpx.Timeout(
        connect=cfg.connect_timeout, read=cfg.read_timeout, write=cfg.write_timeout, pool=10.0
    )
    return httpx.AsyncClient(
        timeout=timeout,
        transport=transport,
        trust_env=False,  # never route runtime traffic through an HTTP(S)_PROXY
        follow_redirects=False,
        limits=httpx.Limits(max_connections=256, max_keepalive_connections=32),
    )


def build_state(
    ctx: AppContext,
    cfg: ApiFrontSettings | None = None,
    *,
    upstreams: list[Upstream] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FrontState:
    from local_ai_infra.apifront.ai_policy import AiPolicy
    from local_ai_infra.apifront.app import FrontState

    cfg = cfg or front_settings_for(ctx)
    bootstrap = ctx.paths.etc / "tokens" / "api.token" if cfg.accept_bootstrap_token else None
    log_path = None
    if cfg.access_log:
        log_path = ctx.paths.host(cfg.access_log_file) if cfg.access_log_file else None
        log_path = log_path or ctx.paths.logs / "api-access.log"
    return FrontState(
        cfg=cfg,
        auth=TokenAuthenticator(ctx.paths, scopes=cfg.token_scopes, bootstrap_file=bootstrap),
        routes=RoutingTable(
            upstreams if upstreams is not None else upstreams_from_settings(ctx, cfg), cfg
        ),
        client=upstream_client(cfg, transport),
        access=AccessLog(log_path),
        allowed_hosts=allowed_hosts(ctx, cfg),
        hosts_loader=lambda: allowed_hosts(ctx, cfg),
        chat_users=ChatGatewayUsers(ctx.paths),
        policy=AiPolicy.for_etc(ctx.paths.etc),
        adapters=_adapter_routes(ctx),
    )


def _adapter_routes(ctx: AppContext) -> dict[str, Any]:
    """Attached LoRA adapters (``models.adapters``); read at start (an adapter change
    restarts the API front through the configuration workflow)."""
    from local_ai_infra.core.errors import LocalAIError
    from local_ai_infra.models import adapters

    try:
        return dict(adapters.routes(ctx.settings))
    except (LocalAIError, OSError, ValueError) as exc:
        logging.getLogger("local_ai.apifront").warning("LoRA adapters ignored: %s", exc)
        return {}


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def serve(ctx: AppContext, *, port: int | None = None) -> None:
    import uvicorn

    from local_ai_infra.apifront.app import create_app

    handler = logging.StreamHandler()
    handler.addFilter(_RedactFilter())
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("local_ai")
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    state = build_state(ctx)
    cfg = state.cfg
    listen = port or cfg.internal_port
    ctx.console.info(
        f"API front on http://{cfg.bind}:{listen} (loopback; TLS by Caddy), "
        f"{len(state.routes.upstreams)} upstream(s)"
    )
    config = uvicorn.Config(
        create_app(state),
        host=cfg.bind,
        port=listen,
        access_log=False,  # our own access log has no query strings or headers
        server_header=False,
        date_header=False,
        proxy_headers=False,
        log_level="warning",
        timeout_graceful_shutdown=10,
        h11_max_incomplete_event_size=64 * 1024,
    )
    uvicorn.Server(config).run()
