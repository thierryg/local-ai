"""What a chat user needs to connect CLI clients from a workstation (read-only helpers).

* :func:`client_setup_info`: API front URL and port, TLS mode, private CA fingerprint and the
  ready-to-copy ``local-ai clients login`` command. Meant for the "My account" page (setup
  block shown after a personal token is created) and served as JSON by
  ``GET /_auth/client-setup.json`` (signed-in users only).
* ``GET /_auth/ca.pem``: the server's private root certificate, **only** in TLS mode
  ``internal``. A CA certificate is public material (no key, no secret), so the route needs
  no session: ``local-ai clients login --fetch-ca`` downloads it before the user has any
  trusted channel, then makes the user confirm its SHA-256 fingerprint (trust on first use).
  Nothing else is exposed; ``letsencrypt`` / ``provided`` modes answer 404.

Where the CA is read (first readable wins):

1. ``/etc/local-ai/public/local-ca.pem`` (:data:`PUBLIC_CA_FILE`): a world-readable copy the
   installer exports from Caddy's ``tls internal`` root (the chat service runs as
   ``local-ai`` and normally cannot read Caddy's data directory);
2. Caddy's root itself (``/var/lib/local-ai-caddy/caddy/pki/authorities/local/root.crt``)
   when readable;
3. fingerprint only, from the certificate status file of the console (``local_ca.sha256``
   of ``/var/lib/local-ai-cert/status.json``): the page can show it, the CA cannot be
   downloaded.

Wiring (one line in ``webchat/app.py``, next to the other ``register_*_routes`` calls)::

    register_client_setup_routes(app, state)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from local_ai_infra.clients.profile import fingerprint, pem_certificates
from local_ai_infra.core.errors import IntegrityError

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.web import WebSettings
    from local_ai_infra.webchat.app import ChatState

PUBLIC_CA_FILE = "/etc/local-ai/public/local-ca.pem"
CERT_STATUS_FILE = "/var/lib/local-ai-cert/status.json"
CA_ROUTE = "/_auth/ca.pem"
SETUP_ROUTE = "/_auth/client-setup.json"
QUICKSTART = "docs/users/cli-quickstart.md"


def _readable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.R_OK)


def ca_sources(ctx: AppContext) -> list[Path]:
    from local_ai_infra.webadmin.caddy import CaddyLayout  # noqa: PLC0415 - server side only

    return [ctx.paths.host(PUBLIC_CA_FILE), CaddyLayout.from_ctx(ctx).local_ca_root()]


def read_ca(ctx: AppContext, web: WebSettings | None) -> bytes | None:
    """PEM of the private CA in TLS mode ``internal``; ``None`` otherwise or if unreadable."""
    if web is None or web.tls_mode != "internal":
        return None
    for path in ca_sources(ctx):
        if not _readable(path):
            continue
        try:
            data = path.read_bytes()
            pem_certificates(data)
        except (OSError, IntegrityError):
            continue
        return data
    return None


def _status_fingerprint(ctx: AppContext) -> str | None:
    try:
        data = json.loads(ctx.paths.host(CERT_STATUS_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    local_ca = data.get("local_ca") if isinstance(data, dict) else None
    value = local_ca.get("sha256") if isinstance(local_ca, dict) else None
    return str(value) if value else None


def client_setup_info(
    ctx: AppContext,
    web: WebSettings | None,
    *,
    api_base: str | None,
    api_port: int,
    chat_public_port: int = 443,
) -> dict[str, Any]:
    """Everything the account page (or a script) needs to show the CLI setup. No secret."""
    tls_mode = web.tls_mode if web is not None else None
    server = api_base or f"https://<server>:{api_port}"
    ca: dict[str, Any] | None = None
    login = ["local-ai", "clients", "login", "--server", server]
    if tls_mode == "internal":
        pem = read_ca(ctx, web)
        sha256 = fingerprint(pem_certificates(pem)[0]) if pem else _status_fingerprint(ctx)
        ca = {"downloadable": pem is not None, "path": CA_ROUTE, "sha256": sha256}
        if pem is not None:
            login.append("--fetch-ca")
            if chat_public_port != 443 and web is not None:
                host = server.split("://", 1)[-1].rsplit(":", 1)[0]
                login += ["--chat-url", f"https://{host}:{chat_public_port}"]
            if sha256:
                login += ["--ca-fingerprint", sha256]
    return {
        "server": server,
        "api_base": f"{server}/v1",
        "api_port": api_port,
        "tls_mode": tls_mode,
        "ca": ca,
        "commands": {
            "install_tool": "uv tool install local-ai-infra   # or: pipx install local-ai-infra",
            "login": " ".join(login),
            "setup": "local-ai clients setup",
            "install_all": "local-ai clients install --all",
        },
        "docs": QUICKSTART,
    }


def register_client_setup_routes(app: FastAPI, state: ChatState) -> None:
    """``GET /_auth/ca.pem`` (public, internal TLS only) and ``/_auth/client-setup.json``."""
    from local_ai_infra.webchat.app import require_user  # noqa: PLC0415

    @app.get(CA_ROUTE, include_in_schema=False)
    def ca_pem() -> Response:
        pem = read_ca(state.ctx, state.web)
        if pem is None:
            raise HTTPException(404, "No private certificate authority is published here.")
        return Response(
            pem,
            media_type="application/x-pem-file",
            headers={
                "Content-Disposition": 'attachment; filename="local-ai-ca.pem"',
                "Cache-Control": "public, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.get(SETUP_ROUTE, include_in_schema=False)
    def client_setup(request: Request) -> Response:
        require_user(request)
        info = client_setup_info(
            state.ctx,
            state.web,
            api_base=state.api_base,
            api_port=state.ctx.settings.server.api_port,
            chat_public_port=state.chat.public_port,
        )
        return JSONResponse(info, headers={"Cache-Control": "no-store"})
