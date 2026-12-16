"""The chat gateway token: how chat front ends authenticate to the API front (decision C-4).

Every front end (built-in, Open WebUI, LibreChat) reaches models through the API front with
one API token of scope ``chat-gateway`` **plus** an identity header (``X-Local-AI-User`` by
default) naming the chat user. The API front accepts that header only together with a
gateway token, re-reads ``/etc/local-ai/chat/users.json`` and applies the user's
``allowed_models``; usage is attributed to ``chat:<username>``.

The token lives in the console's token store (SHA-256 digest only, like every API token)
and its secret in ``/etc/local-ai/tokens/<client>.token`` (mode 0600, owned by the service
user), which the chat service and the front-end containers read. Administrators cannot
create this scope from the console (:data:`~local_ai_infra.webadmin.stores.INTERNAL_SCOPES`).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from local_ai_infra.core.errors import UsageError
from local_ai_infra.webadmin import security
from local_ai_infra.webadmin.stores import SECRET_FILE_MODE, TokenRecord, TokenStore
from local_ai_infra.webchat.frontends.base import GATEWAY_CLIENT, GATEWAY_SCOPE, USER_HEADER

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.paths import Paths
    from local_ai_infra.core.transaction import Transaction

HEADER_NAME_RE = re.compile(r"^X-[A-Za-z0-9-]{1,62}$")
"""Identity header names accepted in ``extra.user_header`` (a custom ``X-`` header only,
never ``Authorization``, ``Cookie``, ``Host``...)."""
GATEWAY_ACTOR = "local-ai"


def valid_user_header(name: str) -> bool:
    return bool(HEADER_NAME_RE.match(name))


def gateway_token_file(paths: Paths, client: str = GATEWAY_CLIENT) -> Path:
    """``/etc/local-ai/tokens/<client>.token``."""
    return paths.etc / "tokens" / f"{client}.token"


def read_gateway_token(paths: Paths, client: str = GATEWAY_CLIENT) -> str | None:
    """The gateway secret (``$CREDENTIALS_DIRECTORY`` copy first), ``None`` when absent."""
    from local_ai_infra.apifront.auth import read_secret_file  # noqa: PLC0415 - no cycle

    return read_secret_file(gateway_token_file(paths, client))


def active_gateway_records(store: TokenStore, client: str = GATEWAY_CLIENT) -> list[TokenRecord]:
    return [r for r in store.load() if r.client == client and r.scope == GATEWAY_SCOPE and r.active]


def _matching(records: list[TokenRecord], secret: str | None, user_header: str) -> bool:
    if not secret:
        return False
    digest = security.token_digest(secret)
    found = False
    for record in records:  # every record, constant time
        header = record.extra.get("user_header", USER_HEADER)
        if security.constant_time_equal(record.digest, digest) and header == user_header:
            found = True
    return found


def ensure_gateway_token(
    ctx: AppContext,
    tx: Transaction,
    *,
    client: str = GATEWAY_CLIENT,
    user_header: str = USER_HEADER,
    actor: str = GATEWAY_ACTOR,
) -> Path:
    """Idempotently provide the gateway token of ``client``; return its secret file.

    * The file holds a secret matching an active ``chat-gateway`` record with the same
      ``user_header``: nothing changes.
    * Otherwise (file missing, stale or for another header): every active gateway record of
      ``client`` is revoked, a new token is created (``extra={"user_header": ...}``) and its
      secret written to the file (0600, owned by ``server.service_user``).

    Every change goes through ``tx`` (rolled back with the rest of the operation).
    """
    if not valid_user_header(user_header):
        raise UsageError(
            f"invalid identity header name: {user_header!r}",
            hint="a custom header such as X-Local-AI-User",
        )
    store = TokenStore(ctx.paths)
    path = gateway_token_file(ctx.paths, client)
    records = active_gateway_records(store, client)
    current = path.read_text(encoding="utf-8").strip() if path.is_file() else None
    if _matching(records, current, user_header):
        ctx.console.verbose(f"chat gateway token of {client!r} is up to date ({path})")
        return path
    for record in records:
        store.revoke(tx, record.id)
        ctx.console.info(f"revoked stale chat gateway token {record.id}")
    record, secret = store.create(
        tx, client, GATEWAY_SCOPE, actor, extra={"user_header": user_header}, internal=True
    )
    tx.mkdir(path.parent, mode=0o750)
    tx.write_file(path, secret.encode("utf-8") + b"\n", mode=SECRET_FILE_MODE)
    server = ctx.settings.server
    tx.run(
        ["chown", f"{server.service_user}:{server.service_group}", str(path)],
        description="chat gateway token owned by the service user",
    )
    ctx.console.ok(f"chat gateway token {record.id} created for {client!r} (secret in {path})")
    return path


def rotate_gateway_token(
    ctx: AppContext,
    tx: Transaction,
    client: str = GATEWAY_CLIENT,
    *,
    actor: str = GATEWAY_ACTOR,
) -> Path:
    """New secret for ``client`` (same identity header); the old token stops at once.

    Consumers read the file at start: restart them afterwards (the console does it)."""
    store = TokenStore(ctx.paths)
    records = active_gateway_records(store, client)
    header = str(records[-1].extra.get("user_header") or USER_HEADER) if records else USER_HEADER
    path = gateway_token_file(ctx.paths, client)
    tx.remove_file(path)
    return ensure_gateway_token(ctx, tx, client=client, user_header=header, actor=actor)


def revoke_gateway_token(
    ctx: AppContext, tx: Transaction, client: str = GATEWAY_CLIENT
) -> list[TokenRecord]:
    """Revoke every active gateway token of ``client`` and remove its secret file."""
    store = TokenStore(ctx.paths)
    revoked = [store.revoke(tx, record.id) for record in active_gateway_records(store, client)]
    tx.remove_file(gateway_token_file(ctx.paths, client))
    for record in revoked:
        ctx.console.ok(f"chat gateway token {record.id} revoked")
    return revoked


__all__ = [
    "HEADER_NAME_RE",
    "active_gateway_records",
    "ensure_gateway_token",
    "gateway_token_file",
    "read_gateway_token",
    "revoke_gateway_token",
    "rotate_gateway_token",
    "valid_user_header",
]
