"""Chat users: the accounts of the web chat ("prompt web"), separate from console admins.

A user is ``first_name``, ``last_name``, ``username`` and ``email`` (the key: unique,
case-insensitive, immutable), a password (Argon2id hash), group memberships, an optional
model allow-list and a second factor (TOTP). Users log in with their username or e-mail.

Files under ``/etc/local-ai/chat/`` (owner ``local-ai``):

* ``users.json`` (0640): users and groups. Read by the console, the chat service and the
  API front (enabled? allowed models?).
* ``links.json`` (0600): one-time invitation / password-reset links (SHA-256 digests only).
* ``mfa.json`` (0600): TOTP secrets, last accepted step (replay guard), recovery-code digests.

Accounts come from two sources (``ChatUser.source``): ``local`` (created by an admin, local
password) and ``sso`` (provisioned just in time at the first single sign-on, or linked by an
admin; identified by ``external_id`` = ``<issuer>#<sub>``, no local password). The SSO
methods (:meth:`ChatUserStore.sso_upsert`, :meth:`~ChatUserStore.sso_link`,
:meth:`~ChatUserStore.sso_unlink`, :meth:`~ChatUserStore.sso_apply_remote`) keep the same
locking and transaction rules as every other writer.

Every writer (console, CLI, chat service) takes the ``fcntl`` lock ``chat.lock`` and writes
through a :class:`~local_ai_infra.core.transaction.Transaction` (atomic replace, backup,
journal). The console and the chat service are two processes.
"""

from __future__ import annotations

import contextlib
import fcntl
import fnmatch
import hashlib
import json
import re
import secrets
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Final, Literal

from local_ai_infra.core import totp
from local_ai_infra.core.errors import ConfigError, ConflictError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.i18n.languages import check_language
from local_ai_infra.webadmin import security
from local_ai_infra.webadmin.stores import now_iso


class _Keep(Enum):
    KEEP = "keep"


KEEP: Final = _Keep.KEEP
"""Sentinel of the ``update`` methods: leave the field unchanged."""

USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
GROUP_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
NAME_MAX = 64
MODEL_PATTERN_RE = re.compile(r"^[A-Za-z0-9*?\[\]._:/@-]{1,128}$")
USERS_FILE_MODE = 0o640
SECRET_FILE_MODE = 0o600
STORE_VERSION = 2
LinkPurpose = Literal["invite", "reset"]
MfaPolicy = Literal["off", "optional", "required"]
UserSource = Literal["local", "sso"]
SSO_ACTOR = "sso"


def chat_dir(paths: Paths) -> Path:
    return paths.etc / "chat"


def users_file(paths: Paths) -> Path:
    return chat_dir(paths) / "users.json"


def links_file(paths: Paths) -> Path:
    return chat_dir(paths) / "links.json"


def mfa_file(paths: Paths) -> Path:
    return chat_dir(paths) / "mfa.json"


# -- records ------------------------------------------------------------------------------
@dataclass
class ChatGroup:
    name: str
    created: str
    updated: str
    description: str = ""
    allowed_models: list[str] | None = None
    """Models the members may use (``None`` = no restriction from this group)."""
    mfa_required: bool = False
    """Members must enroll a second factor."""


@dataclass
class ChatUser:
    username: str
    email: str
    """Key of the account: lowercase, unique, immutable."""
    first_name: str
    last_name: str
    password_hash: str
    """Empty while an invitation is pending: no password can match."""
    created: str
    updated: str
    created_by: str
    disabled: bool = False
    must_change_password: bool = True
    """Set when an admin sets a temporary password."""
    groups: list[str] = field(default_factory=list)
    allowed_models: list[str] | None = None
    """User-level allow-list; overrides the groups' lists when set (see effective_models)."""
    mfa_required: bool = False
    """Admin forces a second factor for this user (in addition to policy and groups)."""
    mfa_enabled: bool = False
    """The user has enrolled a TOTP authenticator (secret in ``mfa.json``)."""
    password_changed: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    source: str = "local"
    """``local`` (local password) or ``sso`` (OpenID Connect IdP; no local password)."""
    external_id: str | None = None
    """``<issuer>#<sub>`` of the IdP identity (``sso`` accounts only)."""
    last_sso_login: str | None = None
    last_sync: str | None = None
    """Last pull synchronization that checked this account against the IdP."""
    idp_disabled: bool = False
    """``disabled`` was set by the IdP (sync); the IdP may lift it. An admin's local
    ``disabled`` (``idp_disabled`` false) is never lifted by the IdP."""
    language: str | None = None
    """UI and e-mail language chosen by the user or an admin (``None``: automatic; additive
    field of store version 2, ``docs/administration/i18n.md``)."""
    theme: str | None = None
    """Color theme chosen by the user: ``light`` or ``dark`` (``None``: follow the system;
    additive field, ``webadmin/theme.py``)."""

    @property
    def is_sso(self) -> bool:
        return self.source == "sso"

    @property
    def display_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip() or self.username

    @property
    def active(self) -> bool:
        return not self.disabled

    @property
    def has_password(self) -> bool:
        return bool(self.password_hash)

    def public(self) -> dict[str, Any]:
        """What the console and ``--json`` show: never the hash."""
        data = asdict(self)
        data.pop("password_hash")
        data["display_name"] = self.display_name
        data["invitation_pending"] = not self.has_password and not self.is_sso
        return data


def external_id_of(issuer: str, subject: str) -> str:
    """``<issuer>#<sub>``: an OpenID issuer never contains a fragment (OIDC Discovery §3)."""
    return f"{issuer}#{subject}"


def split_external_id(external_id: str) -> tuple[str, str]:
    issuer, _, subject = external_id.partition("#")
    return issuer, subject


@dataclass(frozen=True)
class ExternalProfile:
    """What a successful single sign-on (or a sync) says about a user, already mapped."""

    issuer: str
    subject: str
    username: str
    """Preferred local user name (already sanitized to :data:`USERNAME_RE`)."""
    email: str
    first_name: str
    last_name: str
    groups: tuple[str, ...]
    """Local groups the IdP grants (mapped groups and default groups)."""
    managed: tuple[str, ...]
    """Every local group the IdP manages (mapping targets and default groups): membership
    in these is recomputed; other groups (added locally) are kept."""

    @property
    def external_id(self) -> str:
        return external_id_of(self.issuer, self.subject)


@dataclass
class SsoUpsert:
    user: ChatUser
    action: Literal["created", "updated", "linked"]
    missing_groups: list[str] = field(default_factory=list)
    """Mapped local groups that do not exist (skipped; create them in the console)."""
    reenabled: bool = False


class SsoConflictError(ConflictError):
    """The SSO identity cannot be bound to a local account. ``reason`` is audit-safe."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class RemoteState:
    """The IdP's view of one SSO account during a pull synchronization."""

    username: str
    external_id: str
    status: Literal["active", "disabled", "deleted", "unknown"]
    """``unknown``: the IdP could not be asked (error): nothing changes."""
    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    groups: tuple[str, ...] | None = None
    """``None``: the groups could not be computed (left unchanged)."""
    managed: tuple[str, ...] = ()


@dataclass
class MfaRecord:
    secret: str
    enrolled: str
    last_step: int | None = None
    recovery: list[str] = field(default_factory=list)
    """SHA-256 digests of the unused recovery codes."""


@dataclass
class LinkRecord:
    digest: str
    username: str
    purpose: str
    created: str
    expires: str
    created_by: str


# -- policy helpers -------------------------------------------------------------------------
def effective_models(user: ChatUser, groups: dict[str, ChatGroup]) -> list[str] | None:
    """Models ``user`` may use; ``None`` = every served model.

    The user's own list wins when set. Otherwise the union of the groups' lists; a member of
    any unrestricted group, or of no group at all, is unrestricted."""
    if user.allowed_models is not None:
        return list(user.allowed_models)
    lists = [groups[g].allowed_models for g in user.groups if g in groups]
    if not lists or any(item is None for item in lists):
        return None
    merged: list[str] = []
    for item in lists:
        merged += [m for m in item or [] if m not in merged]
    return merged


def may_use(user: ChatUser, groups: dict[str, ChatGroup], model: str) -> bool:
    allowed = effective_models(user, groups)
    return allowed is None or any(fnmatch.fnmatchcase(model, p) for p in allowed)


def mfa_needed(user: ChatUser, groups: dict[str, ChatGroup], policy: MfaPolicy) -> bool:
    """Must this user present a second factor (enrolling first if needed)?"""
    if policy == "off":
        return False
    if policy == "required" or user.mfa_required or user.mfa_enabled:
        return True
    return any(groups[g].mfa_required for g in user.groups if g in groups)


# -- validation -----------------------------------------------------------------------------
def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 254 or not EMAIL_RE.match(value):
        raise UsageError(f"invalid e-mail address: {email!r}")
    return value


def _validate_username(username: str) -> None:
    if not USERNAME_RE.match(username):
        raise UsageError(
            f"invalid chat user name: {username!r}",
            hint="lowercase letters, digits, '_', '.', '-' (max 32, starts with a letter)",
        )


def _validate_name(value: str, what: str) -> str:
    value = value.strip()
    if len(value) > NAME_MAX or any(ord(c) < 32 for c in value):
        raise UsageError(f"{what} must be at most {NAME_MAX} printable characters")
    return value


def _validate_models(models: list[str] | None) -> list[str] | None:
    if models is None:
        return None
    cleaned = [m.strip() for m in models if m.strip()]
    for model in cleaned:
        if not MODEL_PATTERN_RE.match(model):
            raise UsageError(f"invalid model name or pattern: {model!r}")
    return cleaned


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


@dataclass
class _State:
    users: dict[str, ChatUser]
    groups: dict[str, ChatGroup]
    links: list[LinkRecord]
    mfa: dict[str, MfaRecord]


# -- store ----------------------------------------------------------------------------------
class ChatUserStore:
    """Repository of chat users, groups, links and second factors."""

    def __init__(self, paths: Paths) -> None:
        self.path = users_file(paths)
        self.links_path = links_file(paths)
        self.mfa_path = mfa_file(paths)
        self.lock_path = chat_dir(paths) / "chat.lock"

    # -- reading ---------------------------------------------------------------------------
    @staticmethod
    def _read(path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"{path}: unreadable: {exc}", hint="restore it from backups") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"{path}: top level must be an object")
        return data

    def _records(self, data: dict[str, Any], key: str, cls: type[Any]) -> list[Any]:
        items = data.get(key, [])
        if not isinstance(items, list):
            raise ConfigError(f"{self.path}: '{key}' must be a list")
        try:
            return [cls(**item) for item in items]
        except TypeError as exc:
            raise ConfigError(f"{self.path}: invalid {key} record: {exc}") from exc

    def load(self) -> dict[str, ChatUser]:
        """Users by username."""
        users = self._records(self._read(self.path), "users", ChatUser)
        return {u.username: u for u in users}

    def load_groups(self) -> dict[str, ChatGroup]:
        groups = self._records(self._read(self.path), "groups", ChatGroup)
        return {g.name: g for g in groups}

    def _load_state(self) -> _State:
        data = self._read(self.path)
        users = {u.username: u for u in self._records(data, "users", ChatUser)}
        groups = {g.name: g for g in self._records(data, "groups", ChatGroup)}
        links = [LinkRecord(**i) for i in self._read(self.links_path).get("links", [])]
        mfa = {k: MfaRecord(**v) for k, v in self._read(self.mfa_path).get("mfa", {}).items()}
        return _State(users, groups, links, mfa)

    def get(self, username: str) -> ChatUser | None:
        return self.load().get(username)

    def find(self, identifier: str, users: dict[str, ChatUser] | None = None) -> ChatUser | None:
        """User by username or e-mail (case-insensitive)."""
        value = identifier.strip().lower()
        pool = self.load() if users is None else users
        if "@" not in value:
            return pool.get(value)
        return next((u for u in pool.values() if u.email == value), None)

    def all(self) -> list[ChatUser]:
        return sorted(self.load().values(), key=lambda u: u.username)

    def get_mfa(self, username: str) -> MfaRecord | None:
        raw = self._read(self.mfa_path).get("mfa", {}).get(username)
        return MfaRecord(**raw) if isinstance(raw, dict) else None

    def authenticate(self, login: str, password: str) -> ChatUser | None:
        """The user when the password matches and the account is enabled, else ``None``.

        ``login`` is a username or an e-mail. Unknown users (and pending invitations) verify
        against a dummy hash so timing does not reveal accounts. The second factor, when
        needed, is checked separately (:meth:`verify_second_factor`)."""
        user = self.find(login) if len(login) <= 254 else None
        if user is None or not user.has_password or user.is_sso:
            # SSO accounts have no local password: refused like an unknown account.
            security.dummy_verify(password)
            return None
        if not security.verify_password(user.password_hash, password):
            return None
        return user if user.active else None

    # -- writing ---------------------------------------------------------------------------
    @contextlib.contextmanager
    def _locked(self, tx: Transaction) -> Iterator[_State]:
        tx.mkdir(self.path.parent, mode=0o750)
        handle = self.lock_path.open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            state = self._load_state()
            before = (
                self._dump_users(state),
                self._dump_links(state),
                self._dump_mfa(state),
            )
            yield state
            after = (self._dump_users(state), self._dump_links(state), self._dump_mfa(state))
            if after[0] != before[0] or not self.path.exists():
                tx.write_file(self.path, after[0], mode=USERS_FILE_MODE, inherit_owner=True)
            if after[1] != before[1]:
                tx.write_file(self.links_path, after[1], mode=SECRET_FILE_MODE, inherit_owner=True)
            if after[2] != before[2]:
                tx.write_file(self.mfa_path, after[2], mode=SECRET_FILE_MODE, inherit_owner=True)
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    @staticmethod
    def _json(payload: dict[str, Any]) -> bytes:
        return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()

    def _dump_users(self, state: _State) -> bytes:
        return self._json(
            {
                "version": STORE_VERSION,
                "users": [asdict(u) for u in sorted(state.users.values(), key=_by_name)],
                "groups": [asdict(g) for g in sorted(state.groups.values(), key=_by_group)],
            }
        )

    def _dump_links(self, state: _State) -> bytes:
        return self._json({"version": 1, "links": [asdict(link) for link in state.links]})

    def _dump_mfa(self, state: _State) -> bytes:
        return self._json({"version": 1, "mfa": {k: asdict(v) for k, v in state.mfa.items()}})

    @staticmethod
    def _require(state: _State, username: str) -> ChatUser:
        user = state.users.get(username)
        if user is None:
            raise UsageError(f"no chat user named {username!r}")
        return user

    @staticmethod
    def _check_groups(state: _State, groups: Iterable[str]) -> list[str]:
        cleaned = sorted({g.strip() for g in groups if g.strip()})
        unknown = [g for g in cleaned if g not in state.groups]
        if unknown:
            raise UsageError(f"unknown group(s): {', '.join(unknown)}")
        return cleaned

    def create(
        self,
        tx: Transaction,
        username: str,
        password: str | None,
        *,
        email: str,
        first_name: str,
        last_name: str,
        actor: str,
        groups: Iterable[str] = (),
        allowed_models: list[str] | None = None,
        must_change_password: bool = True,
        mfa_required: bool = False,
    ) -> ChatUser:
        """Create an account. ``password=None``: invitation pending (send a link)."""
        _validate_username(username)
        address = normalize_email(email)
        first = _validate_name(first_name, "first name")
        last = _validate_name(last_name, "last name")
        if password is not None:
            security.enforce_password_policy(username, password)
        models = _validate_models(allowed_models)
        with self._locked(tx) as state:
            if username in state.users:
                raise ConflictError(f"chat user {username!r} already exists")
            if any(u.email == address for u in state.users.values()):
                raise ConflictError(f"a chat user with e-mail {address!r} already exists")
            stamp = now_iso()
            user = ChatUser(
                username=username,
                email=address,
                first_name=first,
                last_name=last,
                password_hash=security.hash_password(password) if password is not None else "",
                created=stamp,
                updated=stamp,
                created_by=actor,
                groups=self._check_groups(state, groups),
                allowed_models=models,
                must_change_password=must_change_password and password is not None,
                mfa_required=mfa_required,
                password_changed=stamp if password is not None else None,
            )
            state.users[username] = user
        return user

    def set_password(
        self, tx: Transaction, username: str, password: str, *, must_change: bool
    ) -> ChatUser:
        """Admin reset (``must_change=True``), self-service change or link (``False``)."""
        security.enforce_password_policy(username, password)
        with self._locked(tx) as state:
            user = self._require(state, username)
            _refuse_sso(user, "a password")
            if (
                not must_change
                and user.has_password
                and security.verify_password(user.password_hash, password)
            ):
                raise UsageError("the new password must differ from the current one")
            stamp = now_iso()
            user.password_hash = security.hash_password(password)
            user.must_change_password = must_change
            user.password_changed = stamp
            user.updated = stamp
        return user

    def update(
        self,
        tx: Transaction,
        username: str,
        *,
        first_name: str | None = None,
        last_name: str | None = None,
        disabled: bool | None = None,
        groups: Iterable[str] | None = None,
        mfa_required: bool | None = None,
        allowed_models: list[str] | Literal[_Keep.KEEP] | None = KEEP,
    ) -> ChatUser:
        """Change profile fields (``None`` / ``KEEP`` = unchanged; ``allowed_models=None``
        clears the user-level list). Username and e-mail are immutable."""
        with self._locked(tx) as state:
            user = self._require(state, username)
            for value, attr, what in ((first_name, "first_name", "first name"),
                                      (last_name, "last_name", "last name")):  # fmt: skip
                if value is None:
                    continue
                cleaned = _validate_name(value, what)
                if user.is_sso and cleaned != getattr(user, attr):
                    raise UsageError(f"the {what} of an SSO account is managed by the IdP")
                setattr(user, attr, cleaned)
            if disabled is not None:
                user.disabled = disabled
                user.idp_disabled = False
            if groups is not None:
                user.groups = self._check_groups(state, groups)
            if mfa_required is not None:
                user.mfa_required = mfa_required
            if allowed_models is not KEEP:
                user.allowed_models = _validate_models(allowed_models)
            user.updated = now_iso()
        return user

    def set_language(self, tx: Transaction, username: str, language: str | None) -> ChatUser:
        """Set (or, with ``None``/``""``, clear: automatic) the language of a user."""
        try:
            code = check_language(language)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        with self._locked(tx) as state:
            user = self._require(state, username)
            if user.language != code:
                user.language = code
                user.updated = now_iso()
        return user

    def set_theme(self, tx: Transaction, username: str, theme: str | None) -> ChatUser:
        """Set (or, with ``None``/``""``/``system``, clear) the color theme of a user."""
        from local_ai_infra.webadmin import theme as themes  # noqa: PLC0415

        if theme and themes.check(theme) is None:
            raise UsageError(f"unknown theme: {theme[:20]!r}")
        value = themes.stored(theme)
        with self._locked(tx) as state:
            user = self._require(state, username)
            if user.theme != value:
                user.theme = value
                user.updated = now_iso()
        return user

    def delete(self, tx: Transaction, username: str) -> ChatUser:
        """Remove the account, its second factor and its pending links."""
        with self._locked(tx) as state:
            user = self._require(state, username)
            del state.users[username]
            state.mfa.pop(username, None)
            state.links = [link for link in state.links if link.username != username]
        return user

    # -- groups ----------------------------------------------------------------------------
    def create_group(
        self,
        tx: Transaction,
        name: str,
        *,
        description: str = "",
        allowed_models: list[str] | None = None,
        mfa_required: bool = False,
    ) -> ChatGroup:
        if not GROUP_RE.match(name):
            raise UsageError(f"invalid group name: {name!r}", hint="lowercase, max 32")
        with self._locked(tx) as state:
            if name in state.groups:
                raise ConflictError(f"group {name!r} already exists")
            stamp = now_iso()
            group = ChatGroup(
                name=name,
                created=stamp,
                updated=stamp,
                description=_validate_name(description, "description"),
                allowed_models=_validate_models(allowed_models),
                mfa_required=mfa_required,
            )
            state.groups[name] = group
        return group

    def update_group(
        self,
        tx: Transaction,
        name: str,
        *,
        description: str | None = None,
        mfa_required: bool | None = None,
        allowed_models: list[str] | Literal[_Keep.KEEP] | None = KEEP,
    ) -> ChatGroup:
        with self._locked(tx) as state:
            group = state.groups.get(name)
            if group is None:
                raise UsageError(f"no group named {name!r}")
            if description is not None:
                group.description = _validate_name(description, "description")
            if mfa_required is not None:
                group.mfa_required = mfa_required
            if allowed_models is not KEEP:
                group.allowed_models = _validate_models(allowed_models)
            group.updated = now_iso()
        return group

    def delete_group(self, tx: Transaction, name: str) -> int:
        """Delete a group and remove it from its members. Returns the number of members."""
        with self._locked(tx) as state:
            if name not in state.groups:
                raise UsageError(f"no group named {name!r}")
            del state.groups[name]
            members = [u for u in state.users.values() if name in u.groups]
            for user in members:
                user.groups = [g for g in user.groups if g != name]
        return len(members)

    # -- invitation and reset links ---------------------------------------------------------
    def create_link(
        self,
        tx: Transaction,
        username: str,
        purpose: LinkPurpose,
        *,
        actor: str,
        ttl_hours: int = 48,
    ) -> str:
        """A one-time secret for ``/_auth/link/<secret>``; replaces older links of the user."""
        if purpose not in ("invite", "reset"):
            raise UsageError(f"invalid link purpose: {purpose!r}")
        secret = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        with self._locked(tx) as state:
            _refuse_sso(self._require(state, username), "an invitation or reset link")
            state.links = [
                link
                for link in state.links
                if link.username != username and _iso_after(link.expires, now)
            ]
            state.links.append(
                LinkRecord(
                    digest=_digest(secret),
                    username=username,
                    purpose=purpose,
                    created=now_iso(),
                    expires=(now + timedelta(hours=ttl_hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    created_by=actor,
                )
            )
        return secret

    def peek_link(self, secret: str) -> LinkRecord | None:
        """The valid (unexpired) link for ``secret`` without consuming it (GET of the page)."""
        digest = _digest(secret)
        now = datetime.now(UTC)
        found = None
        for item in self._read(self.links_path).get("links", []):
            link = LinkRecord(**item)
            if security.constant_time_equal(link.digest, digest):
                found = link
        return found if found is not None and _iso_after(found.expires, now) else None

    def consume_link(self, tx: Transaction, secret: str, password: str) -> ChatUser:
        """Set the password from a valid link (one use), clearing ``must_change_password``."""
        digest = _digest(secret)
        now = datetime.now(UTC)
        with self._locked(tx) as state:
            match = None
            for link in state.links:
                if security.constant_time_equal(link.digest, digest):
                    match = link
            if match is None or not _iso_after(match.expires, now):
                raise UsageError("this link is invalid or has expired; ask for a new one")
            user = self._require(state, match.username)
            if user.disabled:
                raise UsageError("this account is disabled")
            _refuse_sso(user, "a password")
            security.enforce_password_policy(user.username, password)
            stamp = now_iso()
            user.password_hash = security.hash_password(password)
            user.must_change_password = False
            user.password_changed = stamp
            user.updated = stamp
            state.links = [link for link in state.links if link is not match]
        return user

    # -- second factor ----------------------------------------------------------------------
    def enroll_mfa(self, tx: Transaction, username: str, secret: str, code: str) -> list[str]:
        """Activate TOTP once the user proved the authenticator works; returns the recovery
        codes to show once."""
        step = totp.verify(secret, code)
        if step is None:
            raise UsageError("the code does not match; check the device clock and retry")
        codes = totp.generate_recovery_codes()
        with self._locked(tx) as state:
            user = self._require(state, username)
            state.mfa[username] = MfaRecord(
                secret=secret,
                enrolled=now_iso(),
                last_step=step,
                recovery=[totp.recovery_digest(c) for c in codes],
            )
            user.mfa_enabled = True
            user.updated = now_iso()
        return codes

    def verify_second_factor(self, tx: Transaction, username: str, code: str) -> bool:
        """TOTP code (replay-protected) or a single-use recovery code."""
        with self._locked(tx) as state:
            record = state.mfa.get(username)
            if record is None:
                return False
            step = totp.verify(record.secret, code, last_step=record.last_step)
            if step is not None:
                record.last_step = step
                return True
            digest = totp.recovery_digest(code)
            hit = None
            for candidate in record.recovery:
                if security.constant_time_equal(candidate, digest):
                    hit = candidate
            if hit is None:
                return False
            record.recovery = [c for c in record.recovery if c != hit]
            return True

    def reset_mfa(self, tx: Transaction, username: str) -> ChatUser:
        """Admin action (lost device) or user disabling an optional factor."""
        with self._locked(tx) as state:
            user = self._require(state, username)
            state.mfa.pop(username, None)
            user.mfa_enabled = False
            user.updated = now_iso()
        return user

    # -- single sign-on ------------------------------------------------------------------------
    def find_external(self, external_id: str) -> ChatUser | None:
        return next((u for u in self.load().values() if u.external_id == external_id), None)

    @staticmethod
    def _unique_username(state: _State, wanted: str, external_id: str) -> str:
        """``wanted`` when free, else a deterministic suffix derived from the identity."""
        suffix = hashlib.sha256(external_id.encode()).hexdigest()
        for candidate in (wanted, f"{wanted[:23]}-{suffix[:8]}", f"sso_{suffix[:16]}"):
            if USERNAME_RE.match(candidate) and candidate not in state.users:
                return candidate
        raise SsoConflictError("no free user name for this identity", "username")

    @staticmethod
    def _apply_groups(
        state: _State, user: ChatUser, wanted: Iterable[str], managed: Iterable[str]
    ) -> list[str]:
        """Recompute the IdP-managed memberships; returns the missing local groups."""
        managed_set = set(managed)
        wanted_list = sorted(set(wanted))
        missing = [g for g in wanted_list if g not in state.groups]
        kept = [g for g in user.groups if g not in managed_set]
        user.groups = sorted({*kept, *(g for g in wanted_list if g in state.groups)})
        return missing

    def sso_upsert(
        self, tx: Transaction, profile: ExternalProfile, *, link_by_email: bool = False
    ) -> SsoUpsert:
        """Create, update or link the account of a successful single sign-on.

        Match on ``(issuer, sub)`` first. Else an account with the same e-mail is linked
        only when it is a *local* account and ``link_by_email`` is set (the caller checked
        ``email_verified``); otherwise :class:`SsoConflictError`. A locally disabled
        account stays disabled (refused); one disabled by the IdP sync is re-enabled."""
        email = normalize_email(profile.email)
        first = _validate_name(profile.first_name[:NAME_MAX], "first name")
        last = _validate_name(profile.last_name[:NAME_MAX], "last name")
        external = profile.external_id
        stamp = now_iso()
        with self._locked(tx) as state:
            user = next((u for u in state.users.values() if u.external_id == external), None)
            action: Literal["created", "updated", "linked"] = "updated"
            owner = next((u for u in state.users.values() if u.email == email), None)
            if user is None and owner is not None:
                if owner.is_sso:
                    raise SsoConflictError(
                        "this e-mail belongs to another single sign-on identity", "email-sso"
                    )
                if not link_by_email:
                    raise SsoConflictError(
                        "a local account with this e-mail exists; an administrator must "
                        "link it", "email-local",
                    )  # fmt: skip
                user, action = owner, "linked"
                user.source, user.external_id = "sso", external
                user.password_hash, user.must_change_password = "", False
                state.links = [k for k in state.links if k.username != user.username]
            if user is None:
                username = self._unique_username(state, profile.username, external)
                user = ChatUser(username=username, email=email, first_name=first,
                                last_name=last, password_hash="", created=stamp,
                                updated=stamp, created_by=SSO_ACTOR,
                                must_change_password=False, source="sso",
                                external_id=external)  # fmt: skip
                state.users[username] = user
                action = "created"
            if user.disabled and not user.idp_disabled:
                raise SsoConflictError("this account is disabled", "disabled")
            reenabled = user.disabled
            user.disabled = user.idp_disabled = False
            if email != user.email:
                if owner is not None and owner is not user:
                    raise SsoConflictError(
                        "the new e-mail of this identity belongs to another account",
                        "email-change",
                    )
                user.email = email
            user.first_name, user.last_name = first, last
            missing = self._apply_groups(state, user, profile.groups, profile.managed)
            user.last_sso_login = user.updated = stamp
        return SsoUpsert(user, action, missing, reenabled)

    def sso_link(self, tx: Transaction, username: str, issuer: str, subject: str) -> ChatUser:
        """Admin action: bind a local account to an IdP identity. Its local password and
        pending links are removed (an SSO account logs in through the IdP only)."""
        if not issuer or not subject or len(subject) > 255 or "#" in issuer:
            raise UsageError("an issuer and a subject (sub, at most 255 characters) are needed")
        external = external_id_of(issuer, subject)
        with self._locked(tx) as state:
            user = self._require(state, username)
            other = next((u for u in state.users.values()
                          if u.external_id == external and u is not user), None)  # fmt: skip
            if other is not None:
                raise ConflictError(f"this identity is already linked to {other.username!r}")
            user.source, user.external_id = "sso", external
            user.password_hash, user.must_change_password = "", False
            user.updated = now_iso()
            state.links = [k for k in state.links if k.username != username]
        return user

    def sso_unlink(self, tx: Transaction, username: str) -> ChatUser:
        """Admin action: back to a local account, without password (send a reset link)."""
        with self._locked(tx) as state:
            user = self._require(state, username)
            if not user.is_sso:
                raise UsageError(f"{username} is not linked to a single sign-on identity")
            user.source, user.external_id = "local", None
            user.idp_disabled = False
            user.password_hash, user.must_change_password = "", False
            user.updated = now_iso()
        return user

    def sso_apply_remote(
        self, tx: Transaction, items: Iterable[RemoteState]
    ) -> list[dict[str, Any]]:
        """Apply a pull synchronization. Returns the changes (for the report and audit):
        ``{"user", "change": disabled|reenabled|updated, ...}``."""
        changes: list[dict[str, Any]] = []
        stamp = now_iso()
        with self._locked(tx) as state:
            for item in items:
                user = state.users.get(item.username)
                if user is None or user.external_id != item.external_id or item.status == "unknown":
                    continue
                user.last_sync = stamp
                if item.status in ("disabled", "deleted"):
                    if not user.disabled:
                        user.disabled = user.idp_disabled = True
                        user.updated = stamp
                        changes.append({"user": user.username, "change": "disabled",
                                        "reason": item.status})  # fmt: skip
                    continue
                fields: list[str] = []
                if user.disabled and user.idp_disabled:
                    user.disabled = user.idp_disabled = False
                    changes.append({"user": user.username, "change": "reenabled"})
                for attr, value in (("first_name", item.first_name),
                                    ("last_name", item.last_name)):  # fmt: skip
                    if value is not None:
                        cleaned = _validate_name(value[:NAME_MAX], attr)
                        if cleaned != getattr(user, attr):
                            setattr(user, attr, cleaned)
                            fields.append(attr)
                if item.email:
                    try:
                        address = normalize_email(item.email)
                    except UsageError:
                        address = user.email
                    taken = any(u.email == address and u is not user for u in state.users.values())
                    if address != user.email and not taken:
                        user.email = address
                        fields.append("email")
                if item.groups is not None:
                    before = list(user.groups)
                    self._apply_groups(state, user, item.groups, item.managed)
                    if user.groups != before:
                        fields.append("groups")
                if fields:
                    user.updated = stamp
                    changes.append({"user": user.username, "change": "updated",
                                    "fields": fields, "groups": list(user.groups)})  # fmt: skip
        return changes


def _refuse_sso(user: ChatUser, what: str) -> None:
    if user.is_sso:
        raise UsageError(
            f"{user.username} signs in with single sign-on: {what} cannot be set",
            hint="unlink the SSO identity first (console or 'local-ai chat sso unlink')",
        )


def _by_name(user: ChatUser) -> str:
    return user.username


def _by_group(group: ChatGroup) -> str:
    return group.name


def _iso_after(stamp: str, now: datetime) -> bool:
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return False
    return when > now
