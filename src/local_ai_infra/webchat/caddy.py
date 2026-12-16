"""Caddy site block of the web chat on ``chat.public_port`` (decisions C-2, C-5, D-02).

Written to ``/etc/local-ai/caddy/conf.d/chat.caddy``, imported by the console's Caddyfile:
same Caddy, same TLS names, mode and ACME account as the console and the API site.

* ``builtin``: every request goes to ``local-ai-chat.service`` (login and chat UI).
* ``openwebui`` / ``librechat``: ``/_auth/*`` goes to the chat service (login, password,
  account page); everything else is first checked with ``forward_auth`` against
  ``/_auth/verify`` and only then proxied to the front-end container, with the identity
  headers copied from the chat service's answer.

Header hygiene, in this order:

1. at site level, ``request_header -X-Local-AI-*`` and the usual trusted-identity names (the
   site-level ``request_header`` runs before any ``handle``): a client can never send its own
   identity (C-5);
2. inside one ``route`` (which keeps the written order; within one block the default
   directive order would put ``forward_auth`` before ``request_header``): ``forward_auth``
   with ``copy_headers X-Local-AI-User X-Local-AI-Email X-Local-AI-Name``;
3. the console's and the chat's session cookies are removed from the ``Cookie`` header
   before the request reaches a third-party front end: host-only cookies are shared by every
   port of a host, so without this the container would see the console session;
4. ``reverse_proxy`` with ``flush_interval -1`` (SSE) and Caddy's transparent WebSocket
   support.

Directives verified against https://caddyserver.com/docs/caddyfile/directives (Caddy 2.11,
2026-12-15) and validated with ``caddy adapt`` of the pinned Caddy 2.11.9 in the tests.
"""

from __future__ import annotations

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webchat.auth import CONSOLE_COOKIE_NAMES, COOKIE_NAME, DEV_COOKIE_NAME
from local_ai_infra.webchat.frontends.base import EMAIL_HEADER, NAME_HEADER, USER_HEADER

SITE_FILE = "chat.caddy"
BUILTIN_MAX_BODY = "4MB"
"""The built-in UI's largest request is ``/api/chat`` (2 MiB, ``webchat.app.MAX_CHAT_BODY``)."""
FRONTEND_MAX_BODY = "100MB"
"""Third-party front ends accept document uploads (RAG); 100 MB is the documented ceiling."""
STRIPPED_HEADERS = (
    "X-Local-AI-*",
    "Remote-User",
    "Remote-Email",
    "Remote-Name",
    "Remote-Groups",
    "X-Remote-User",
    "X-Forwarded-User",
    "X-Forwarded-Email",
    "X-Forwarded-Preferred-Username",
    "X-Auth-Request-*",
)
"""Identity headers a client may never send (ours, and the common trusted-header names)."""


def _upstream(bind: str, port: int) -> str:
    return f"[{bind}]:{port}" if ":" in bind else f"{bind}:{port}"


def _cookie_strip_lines(indent: str) -> list[str]:
    names = (*CONSOLE_COOKIE_NAMES, COOKIE_NAME, DEV_COOKIE_NAME)
    alternatives = "|".join(n.replace("-", "\\-") for n in names)
    # One cookie per match ("name=value" plus its separator), the rest is left untouched.
    return [f'{indent}request_header Cookie "(^|;\\s*)({alternatives})=[^;]*" ""']


def render_chat_site(web: WebSettings, chat: ChatSettings) -> str:
    """The site block for ``chat.public_port`` (raises :class:`ConfigError` on port clashes)."""
    # Lazy: importing apifront.caddy before local_ai_infra.settings is an import cycle.
    from local_ai_infra.apifront.caddy import _address, _tls_lines  # noqa: PLC0415

    if chat.public_port in (web.public_port, web.http_port):
        raise ConfigError(
            f"chat.public_port {chat.public_port} collides with a console port",
            hint="choose another chat port (local-ai chat setup --port)",
        )
    addresses = ", ".join(_address(n, chat.public_port) for n in web.server_names())
    service = _upstream(chat.bind, chat.internal_port)
    builtin = chat.frontend == "builtin"
    lines = [
        "# Managed by local-ai-infra: web chat (docs/administration/web-chat.md).",
        f"# Front end: {chat.frontend}. Login, sessions and the identity check: "
        f"local-ai-chat.service ({service}).",
        f"{addresses} {{",
        *_tls_lines(web),
        "\trequest_body {",
        f"\t\tmax_size {BUILTIN_MAX_BODY if builtin else FRONTEND_MAX_BODY}",
        "\t}",
        "\theader {",
        '\t\tStrict-Transport-Security "max-age=31536000"',
        '\t\tX-Content-Type-Options "nosniff"',
        '\t\tReferrer-Policy "no-referrer"',
        "\t\t-Server",
        "\t}",
        "\t# A client never sends its own identity (decision C-5).",
        *[f"\trequest_header -{name}" for name in STRIPPED_HEADERS],
    ]
    if builtin:
        lines += [
            "\treverse_proxy " + service + " {",
            "\t\tflush_interval -1",
            "\t}",
            "}",
        ]
        return "\n".join(lines) + "\n"
    frontend = _upstream(chat.bind, chat.frontend_port)
    lines += [
        "\thandle /_auth/* {",
        f"\t\treverse_proxy {service}",
        "\t}",
        "\thandle {",
        "\t\troute {",
        f"\t\t\tforward_auth {service} {{",
        "\t\t\t\turi /_auth/verify",
        f"\t\t\t\tcopy_headers {USER_HEADER} {EMAIL_HEADER} {NAME_HEADER}",
        "\t\t\t}",
        *_cookie_strip_lines("\t\t\t"),
        f"\t\t\treverse_proxy {frontend} {{",
        "\t\t\t\tflush_interval -1",
        "\t\t\t}",
        "\t\t}",
        "\t}",
        "}",
    ]
    return "\n".join(lines) + "\n"
