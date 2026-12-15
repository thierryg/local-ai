"""Caddy site block publishing the API front on ``server.api_port`` (TLS, decision D-02).

Written to ``/etc/local-ai/caddy/conf.d/api-front.caddy``, which the console's Caddyfile
imports (``import <confd>/*.caddy``), so the console and the API share one Caddy, one
certificate policy and one ACME account. Directives verified against
https://caddyserver.com/docs/caddyfile/directives (Caddy 2.11, 2026-12-15):

* ``reverse_proxy ... { flush_interval -1 }``: flush every write, no response buffering
  (mandatory for SSE: Claude Code stalls behind a buffering proxy, clients.md §2);
* no ``encode``: compressing an event stream would delay events;
* ``request_body { max_size }`` mirrors ``api_front.max_body_bytes``;
* no ``log`` directive: Caddy's access log redacts ``Authorization`` but not ``x-api-key``;
* only ``/v1/*`` is published; ``/metrics``, ``/healthz``, ``/readyz`` and
  ``/internal/routes`` stay on loopback (the front also refuses them when forwarded).
"""

from __future__ import annotations

import ipaddress

from local_ai_infra.apifront.config import ApiFrontSettings
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.web import LETSENCRYPT_PRODUCTION, LETSENCRYPT_STAGING, WebSettings


def _address(name: str, port: int) -> str:
    try:
        if ipaddress.ip_address(name).version == 6:
            name = f"[{name}]"
    except ValueError:
        pass  # a DNS name
    return f"https://{name}:{port}"


def _tls_lines(web: WebSettings) -> list[str]:
    if web.tls_mode == "internal":
        return ["\ttls internal"]
    if web.tls_mode == "provided":
        if not (web.cert_file and web.key_file):
            raise ConfigError("provided TLS mode requires cert_file and key_file")
        return [f"\ttls {web.cert_file} {web.key_file}"]
    if not web.acme_email:
        raise ConfigError("letsencrypt mode requires an ACME e-mail address")
    ca = LETSENCRYPT_STAGING if web.acme_staging else LETSENCRYPT_PRODUCTION
    # Port 8443 is not 443: only HTTP-01 on port 80 can validate (as for the console).
    return [
        "\ttls {",
        "\t\tissuer acme {",
        f"\t\t\tdir {ca}",
        f"\t\t\temail {web.acme_email}",
        "\t\t\tdisable_tlsalpn_challenge",
        "\t\t}",
        "\t}",
    ]


def render_site_block(web: WebSettings, api: ApiFrontSettings, public_port: int) -> str:
    if public_port in (web.public_port, web.http_port):
        raise ConfigError(
            f"server.api_port {public_port} collides with a console port",
            hint="choose another server.api_port (default 8443)",
        )
    addresses = ", ".join(_address(n, public_port) for n in web.server_names())
    upstream = f"{api.bind}:{api.internal_port}"
    if ":" in api.bind:
        upstream = f"[{api.bind}]:{api.internal_port}"
    lines = [
        "# Managed by local-ai-infra: authenticated API front (docs/administration/api-front.md).",
        "# Token checks, routing and limits happen in local-ai-api.service (loopback).",
        f"{addresses} {{",
        *_tls_lines(web),
        "\trequest_body {",
        f"\t\tmax_size {api.max_body_bytes}",
        "\t}",
        "\theader {",
        '\t\tStrict-Transport-Security "max-age=31536000"',
        '\t\tX-Content-Type-Options "nosniff"',
        "\t\t-Server",
        "\t}",
        # No Caddy access log here: it would record the x-api-key header (Caddy only redacts
        # Authorization/Cookie). local-ai-api writes its own secret-free access log.
        "\thandle /v1/* {",
        f"\t\treverse_proxy {upstream} {{",
        "\t\t\tflush_interval -1",
        "\t\t}",
        "\t}",
        "\thandle {",
        '\t\trespond "Not found" 404',
        "\t}",
        "}",
    ]
    return "\n".join(lines) + "\n"
