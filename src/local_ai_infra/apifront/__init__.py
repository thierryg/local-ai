"""Authenticated API front of local-ai (decision D-02): the only door to the runtimes.

Clients (Claude Code, OpenCode, Codex...) talk to ``https://<host>:<server.api_port>``. Caddy
terminates TLS there and proxies ``/v1/*`` to this ASGI application on loopback
(``api_front.internal_port``), which:

* authenticates per-client tokens (``/etc/local-ai/tokens/api-tokens.json``, managed by the
  web console) and the installer's bootstrap token;
* routes each request by its ``model`` to the runtime serving it, injecting the runtime's own
  key (the client token is never forwarded);
* streams SSE through without buffering, enforces rate and concurrency limits, writes an
  access log without prompts or secrets and exposes ``local_ai_api_*`` metrics.

See ``docs/administration/api-front.md``. The package imports Starlette lazily (``app``,
``server``): ``config``, ``auth``, ``routing`` and ``caddy`` import with the base install.
"""

from __future__ import annotations
