"""File-backed repositories of the console: admin accounts, API tokens, audit log.

Writes go through a :class:`~local_ai_infra.core.transaction.Transaction` passed by the
caller, so every change is atomic, backed up and journaled. Secrets are stored hashed only.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator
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
PERSONAL_CLIENT_RE = re.compile(r"^user:[a-z_][a-z0-9_.-]{0,31}/[A-Za-z0-9][A-Za-z0-9 ._-]{0,47}$")
"""Client name of a chat user's personal token: ``user:<username>/<label>``."""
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


def _theme_of(value: Any) -> str | None:
    """A stored color theme (``light``/``dark``), ``None`` when unset, ``system`` or unknown."""
    from local_ai_infra.webadmin.theme import stored  # noqa: PLC0415

    return stored(value)


def _language_of(value: Any) -> str | None:
    """A stored language code, ``None`` when unset or no longer available."""
    from local_ai_infra.i18n.languages import BY_CODE  # noqa: PLC0415

    return value if isinstance(value, str) and value in BY_CODE else None


# -- admins -------------------------------------------------------------------------------
@dataclass
class Admin:
    username: str
    password_hash: str
    created: str
    updated: str
    email: str = ""
    """Optional; receives security alerts (CVE e-mails) when SMTP is configured."""
    language: str | None = None
    """UI and e-mail language (``None``: automatic, see ``docs/administration/i18n.md``)."""
    theme: str | None = None
    """Color theme, ``light`` or ``dark`` (``None``: follow the system, ``webadmin/theme.py``)."""


class AdminStore:
    """``/etc/local-ai/web/admins.json`` (mode 0600, owned by the service user)."""

    def __init__(self, paths: Paths) -> None:
        self.path = admins_file(paths)

    def load(self) -> dict[str, Admin]:
        data = _read_json(self.path)
        result: dict[str, Admin] = {}
        for item in data.get("admins", []):
            admin = Admin(
                **{k: item[k] for k in ("username", "password_hash", "created", "updated")},
                email=str(item.get("email") or ""),
                language=_language_of(item.get("language")),
                theme=_theme_of(item.get("theme")),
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
            email=previous.email if previous else "",
            language=previous.language if previous else None,
            theme=previous.theme if previous else None,
        )
        self._save(tx, admins)
        return created

    def set_email(self, tx: Transaction, username: str, email: str) -> Admin:
        """Set (or, with ``""``, clear) the alert address of an administrator."""
        from local_ai_infra.notify.settings import ADDRESS_RE  # noqa: PLC0415

        email = email.strip()
        if email and (len(email) > 254 or not ADDRESS_RE.match(email)):
            raise UsageError(f"not a single e-mail address: {email[:80]!r}")
        admins = self.load()
        admin = admins.get(username)
        if admin is None:
            raise UsageError(f"no administrator named {username!r}")
        admin.email = email
        admin.updated = now_iso()
        self._save(tx, admins)
        return admin

    def set_language(self, tx: Transaction, username: str, language: str | None) -> Admin:
        """Set (or, with ``None``/``""``, clear) the UI language of an administrator."""
        from local_ai_infra.i18n.languages import check_language  # noqa: PLC0415

        try:
            code = check_language(language)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        admins = self.load()
        admin = admins.get(username)
        if admin is None:
            raise UsageError(f"no administrator named {username!r}")
        admin.language = code
        admin.updated = now_iso()
        self._save(tx, admins)
        return admin

    def set_theme(self, tx: Transaction, username: str, theme: str | None) -> Admin:
        """Set (or, with ``None``/``""``/``system``, clear) the color theme of an admin."""
        if theme and _theme_of(theme) is None and theme != "system":
            raise UsageError(f"unknown theme: {theme[:20]!r}")
        admins = self.load()
        admin = admins.get(username)
        if admin is None:
            raise UsageError(f"no administrator named {username!r}")
        admin.theme = _theme_of(theme)
        admin.updated = now_iso()
        self._save(tx, admins)
        return admin

    def _save(self, tx: Transaction, admins: dict[str, Admin]) -> None:
        payload = {"version": 1, "admins": [asdict(a) for a in admins.values()]}
        tx.mkdir(self.path.parent, mode=0o700)
        tx.write_file(self.path, _dump(payload), mode=SECRET_FILE_MODE, inherit_owner=True)

    def create(self, tx: Transaction, username: str, password: str) -> None:
        """Add an administrator; refuses an existing name (use :meth:`set_password`)."""
        if username in self.load():
            raise ConflictError(f"administrator {username!r} already exists")
        self.set_password(tx, username, password)

    def delete(self, tx: Transaction, username: str) -> None:
        """Remove an administrator; the last one can never be removed."""
        admins = self.load()
        if username not in admins:
            raise UsageError(f"no administrator named {username!r}")
        if len(admins) == 1:
            raise UsageError("the last administrator cannot be deleted")
        del admins[username]
        self._save(tx, admins)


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
Scope = Literal["inference", "admin", "chat-gateway"]
PUBLIC_SCOPES: tuple[str, ...] = ("inference", "admin")
"""Scopes an administrator may create from the console (UI and ``/admin/api/tokens``)."""
INTERNAL_SCOPES: tuple[str, ...] = ("chat-gateway",)
"""Scopes created by local-ai itself only (``create(..., internal=True)``): the chat gateway
token is written by ``local-ai chat setup`` (:mod:`local_ai_infra.webchat.gateway`)."""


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
    """Per-client API tokens: only SHA-256 digests are stored; the secret is shown once.

    Writers (console, CLI, chat service for personal tokens) serialize the whole
    load-modify-save cycle on an ``fcntl`` lock (``api-tokens.json.lock``)."""

    def __init__(self, paths: Paths, *, token_bytes: int = 32) -> None:
        self.path = tokens_file(paths)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.token_bytes = token_bytes

    def load(self) -> list[TokenRecord]:
        data = _read_json(self.path)
        return [TokenRecord(**item) for item in data.get("tokens", [])]

    def _save(self, tx: Transaction, records: list[TokenRecord]) -> None:
        payload = {"version": 1, "tokens": [asdict(r) for r in records]}
        tx.mkdir(self.path.parent, mode=0o750)
        tx.write_file(self.path, _dump(payload), mode=0o640, inherit_owner=True)

    @contextlib.contextmanager
    def locked(self, tx: Transaction) -> Iterator[list[TokenRecord]]:
        """Exclusive load-modify-save: yields the records, saves them on normal exit.

        Not re-entrant (``flock`` on a second descriptor would wait for the first)."""
        tx.mkdir(self.path.parent, mode=0o750)
        fd: int | None = None
        if self.path.parent.is_dir():  # absent only in dry-run
            # Read-only descriptor: flock() does not need write access, so a lock file
            # created by root (CLI) stays usable by the console's service user.
            fd = os.open(self.lock_path, os.O_RDONLY | os.O_CREAT, 0o640)
        try:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            records = self.load()
            yield records
            self._save(tx, records)
        finally:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def create(
        self,
        tx: Transaction,
        client: str,
        scope: str,
        actor: str,
        *,
        extra: dict[str, Any] | None = None,
        internal: bool = False,
        check: Callable[[list[TokenRecord]], None] | None = None,
    ) -> tuple[TokenRecord, str]:
        """Create a token; ``internal=True`` also allows :data:`INTERNAL_SCOPES` and
        personal-token client names (``user:<name>/<label>``, with ``extra.owner``).

        ``extra`` is stored as is in the record (per-token policy such as ``models``,
        ``expires``, ``owner``, or the gateway's ``user_header``). ``check`` runs under the
        lock on the current records (quota checks) and raises to refuse."""
        extra = dict(extra or {})
        personal = "owner" in extra
        if personal and not internal:
            raise UsageError("personal tokens are created for a chat user only")
        pattern = PERSONAL_CLIENT_RE if personal else CLIENT_NAME_RE
        if not pattern.match(client):
            raise UsageError(
                f"invalid client name: {client!r}",
                hint="letters, digits, space, '.', '_', '-' (max 64 characters)",
            )
        if scope in INTERNAL_SCOPES and not internal:
            raise UsageError(
                f"tokens of scope {scope!r} are managed by local-ai itself",
                hint="the chat gateway token is created by 'local-ai chat setup'",
            )
        if scope not in PUBLIC_SCOPES + INTERNAL_SCOPES:
            raise UsageError(f"invalid token scope: {scope!r}")
        with self.locked(tx) as records:
            if any(r.client == client and r.scope == scope and r.active for r in records):
                raise ConflictError(
                    f"an active {scope} token already exists for {client!r}",
                    hint="revoke it first, or choose another client name",
                )
            if check is not None:
                check(records)
            secret = security.new_token(self.token_bytes)
            record = TokenRecord(
                id="tok_" + secrets.token_hex(6),
                client=client,
                scope=scope,
                digest=security.token_digest(secret),
                hint=secret[:8] + "...",
                created=now_iso(),
                created_by=actor,
                extra=extra,
            )
            records.append(record)
        return record, secret

    def revoke(
        self,
        tx: Transaction,
        token_id: str,
        *,
        check: Callable[[TokenRecord], bool] | None = None,
    ) -> TokenRecord:
        """Revoke an active token; ``check(record)`` false = treated as not found."""
        with self.locked(tx) as records:
            for record in records:
                if record.id == token_id and record.active and (check is None or check(record)):
                    record.revoked = now_iso()
                    return record
            raise UsageError(f"no active token with id {token_id!r}")

    def revoke_where(
        self, tx: Transaction, predicate: Callable[[TokenRecord], bool]
    ) -> list[TokenRecord]:
        """Revoke every active token matching ``predicate`` (one locked write)."""
        with self.locked(tx) as records:
            stamp = now_iso()
            revoked = [r for r in records if r.active and predicate(r)]
            for record in revoked:
                record.revoked = stamp
        return revoked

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
