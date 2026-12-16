# ruff: noqa: PLC0415 - peer subsystems (webadmin, front ends) are imported lazily
"""Deployment of the web chat: plan, install, verify, uninstall, status.

Called by the installer (``local-ai install --chat ...``) and by ``local-ai chat setup`` /
``uninstall`` / ``status``. Every host change goes through the caller's transaction.

Common to every front end (``docs/architecture/web-chat.md`` §7-§8):

* ``/etc/local-ai/chat`` (0750, service user): ``users.json`` and the session key;
* ``/etc/local-ai/chat/session.key``: HMAC key of the chat sessions (created once, 0600);
* the chat gateway token (``webchat.gateway``), scope ``chat-gateway``;
* ``/var/lib/local-ai/chat`` (0750, service user): history and front-end data;
* ``local-ai-chat.service`` (``systemd/local-ai-chat.service``), enabled and started;
* ``/etc/local-ai/caddy/conf.d/chat.caddy`` (:func:`~local_ai_infra.webchat.caddy.render_chat_site`)
  and a reload of ``local-ai-caddy.service``.

The chat is published by the console's Caddy: without the console (``web`` is ``None``)
:func:`plan_chat` refuses with a :class:`UsageError`. There is deliberately no loopback-only
fallback: a login page over plain HTTP would expose passwords on any forwarded port.

``/var/lib/local-ai/chat/deployed.json`` records what was deployed (front end and chat
settings), so a switch of front end uninstalls the previous one (data kept) and a settings
change restarts the service.
"""

from __future__ import annotations

import json
import re
import time
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.runtimes import systemd
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webchat.auth import ensure_session_key, session_key_file
from local_ai_infra.webchat.caddy import SITE_FILE, render_chat_site
from local_ai_infra.webchat.frontends import get_frontend
from local_ai_infra.webchat.frontends.base import (
    CHAT_UNIT,
    GATEWAY_CLIENT,
    ChatCheck,
    ChatPlan,
    PlannedChatStep,
)
from local_ai_infra.webchat.history import History, chat_data_dir, history_file
from local_ai_infra.webchat.users import ChatUserStore, chat_dir

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

CADDY_UNIT = "local-ai-caddy.service"
MARKER = "deployed.json"


# -- paths and rendering --------------------------------------------------------------------
def site_path(ctx: AppContext) -> Path:
    from local_ai_infra.webadmin.caddy import CaddyLayout

    return CaddyLayout.from_ctx(ctx).confd / SITE_FILE


def marker_path(ctx: AppContext) -> Path:
    return chat_data_dir(ctx.paths) / MARKER


def deployed(ctx: AppContext) -> dict[str, Any] | None:
    """What :func:`install_chat` last deployed (``None``: nothing)."""
    try:
        data = json.loads(marker_path(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def render_chat_unit(ctx: AppContext, frontend: str = "builtin") -> str:
    """``systemd/local-ai-chat.service`` with the configured service account and Python.

    The ``LoadCredential`` of the gateway token is kept for the built-in UI only: with Open
    WebUI or LibreChat the chat service never calls the API front, the token does not exist,
    and a missing credential file would stop the unit from starting."""
    import sys

    server = ctx.settings.server
    text = (systemd.templates_dir() / CHAT_UNIT).read_text(encoding="utf-8")
    user = systemd.safe_token(server.service_user, "service user")
    group = systemd.safe_token(server.service_group, "service group")
    python = systemd.safe_token(sys.executable, "python interpreter")
    if frontend != "builtin":
        text = re.sub(r"\nLoadCredential=chat-gateway-token:[^\n]*", "", text)
    return (
        text.replace("\nUser=local-ai\n", f"\nUser={user}\n")
        .replace("\nGroup=local-ai\n", f"\nGroup={group}\n")
        .replace("ExecStart=/opt/local-ai/venv/bin/python ", f"ExecStart={python} ")
    )


def _require_web(web: WebSettings | None) -> WebSettings:
    if web is None:
        raise UsageError(
            "the web chat is published by the console's Caddy (TLS), which is not installed",
            hint="install the console first (sudo local-ai web setup), or drop --chat",
        )
    return web


def gateway_client(frontend: str) -> str:
    """API front client (gateway token) used by ``frontend``: ``chat-gateway`` for the
    built-in UI, the front end's own client (``GATEWAY_CLIENT`` of its module) otherwise."""
    if frontend == "builtin":
        return GATEWAY_CLIENT
    module = import_module(f"local_ai_infra.webchat.frontends.{frontend}")
    return str(getattr(module, "GATEWAY_CLIENT", f"{GATEWAY_CLIENT}-{frontend}"))


def gateway_file_hint(client: str) -> str:
    return f"/etc/local-ai/tokens/{client}.token"


# -- plan --------------------------------------------------------------------------------------
def plan_chat(ctx: AppContext, chat: ChatSettings, web: WebSettings | None) -> ChatPlan:
    """Read-only: what :func:`install_chat` will do (raises when impossible)."""
    web = _require_web(web)
    render_chat_site(web, chat)  # port clashes and TLS problems surface in the plan
    frontend = get_frontend(chat.frontend).plan(ctx)
    url = chat.public_url(web.server_names()[0])
    previous = deployed(ctx)
    steps = [
        PlannedChatStep(
            f"unit {CHAT_UNIT}",
            f"login, sessions, forward-auth on {chat.bind}:{chat.internal_port} (loopback)",
        ),
        PlannedChatStep("session key", str(session_key_file(ctx.paths)) + " (created once, 0600)"),
        PlannedChatStep("data directory", str(chat_data_dir(ctx.paths))),
        PlannedChatStep(
            "Caddy site",
            f"{site_path(ctx)}: {url} (TLS {web.tls_mode}), then reload Caddy"
            " (before the front end: LibreChat trusts Caddy's CA and calls the public URL)",
        ),
    ]
    if chat.frontend == "builtin":
        steps.insert(
            2,
            PlannedChatStep(
                "chat gateway token",
                f"client {GATEWAY_CLIENT}, {gateway_file_hint(GATEWAY_CLIENT)}",
            ),
        )
    if previous and previous.get("frontend") not in (None, chat.frontend):
        steps.append(
            PlannedChatStep(
                f"switch front end {previous['frontend']} -> {chat.frontend}",
                "the previous front end is removed; its data is kept",
            )
        )
    data_dirs = [str(chat_data_dir(ctx.paths))]
    data_dirs += [d for d in frontend.data_dirs if d not in data_dirs]
    return ChatPlan(
        frontend=chat.frontend,
        steps=steps + frontend.steps,
        units=[CHAT_UNIT, *frontend.units],
        images=list(frontend.images),
        data_dirs=data_dirs,
    )


# -- install ------------------------------------------------------------------------------------
def install_chat(
    ctx: AppContext,
    tx: Transaction,
    plan: ChatPlan,
    chat: ChatSettings,
    web: WebSettings | None,
) -> None:
    """Install or update the chat (idempotent): a second run changes nothing."""
    from local_ai_infra.webchat.gateway import ensure_gateway_token, revoke_gateway_token

    web = _require_web(web)
    server = ctx.settings.server
    owner = f"{server.service_user}:{server.service_group}"
    previous = deployed(ctx)
    if previous and previous.get("frontend") not in (None, chat.frontend):
        old = str(previous["frontend"])
        ctx.console.step(f"chat: removing the previous front end {old} (data kept)")
        get_frontend(old).uninstall(ctx, tx, keep_data=True)

    ctx.console.step(f"web chat ({chat.frontend})")
    for directory in (chat_dir(ctx.paths), chat_data_dir(ctx.paths)):
        tx.mkdir(directory, mode=0o750)
        tx.run(["chown", owner, str(directory)], description=f"{directory} owned by {owner}")
    key_created = ensure_session_key(tx, ctx.paths)
    if key_created:
        tx.run(
            ["chown", owner, str(session_key_file(ctx.paths))],
            description="chat session key owned by the service user",
        )
    store = ChatUserStore(ctx.paths)
    if store.path.exists():
        tx.run(
            ["chown", owner, str(store.path)], description="chat users owned by the service user"
        )
    if chat.frontend == "builtin":
        ensure_gateway_token(ctx, tx)
    else:
        # The chat service calls the API front only for the built-in UI; Open WebUI and
        # LibreChat have their own gateway client (created by their install).
        revoke_gateway_token(ctx, tx, GATEWAY_CLIENT)

    fingerprint = {"frontend": chat.frontend, "chat": chat.model_dump(mode="json")}
    settings_changed = tx.write_file(
        marker_path(ctx), (json.dumps(fingerprint, indent=2, sort_keys=True) + "\n").encode(),
        mode=0o640,
    )  # fmt: skip
    unit_changed = tx.write_file(
        systemd.unit_path(ctx, CHAT_UNIT), render_chat_unit(ctx, chat.frontend).encode(), mode=0o644
    )
    if unit_changed:
        systemd.daemon_reload(tx)
    result = systemd.activate(
        ctx, tx, CHAT_UNIT, changed=unit_changed or settings_changed or key_created
    )
    systemd.report(ctx, CHAT_UNIT, result)

    # Site first: LibreChat needs Caddy's internal CA and the public chat URL at install time
    # (OpenID discovery through Caddy on loopback), so a first install works in one run.
    site = site_path(ctx)
    tx.mkdir(site.parent, mode=0o755)
    if tx.write_file(site, render_chat_site(web, chat).encode(), mode=0o644):
        _reload_caddy(ctx, tx)

    get_frontend(chat.frontend).install(ctx, tx, plan)
    ctx.console.ok(f"web chat: {chat.public_url(web.server_names()[0])}")


def _reload_caddy(ctx: AppContext, tx: Transaction) -> None:
    if not systemd.unit_path(ctx, CADDY_UNIT).exists():
        ctx.console.warn(f"{CADDY_UNIT} is not installed: the chat site is not published yet")
        return
    tx.run(
        ["systemctl", "reload-or-restart", CADDY_UNIT],
        description=f"reload {CADDY_UNIT} (chat site)",
        hint=f"journalctl -u {CADDY_UNIT} -e",
    )


# -- verify --------------------------------------------------------------------------------------
def probe_local(
    chat: ChatSettings, path: str, *, accept_html: bool = False, timeout: float = 3.0
) -> tuple[int | None, str]:
    """``(status, Location)`` of a GET on the chat service's loopback port."""
    import httpx

    host = f"[{chat.bind}]" if ":" in chat.bind else chat.bind
    headers = {"Host": "localhost"}
    if accept_html:
        headers |= {"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}
    try:
        response = httpx.get(
            f"http://{host}:{chat.internal_port}{path}",
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        )
    except httpx.HTTPError:
        return None, ""
    return response.status_code, response.headers.get("location", "")


def verify_chat(
    ctx: AppContext,
    plan: ChatPlan,
    chat: ChatSettings,
    *,
    attempts: int = 10,
    delay: float = 1.0,
) -> list[ChatCheck]:
    """Post-install checks on loopback (Caddy is checked by the console's own verify)."""
    checks: list[ChatCheck] = []
    res = ctx.cmd.run(["systemctl", "is-active", CHAT_UNIT], mutating=False, check=False)
    state = res.stdout.strip() or "unknown"
    checks.append(ChatCheck(f"service {CHAT_UNIT}", state == "active", state))
    status: int | None = None
    for attempt in range(max(1, attempts)):
        status, _ = probe_local(chat, "/_auth/healthz")
        if status == 200:
            break
        if attempt + 1 < attempts:
            time.sleep(delay)
    checks.append(
        ChatCheck(
            "chat service health", status == 200, f"/_auth/healthz -> {status or 'no answer'}"
        )
    )
    gate, _ = probe_local(chat, "/_auth/verify")
    checks.append(
        ChatCheck(
            "login gate (forward-auth without a session is refused)",
            gate == 401,
            f"/_auth/verify -> {gate or 'no answer'}",
        )
    )
    checks += get_frontend(plan.frontend).verify(ctx, plan)
    return checks


# -- uninstall -------------------------------------------------------------------------------------
def uninstall_chat(ctx: AppContext, tx: Transaction, *, keep_data: bool) -> None:
    """Remove the chat (unit, Caddy site, gateway token, front end). Accounts are kept.

    ``keep_data=False`` also deletes the history database and the session key; the account
    store (``users.json``) is kept either way: it belongs to the console's administrators.
    """
    from local_ai_infra.webchat.gateway import revoke_gateway_token

    previous = deployed(ctx)
    name = str(previous.get("frontend")) if previous else ctx.settings.chat.frontend
    get_frontend(name).uninstall(ctx, tx, keep_data=keep_data)
    unit = systemd.unit_path(ctx, CHAT_UNIT)
    if unit.exists():
        tx.run(
            ["systemctl", "disable", "--now", CHAT_UNIT],
            undo=["systemctl", "enable", "--now", CHAT_UNIT],
            description=f"stop {CHAT_UNIT}",
            check=False,
        )
        tx.remove_file(unit)
        systemd.daemon_reload(tx)
    if tx.remove_file(site_path(ctx)):
        _reload_caddy(ctx, tx)
    revoke_gateway_token(ctx, tx, GATEWAY_CLIENT)  # the front end revoked its own client
    tx.remove_file(marker_path(ctx))
    if not keep_data:
        db = history_file(ctx.paths)
        for path in (db, Path(f"{db}-wal"), Path(f"{db}-shm"), session_key_file(ctx.paths)):
            tx.remove_file(path)
    ctx.console.ok("web chat removed" + (" (data kept)" if keep_data else ""))


# -- status --------------------------------------------------------------------------------
def chat_status(ctx: AppContext) -> dict[str, Any]:
    """State for ``local-ai chat status`` and ``doctor`` (no secrets, no message content)."""
    from local_ai_infra.webchat.gateway import gateway_token_file
    from local_ai_infra.webchat.server import web_settings_or_none

    chat = ctx.settings.chat
    web = web_settings_or_none(ctx)
    previous = deployed(ctx)
    res = ctx.cmd.run(["systemctl", "is-active", CHAT_UNIT], mutating=False, check=False)
    health, _ = probe_local(chat, "/_auth/healthz", timeout=2.0)
    active = str(previous.get("frontend")) if previous else chat.frontend
    client = gateway_client(active)
    users: dict[str, Any]
    try:
        accounts = ChatUserStore(ctx.paths).all()
        users = {
            "total": len(accounts),
            "disabled": sum(1 for u in accounts if u.disabled),
            "must_change_password": sum(1 for u in accounts if u.must_change_password),
        }
    except (ConfigError, OSError) as exc:
        users = {"error": getattr(exc, "message", str(exc))}
    history: dict[str, Any]
    try:
        history = History(history_file(ctx.paths), enabled=chat.history).stats()
    except Exception as exc:  # noqa: BLE001 - sqlite errors of any kind are reported, not raised
        history = {"error": str(exc)}
    return {
        "enabled": chat.enabled,
        "frontend": chat.frontend,
        "deployed_frontend": previous.get("frontend") if previous else None,
        "url": chat.public_url(web.server_names()[0]) if web is not None else None,
        "internal": f"{chat.bind}:{chat.internal_port}",
        "service": res.stdout.strip() or "unknown",
        "health": health == 200,
        "caddy_site": site_path(ctx).exists(),
        "gateway_client": client,
        "gateway_token": gateway_token_file(ctx.paths, client).exists(),
        "session_key": session_key_file(ctx.paths).exists(),
        "users": users,
        "history": history,
        "retention_days": chat.history_retention_days,
        "personal_tokens": chat.personal_tokens,
    }
