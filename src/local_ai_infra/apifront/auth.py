"""Client authentication: console tokens (``api-tokens.json``) and the bootstrap token.

The token store is the web console's :class:`~local_ai_infra.webadmin.stores.TokenStore`
(SHA-256 digests, ``revoked`` timestamp). It is re-read only when the file changes (mtime,
size, inode), so a token created or revoked in the console applies to the next request
without a restart. Every record is compared in constant time (no early exit).

Optional per-token policy, read from ``TokenRecord.extra`` when present (the console does
not write them yet; operators may add them): ``models`` (list of allowed model names or
fnmatch patterns) and ``expires`` (ISO 8601 UTC).

Chat gateway (decision C-4, ``docs/architecture/web-chat.md``): a token of scope
``chat-gateway`` is only valid together with an identity header (``extra.user_header``,
default ``X-Local-AI-User``) naming an enabled chat user of ``/etc/local-ai/chat/users.json``
(:class:`ChatGatewayUsers`). The identity is then ``chat:<username>`` with the user's
allowed models. Any other token's identity header is ignored, never trusted.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.paths import Paths
from local_ai_infra.webadmin import security
from local_ai_infra.webadmin.stores import TokenRecord, TokenStore
from local_ai_infra.webchat.frontends.base import GATEWAY_SCOPE, USER_HEADER
from local_ai_infra.webchat.users import (
    EMAIL_RE,
    USERNAME_RE,
    ChatGroup,
    ChatUser,
    ChatUserStore,
    effective_models,
)

log = logging.getLogger("local_ai.apifront")

BOOTSTRAP_ID = "bootstrap"
CHAT_LABEL_PREFIX = "chat:"
_HEADER_NAME_RE = re.compile(r"^X-[A-Za-z0-9-]{1,62}$")
MAX_IDENTITY_VALUE = 254


def _allowed(patterns: tuple[str, ...] | None, model: str) -> bool:
    if patterns is None:
        return True
    return any(fnmatch.fnmatchcase(model, pattern) for pattern in patterns)


@dataclass(frozen=True)
class ClientIdentity:
    """Who is calling. ``label`` is what logs and metrics show (never the secret).

    For the chat gateway, ``id`` stays the token id, ``user`` is the chat user, ``label`` is
    ``chat:<user>`` and both the token's and the user's model lists apply."""

    id: str
    label: str
    allowed_models: tuple[str, ...] | None = None
    scope: str = "inference"
    user_header: str | None = None
    """Gateway tokens only: the header carrying the chat user (from ``extra.user_header``)."""
    user: str | None = None
    user_models: tuple[str, ...] | None = None
    owner: str | None = None
    """Personal tokens only: the chat user the token belongs to (``extra.owner``)."""

    @property
    def gateway(self) -> bool:
        return self.scope == GATEWAY_SCOPE

    @property
    def bucket(self) -> str:
        """Rate-limit and stream-cap key: per chat user behind the shared gateway token."""
        return f"{self.id}:{self.label}" if self.user else self.id

    def may_use(self, model: str) -> bool:
        return _allowed(self.allowed_models, model) and _allowed(self.user_models, model)


def credential_path(path: Path, environ: dict[str, str] | None = None) -> Path:
    """systemd ``LoadCredential=`` copy of ``path`` when present (``api.token`` -> ``api-token``).

    The token files are ``0600 root``; the service reads them through
    ``$CREDENTIALS_DIRECTORY`` (systemd.exec(5), verified 2026-12-15).
    """
    env = os.environ if environ is None else environ
    directory = env.get("CREDENTIALS_DIRECTORY")
    if directory:
        candidate = Path(directory) / path.name.replace(".", "-")
        if candidate.exists():
            return candidate
    return path


class _FileCache:
    """Re-read a file only when its (mtime, size, inode) changes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stamp: tuple[int, int, int] | None = None

    def changed(self) -> bool:
        try:
            st = self.path.stat()
            stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            stamp = None
        if stamp == self._stamp and stamp is not None:
            return False
        self._stamp = stamp
        return True


def read_secret_file(path: Path) -> str | None:
    try:
        return credential_path(path).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


class TokenAuthenticator:
    def __init__(
        self,
        paths: Paths,
        *,
        scopes: tuple[str, ...] = ("inference",),
        bootstrap_file: Path | None = None,
    ) -> None:
        self.store = TokenStore(paths)
        self.scopes = scopes
        self._store_cache = _FileCache(self.store.path)
        self._records: list[TokenRecord] = []
        self.bootstrap_file = credential_path(bootstrap_file) if bootstrap_file else None
        self._boot_cache = _FileCache(self.bootstrap_file) if self.bootstrap_file else None
        self._bootstrap_digest: str | None = None
        self._lock = threading.Lock()

    @property
    def records(self) -> list[TokenRecord]:
        self._reload()
        return list(self._records)

    def _reload(self) -> None:
        with self._lock:
            if self._store_cache.changed():
                try:
                    self._records = self.store.load()
                    log.info("token store loaded: %d record(s)", len(self._records))
                except (ConfigError, TypeError) as exc:
                    # Keep the last good set: a half-written file must not lock everyone out.
                    log.warning("token store unreadable, keeping previous tokens: %s", exc)
                except PermissionError as exc:
                    log.warning("token store not readable by this service: %s", exc)
                    self._records = []
            if self._boot_cache is not None and self._boot_cache.changed():
                secret = read_secret_file(self.bootstrap_file) if self.bootstrap_file else None
                self._bootstrap_digest = security.token_digest(secret) if secret else None

    def authenticate(
        self, secret: str | None, *, now: datetime | None = None
    ) -> ClientIdentity | None:
        if not secret or len(secret) > 512:
            return None
        self._reload()
        digest = security.token_digest(secret)
        found: TokenRecord | None = None
        for record in self._records:
            # Constant-time comparison of every record, no early exit.
            if security.constant_time_equal(record.digest, digest):
                found = record
        boot = self._bootstrap_digest
        boot_match = boot is not None and security.constant_time_equal(boot, digest)
        if found is not None:
            if not found.active or found.scope not in self.scopes or _expired(found, now):
                return None
            extra = found.extra if isinstance(found.extra, dict) else {}
            models = extra.get("models")
            allowed = tuple(str(m) for m in models) if isinstance(models, list) else None
            header = None
            if found.scope == GATEWAY_SCOPE:
                header = str(extra.get("user_header") or USER_HEADER)
            owner = extra.get("owner")
            return ClientIdentity(
                found.id,
                found.client,
                allowed,
                scope=found.scope,
                user_header=header,
                owner=str(owner) if owner else None,
            )
        if boot_match:
            return ClientIdentity(BOOTSTRAP_ID, BOOTSTRAP_ID)
        return None


class GatewayDenied(Exception):
    """A gateway request without a usable chat identity (answered 403)."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


class ChatGatewayUsers:
    """Resolve the chat user of a gateway request from ``/etc/local-ai/chat/users.json``.

    The store (users and groups, one file) is re-read when the file changes (mtime, size,
    inode), so a user disabled or deleted in the console is refused at the next request
    (decision C-8). The identity is a username or the user's e-mail address."""

    def __init__(self, paths: Paths) -> None:
        self.store = ChatUserStore(paths)
        self._cache = _FileCache(self.store.path)
        self._users: dict[str, ChatUser] = {}
        self._groups: dict[str, ChatGroup] = {}
        self._lock = threading.Lock()

    def users(self) -> dict[str, ChatUser]:
        return self.snapshot()[0]

    def snapshot(self) -> tuple[dict[str, ChatUser], dict[str, ChatGroup]]:
        with self._lock:
            if self._cache.changed():
                try:
                    users, groups = self.store.load(), self.store.load_groups()
                    self._users, self._groups = users, groups
                    log.info("chat user store loaded: %d user(s)", len(self._users))
                except ConfigError as exc:
                    # Keep the last good set, as for tokens: a half-written file must not
                    # lock every chat user out (writers replace the file atomically anyway).
                    log.warning("chat user store unreadable, keeping previous users: %s", exc)
                except OSError as exc:
                    log.warning("chat user store not readable by this service: %s", exc)
                    self._users, self._groups = {}, {}  # fail closed
            return dict(self._users), dict(self._groups)

    def resolve(self, identity: ClientIdentity, values: Sequence[str]) -> ClientIdentity:
        """The chat identity carried by the identity header ``values`` (all its copies).

        Raises :class:`GatewayDenied` when the header is missing, repeated with different
        values, malformed, or names an unknown or disabled user."""
        header = identity.user_header or USER_HEADER
        if not _HEADER_NAME_RE.match(header):
            raise GatewayDenied("chat gateway token misconfigured", "bad-header-name")
        cleaned = {v.strip() for v in values}
        if not cleaned or cleaned == {""}:
            raise GatewayDenied(f"chat gateway requests require the {header} header", "missing")
        if len(cleaned) != 1:
            raise GatewayDenied(f"conflicting {header} headers", "conflict")
        raw = cleaned.pop()
        if not _well_formed(raw):
            raise GatewayDenied(f"invalid {header} header", "malformed")
        return self._bind(identity, raw)

    def resolve_owner(self, identity: ClientIdentity) -> ClientIdentity:
        """A personal token: its owner must exist and be enabled; the owner's models apply."""
        owner = identity.owner or ""
        if identity.gateway or not USERNAME_RE.match(owner):
            raise GatewayDenied("personal token misconfigured", "bad-owner")
        return self._bind(identity, owner)

    def _bind(self, identity: ClientIdentity, login: str) -> ClientIdentity:
        users, groups = self.snapshot()
        user = self.store.find(login, users)
        if user is None or user.disabled:
            # Same answer for unknown and disabled: no account enumeration.
            raise GatewayDenied("chat user unknown or disabled", "unknown-or-disabled")
        allowed = effective_models(user, groups)
        return replace(
            identity,
            label=CHAT_LABEL_PREFIX + user.username,
            user=user.username,
            user_models=tuple(allowed) if allowed is not None else None,
        )


def _well_formed(raw: str) -> bool:
    """A username (exact, lowercase) or an e-mail address (case-insensitive)."""
    if len(raw) > MAX_IDENTITY_VALUE:
        return False
    if "@" in raw:
        return bool(EMAIL_RE.match(raw))
    return bool(USERNAME_RE.match(raw))


def _expired(record: TokenRecord, now: datetime | None) -> bool:
    raw = record.extra.get("expires") if isinstance(record.extra, dict) else None
    if not raw:
        return False
    try:
        when = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return True  # unparsable expiry: fail closed
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) >= when


def extract_secret(authorization: str | None, api_key: str | None) -> str | None:
    """``Authorization: Bearer <t>`` (ANTHROPIC_AUTH_TOKEN, OpenAI SDKs) or ``x-api-key``
    (ANTHROPIC_API_KEY). Claude Code's ``apiKeyHelper`` sends both with the same value."""
    if authorization:
        scheme, _, value = authorization.strip().partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    if api_key and api_key.strip():
        return api_key.strip()
    return None
