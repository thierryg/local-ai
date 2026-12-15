# ruff: noqa: PLC0415 - lazy imports keep optional dependencies and peer subsystems out of import time
"""Composition root of the console process (what ``local-ai web serve`` runs)."""

from __future__ import annotations

import secrets
import tempfile
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.paths import Paths
from local_ai_infra.settings.web import WebSettings, load_web_settings
from local_ai_infra.webadmin.jobs import JobManager
from local_ai_infra.webadmin.security import LoginThrottle, SessionManager
from local_ai_infra.webadmin.services import Services, build_services
from local_ai_infra.webadmin.stores import (
    AdminStore,
    AuditLog,
    TokenStore,
    audit_file,
    read_session_key,
)


def web_settings_for(ctx: AppContext) -> WebSettings:
    """``web:`` from config.yaml (when the section is registered) merged with web.yaml."""
    section: Any = getattr(ctx.settings, "web", None)
    base = section.model_dump() if section is not None else None
    return load_web_settings(ctx.paths.etc, base)


def build_state(
    ctx: AppContext,
    *,
    services: Services | None = None,
    settings: WebSettings | None = None,
    dev: bool = False,
    sampler_interval: float = 10.0,
    allowed_hosts: tuple[str, ...] = (),
    certs: Any = None,
) -> Any:
    from local_ai_infra.webadmin.app import WebState
    from local_ai_infra.webadmin.cert_view import HostCertService

    settings = settings or web_settings_for(ctx)
    key = read_session_key(ctx.paths)
    if key is None:
        if not dev:
            raise ConfigError(
                "session signing key missing",
                hint="run 'sudo local-ai web setup' to initialize the console",
            )
        key = secrets.token_bytes(32)
    return WebState(
        ctx=ctx,
        settings=settings,
        services=services or build_services(ctx),
        sessions=SessionManager(
            key,
            idle_seconds=settings.session_idle_minutes * 60,
            absolute_seconds=settings.session_absolute_hours * 3600,
        ),
        admins=AdminStore(ctx.paths),
        tokens=TokenStore(ctx.paths, token_bytes=ctx.settings.security.token_bytes),
        audit=AuditLog(audit_file(ctx.paths)),
        jobs=JobManager(
            workers=settings.job_workers,
            state_file=ctx.paths.state / "web" / "jobs.json",
        ),
        throttle=LoginThrottle(
            max_failures=settings.login_max_failures,
            base_seconds=settings.lockout_base_seconds,
            cap_seconds=settings.lockout_max_seconds,
        ),
        dev=dev,
        allowed_hosts=allowed_hosts,
        sampler_interval=sampler_interval,
        certs=certs if certs is not None else HostCertService(ctx, settings),
    )


def prepare_dev_root(ctx: AppContext) -> tuple[AppContext, Path]:
    """Relocate a dev instance under a temporary root with a throwaway admin account.

    The generated password is written to ``<root>/dev-password`` (mode 0600), never printed.
    """
    from local_ai_infra.webadmin.stores import AdminStore

    root = Path(tempfile.mkdtemp(prefix="local-ai-web-dev-"))
    dev_ctx = AppContext(
        console=ctx.console, paths=Paths(root), runner=ctx.runner, interactive=False
    )
    password = secrets.token_urlsafe(18)
    with dev_ctx.transaction("web-dev-admin") as tx:
        AdminStore(dev_ctx.paths).set_password(tx, "admin", password)
    secret_file = root / "dev-password"
    secret_file.touch(mode=0o600)
    secret_file.write_text(password + "\n", encoding="utf-8")
    return dev_ctx, secret_file


def serve(ctx: AppContext, *, dev: bool = False, port: int | None = None) -> None:
    import uvicorn

    from local_ai_infra.webadmin.app import create_app
    from local_ai_infra.webadmin.demo import DemoCerts, demo_services

    if dev:
        ctx, secret_file = prepare_dev_root(ctx)
        ctx.console.warn("DEVELOPMENT MODE: demo data, plain HTTP, temporary root")
        ctx.console.info(f"dev login: user 'admin', password in {secret_file}")
        # letsencrypt with a demo name so the Certificates page shows the renewal actions.
        dev_settings = WebSettings(
            internal_port=port or 8090,
            tls_mode="letsencrypt",
            domain="ai.example.org",
            acme_email="ops@example.org",
        )
        state = build_state(
            ctx,
            services=demo_services(),
            dev=True,
            settings=dev_settings,
            certs=DemoCerts(dev_settings),
        )
    else:
        state = build_state(ctx)
    settings = state.settings
    listen = port or settings.internal_port
    ctx.console.info(f"console listening on http://{settings.bind}:{listen}/admin/")
    uvicorn.run(
        create_app(state),
        host=settings.bind,
        port=listen,
        workers=1,  # sessions and jobs live in process memory (documented)
        proxy_headers=False,  # X-Forwarded-For is read only from the loopback peer (Caddy)
        server_header=False,
        log_level="info",
    )
