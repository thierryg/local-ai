"""File-backed repositories of the console: admin accounts, API tokens, audit log.

Writes go through a :class:`~local_ai_infra.core.transaction.Transaction` passed by the
caller, so every change is atomic, backed up and journaled. Secrets are stored hashed only.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from local_ai_infra.core.console import redact
from local_ai_infra.core.errors import ConfigError, ConflictError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.webadmin import security

USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
CLIENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
SECRET_FILE_MODE = 0o600


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def web_dir(paths: Paths) -> Path:
    return paths.etc / "web"


def admins_file(paths: Paths) -> Path:
    return web_dir(paths) / "admins.json"


def session_key_file(paths: Paths) -> Path:
    return web_dir(paths) / "session.key"


def tokens_file(paths: Paths) -> Path:
    return paths.etc / "tokens" / "api-tokens.json"


def audit_file(paths: Paths) -> Path:
    return paths.logs / "web-audit.log"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{path}: unreadable: {exc}", hint="restore it from backups") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be an object")
    return data


def _dump(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


# -- admins -------------------------------------------------------------------------------
@dataclass
class Admin:
    username: str
    password_hash: str
    created: str
    updated: str


class AdminStore:
    """``/etc/local-ai/web/admins.json`` (mode 0600, owned by the service user)."""

    def __init__(self, paths: Paths) -> None:
        self.path = admins_file(paths)

    def load(self) -> dict[str, Admin]:
        data = _read_json(self.path)
        result: dict[str, Admin] = {}
        for item in data.get("admins", []):
            admin = Admin(
                **{k: item[k] for k in ("username", "password_hash", "created", "updated")}
            )
            result[admin.username] = admin
        return result

    def exists(self) -> bool:
        return bool(self.load())

    def authenticate(self, username: str, password: str) -> bool:
        admin = self.load().get(username)
        if admin is None:
            security.dummy_verify(password)
            return False
        return security.verify_password(admin.password_hash, password)

    def set_password(self, tx: Transaction, username: str, password: str) -> bool:
        """Create or update an account. Returns True when the account was created."""
        if not USERNAME_RE.match(username):
            raise UsageError(
                f"invalid admin user name: {username!r}",
                hint="lowercase letters, digits, '_', '.', '-' (max 32, starts with a letter)",
            )
        security.enforce_password_policy(username, password)
        admins = self.load()
        stamp = now_iso()
        created = username not in admins
        previous = admins.get(username)
        admins[username] = Admin(
            username=username,
            password_hash=security.hash_password(password),
            created=previous.created if previous else stamp,
            updated=stamp,
        )
        payload = {"version": 1, "admins": [asdict(a) for a in admins.values()]}
        tx.mkdir(self.path.parent, mode=0o700)
        tx.write_file(self.path, _dump(payload), mode=SECRET_FILE_MODE)
        return created


def ensure_session_key(tx: Transaction, paths: Paths) -> None:
    """Create the HMAC key that signs session cookies (kept across upgrades)."""
    path = session_key_file(paths)
    if path.exists():
        return
    tx.mkdir(path.parent, mode=0o700)
    tx.write_file(path, secrets.token_hex(32).encode() + b"\n", mode=SECRET_FILE_MODE)


def read_session_key(paths: Paths) -> bytes | None:
    path = session_key_file(paths)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return bytes.fromhex(text) if len(text) >= 64 else None


# -- API tokens -------------------------------------------------------------------------
Scope = Literal["inference", "admin"]


@dataclass
class TokenRecord:
    id: str
    client: str
    scope: str
    digest: str
    hint: str
    created: str
    created_by: str
    revoked: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.revoked is None

    def public(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("digest")
        data["active"] = self.active
        return data


class TokenStore:
    """Per-client API tokens: only SHA-256 digests are stored; the secret is shown once."""

    def __init__(self, paths: Paths, *, token_bytes: int = 32) -> None:
        self.path = tokens_file(paths)
        self.token_bytes = token_bytes

    def load(self) -> list[TokenRecord]:
        data = _read_json(self.path)
        return [TokenRecord(**item) for item in data.get("tokens", [])]

    def _save(self, tx: Transaction, records: list[TokenRecord]) -> None:
        payload = {"version": 1, "tokens": [asdict(r) for r in records]}
        tx.mkdir(self.path.parent, mode=0o750)
        tx.write_file(self.path, _dump(payload), mode=0o640)

    def create(
        self, tx: Transaction, client: str, scope: str, actor: str
    ) -> tuple[TokenRecord, str]:
        if not CLIENT_NAME_RE.match(client):
            raise UsageError(
                f"invalid client name: {client!r}",
                hint="letters, digits, space, '.', '_', '-' (max 64 characters)",
            )
        if scope not in ("inference", "admin"):
            raise UsageError(f"invalid token scope: {scope!r}")
        records = self.load()
        if any(r.client == client and r.scope == scope and r.active for r in records):
            raise ConflictError(
                f"an active {scope} token already exists for {client!r}",
                hint="revoke it first, or choose another client name",
            )
        secret = security.new_token(self.token_bytes)
        record = TokenRecord(
            id="tok_" + secrets.token_hex(6),
            client=client,
            scope=scope,
            digest=security.token_digest(secret),
            hint=secret[:8] + "...",
            created=now_iso(),
            created_by=actor,
        )
        records.append(record)
        self._save(tx, records)
        return record, secret

    def revoke(self, tx: Transaction, token_id: str) -> TokenRecord:
        records = self.load()
        for record in records:
            if record.id == token_id and record.active:
                record.revoked = now_iso()
                self._save(tx, records)
                return record
        raise UsageError(f"no active token with id {token_id!r}")

    def match(self, secret: str, scope: str) -> TokenRecord | None:
        digest = security.token_digest(secret)
        found: TokenRecord | None = None
        for record in self.load():
            # Compare every record (no early exit) in constant time.
            if security.constant_time_equal(record.digest, digest) and record.active:
                found = record
        return found if found is not None and found.scope == scope else None


# -- audit -----------------------------------------------------------------------------
_SECRET_KEYS = re.compile(r"(?i)password|secret|token|key|authorization|cookie|csrf")


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("***" if _SECRET_KEYS.search(str(k)) else _scrub(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v) for v in value]
    if isinstance(value, str):
        return redact(value)[:500]
    return value


class AuditLog:
    """JSON Lines audit trail of every admin action (``/var/log/local-ai/web-audit.log``).

    Separate from debug logs (ai-security.md §7.8). Never contains secrets: keys that look
    like secrets are masked and values go through :func:`redact`.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def record(
        self,
        *,
        actor: str | None,
        action: str,
        result: str = "ok",
        target: str | None = None,
        ip: str | None = None,
        **details: Any,
    ) -> None:
        entry = {
            "time": now_iso(),
            "actor": actor or "-",
            "ip": ip,
            "action": action,
            "target": target,
            "result": result,
            "details": _scrub(details),
        }
        line = json.dumps(entry, sort_keys=True, default=str) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line)

    def tail(self, limit: int = 200) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        entries: list[dict[str, Any]] = []
        for line in reversed(lines):
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries
