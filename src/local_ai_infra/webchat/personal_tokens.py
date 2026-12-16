"""Personal API tokens of chat users (CLI / IDE clients bound to a chat account).

A personal token is an ordinary ``inference`` token of the console's
:class:`~local_ai_infra.webadmin.stores.TokenStore` whose record carries
``extra={"owner": <username>, "label": ..., "expires": <ISO UTC>, "kind": "personal"}`` and
whose client name is ``user:<username>/<label>``. The API front treats ``owner`` as a chat
identity: the owner must exist and be enabled, the owner's ``allowed_models`` apply (on top
of any token-level ``models``) and usage is labelled ``chat:<username>``.

Rules (``chat.personal_tokens``, ``chat.personal_token_max_per_user``,
``chat.personal_token_max_days``): every personal token expires; the number of active,
unexpired tokens per user is capped; only an enabled user may receive one. Disabling a
user keeps the tokens but the API front refuses them; deleting a user revokes them.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from local_ai_infra.core.errors import ConflictError, UsageError
from local_ai_infra.webadmin.stores import TokenRecord, TokenStore
from local_ai_infra.webchat.users import ChatUserStore

if TYPE_CHECKING:
    from local_ai_infra.core.paths import Paths
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.settings.chat import ChatSettings

PERSONAL_KIND = "personal"
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,47}$")


def personal_client_name(username: str, label: str) -> str:
    return f"user:{username}/{label}"


def is_personal(record: TokenRecord) -> bool:
    return isinstance(record.extra, dict) and bool(record.extra.get("owner"))


def owner_of(record: TokenRecord) -> str | None:
    if not isinstance(record.extra, dict):
        return None
    owner = record.extra.get("owner")
    return str(owner) if owner else None


def expired(record: TokenRecord, now: datetime | None = None) -> bool:
    raw = record.extra.get("expires") if isinstance(record.extra, dict) else None
    if not raw:
        return False
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) >= when


def _usable(record: TokenRecord, username: str, now: datetime) -> bool:
    return record.active and owner_of(record) == username and not expired(record, now)


def list_personal_tokens(paths: Paths, username: str) -> list[TokenRecord]:
    """Every personal token of ``username`` (active, revoked and expired), oldest first."""
    return [r for r in TokenStore(paths).load() if owner_of(r) == username]


def create_personal_token(
    tx: Transaction,
    paths: Paths,
    settings: ChatSettings,
    username: str,
    label: str,
    *,
    expires_days: int | None,
    actor: str,
) -> tuple[TokenRecord, str]:
    """Create a personal token; the secret is returned once and never stored."""
    if not settings.personal_tokens:
        raise UsageError("personal API tokens are disabled", hint="set chat.personal_tokens: true")
    label = label.strip()
    if not LABEL_RE.match(label):
        raise UsageError(
            f"invalid token label: {label!r}",
            hint="letters, digits, space, '.', '_', '-' (max 48 characters)",
        )
    days = settings.personal_token_max_days if expires_days is None else expires_days
    if not 1 <= days <= settings.personal_token_max_days:
        raise UsageError(f"a personal token is valid 1 to {settings.personal_token_max_days} days")
    user = ChatUserStore(paths).get(username)
    if user is None or user.disabled:
        raise UsageError(f"no enabled chat user named {username!r}")
    now = datetime.now(UTC)
    expires = (now + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    limit = settings.personal_token_max_per_user

    def quota(records: list[TokenRecord]) -> None:
        if sum(1 for r in records if _usable(r, username, now)) >= limit:
            raise ConflictError(
                f"chat user {username!r} already has {limit} active personal token(s)",
                hint="revoke one first",
            )

    return TokenStore(paths).create(
        tx,
        personal_client_name(username, label),
        "inference",
        actor,
        extra={"owner": username, "label": label, "expires": expires, "kind": PERSONAL_KIND},
        internal=True,
        check=quota,
    )


def revoke_personal_token(
    tx: Transaction, paths: Paths, username: str, token_id: str, actor: str
) -> TokenRecord:
    """Revoke one of ``username``'s tokens. A token of someone else is reported exactly
    like an unknown one (no probing of other users' token ids)."""
    del actor  # recorded by the caller's audit trail; the record keeps the revocation time
    try:
        return TokenStore(paths).revoke(
            tx, token_id, check=lambda record: owner_of(record) == username
        )
    except UsageError:
        raise UsageError(f"no active personal token {token_id!r} for {username!r}") from None


def revoke_all_for_user(tx: Transaction, paths: Paths, username: str, actor: str) -> int:
    """Revoke every active personal token of ``username``; returns how many."""
    del actor
    return len(TokenStore(paths).revoke_where(tx, lambda r: owner_of(r) == username))


__all__ = [
    "PERSONAL_KIND",
    "create_personal_token",
    "expired",
    "is_personal",
    "list_personal_tokens",
    "owner_of",
    "personal_client_name",
    "revoke_all_for_user",
    "revoke_personal_token",
]
