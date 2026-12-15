"""Client authentication: console tokens (``api-tokens.json``) and the bootstrap token.

The token store is the web console's :class:`~local_ai_infra.webadmin.stores.TokenStore`
(SHA-256 digests, ``revoked`` timestamp). It is re-read only when the file changes (mtime,
size, inode), so a token created or revoked in the console applies to the next request
without a restart. Every record is compared in constant time (no early exit).

Optional per-token policy, read from ``TokenRecord.extra`` when present (the console does
not write them yet; operators may add them): ``models`` (list of allowed model names or
fnmatch patterns) and ``expires`` (ISO 8601 UTC).
"""

from __future__ import annotations

import fnmatch
import logging
import os
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.paths import Paths
from local_ai_infra.webadmin import security
from local_ai_infra.webadmin.stores import TokenRecord, TokenStore

log = logging.getLogger("local_ai.apifront")

BOOTSTRAP_ID = "bootstrap"


@dataclass(frozen=True)
class ClientIdentity:
    """Who is calling. ``label`` is what logs and metrics show (never the secret)."""

    id: str
    label: str
    allowed_models: tuple[str, ...] | None = None

    def may_use(self, model: str) -> bool:
        if self.allowed_models is None:
            return True
        return any(fnmatch.fnmatchcase(model, pattern) for pattern in self.allowed_models)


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
            models = found.extra.get("models") if isinstance(found.extra, dict) else None
            allowed = tuple(str(m) for m in models) if isinstance(models, list) else None
            return ClientIdentity(found.id, found.client, allowed)
        if boot_match:
            return ClientIdentity(BOOTSTRAP_ID, BOOTSTRAP_ID)
        return None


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
