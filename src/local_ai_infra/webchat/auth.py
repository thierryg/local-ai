"""Sessions and identity of the chat service (decisions C-2, C-3, C-5).

The primitives are the console's (:mod:`local_ai_infra.webadmin.security`): server-side
sessions signed with HMAC-SHA256, idle + absolute timeouts, rotation at login, exponential
lockout per user and per source address. The chat service only adds what is specific to
end users:

* its **own** HMAC key (``/etc/local-ai/chat/session.key``) and cookie name
  (``__Host-lai_chat``), so a chat session is never a console session and vice versa;
* a **password stamp** in every session: the session ends as soon as the account's
  ``password_changed`` differs (admin reset or a change from another browser);
* the account is re-read (cached by file stamp) on **every** request: a disabled or deleted
  user is refused at the next request whatever the front end (C-8).

Cookie: ``Secure``, ``HttpOnly``, ``Path=/``, ``SameSite=Strict``. Strict works with
``forward_auth`` because every redirect of the login dance (``/`` -> ``/_auth/login`` ->
``/``) stays on the chat origin; the only cost is that following a link to the chat from
another site shows the login form once, which is acceptable for a login-protected tool and
removes cross-site request forgery on the third-party front ends entirely.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal
from urllib.parse import quote, urlsplit

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.webadmin.security import Session, SessionManager
from local_ai_infra.webchat.users import (
    ChatGroup,
    ChatUser,
    ChatUserStore,
    MfaPolicy,
    chat_dir,
    mfa_needed,
)

log = logging.getLogger("local_ai.webchat")

COOKIE_NAME = "__Host-lai_chat"
"""``__Host-`` prefix: Secure, ``Path=/``, no ``Domain`` (RFC 6265bis §4.1.3.2)."""
DEV_COOKIE_NAME = "lai_chat"
CONSOLE_COOKIE_NAMES = ("__Host-lai_session", "lai_session")
"""The console's cookie: host-only cookies are shared across ports, so the chat site strips it
before anything reaches a third-party front end (see :mod:`local_ai_infra.webchat.caddy`)."""
SAMESITE: Final = "strict"
SESSION_KEY_MODE = 0o600
AUTH_PREFIX = "/_auth/"
RETURNABLE = ("/_auth/account", "/_auth/oidc/")
"""Pages under ``/_auth/`` a login may return to (account page, OIDC authorize)."""
MAX_NEXT = 2048


def session_key_file(paths: Paths) -> Path:
    return chat_dir(paths) / "session.key"


def ensure_session_key(tx: Transaction, paths: Paths) -> bool:
    """Create the chat service's HMAC key once (kept across upgrades). ``True`` if created."""
    path = session_key_file(paths)
    if path.exists():
        return False
    tx.mkdir(path.parent, mode=0o750)
    return tx.write_file(path, secrets.token_hex(32).encode() + b"\n", mode=SESSION_KEY_MODE)


def read_session_key(paths: Paths) -> bytes | None:
    try:
        text = session_key_file(paths).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    try:
        return bytes.fromhex(text) if len(text) >= 64 else None
    except ValueError:
        return None


# -- sessions ------------------------------------------------------------------------------
@dataclass
class ChatSession(Session):
    stamp: str | None = None
    """``ChatUser.password_changed`` at login: any later change ends the session."""
    mfa_ok: bool = False
    """The second factor was presented (or enrolled) in this session."""
    enroll_secret: str | None = None
    """TOTP secret being enrolled (kept server-side until the first code proves it)."""
    sso_external_id: str | None = None
    """``<issuer>#<sub>`` when the session was opened by single sign-on (else ``None``)."""
    sso_sid: str | None = None
    """IdP session id (``sid`` claim): target of back-channel logout."""
    id_token: str | None = None
    """Kept server-side only, for the RP-initiated logout ``id_token_hint``."""
    auth_time: float | None = None
    """When the user last proved their identity to the IdP (re-authentication window)."""


class ChatSessionManager(SessionManager):
    """:class:`SessionManager` whose sessions carry the password stamp and MFA state."""

    def create(self, user: str | None = None) -> ChatSession:
        now = self._now()
        session = ChatSession(
            sid=secrets.token_urlsafe(32),
            csrf=secrets.token_urlsafe(32),
            created=now,
            last_seen=now,
            user=user,
        )
        with self._lock:
            self._prune(now)
            self._sessions[session.sid] = session
        return session

    def get(self, cookie: str | None) -> ChatSession | None:
        session = super().get(cookie)
        return session if isinstance(session, ChatSession) else None

    def login_user(
        self, old: Session | None, user: ChatUser, *, mfa_ok: bool = False
    ) -> ChatSession:
        """Rotate the session id (fixation) and bind it to the current password stamp. The
        SSO binding of ``old`` (same account) is carried over (stage changes, TOTP)."""
        carry = old if isinstance(old, ChatSession) and old.user == user.username else None
        if old is not None:
            self.destroy(old)
        session = self.create(user.username)
        session.stamp = user.password_changed
        session.mfa_ok = mfa_ok
        if carry is not None and carry.sso_external_id is not None:
            session.sso_external_id = carry.sso_external_id
            session.sso_sid, session.id_token = carry.sso_sid, carry.id_token
            session.auth_time = carry.auth_time
        return session

    def sso_sessions(self, external_id: str, sid: str | None = None) -> list[ChatSession]:
        with self._lock:
            return [
                s for s in self._sessions.values()
                if isinstance(s, ChatSession) and s.sso_external_id == external_id
                and (sid is None or s.sso_sid == sid)
            ]  # fmt: skip

    def destroy_sso(
        self, issuer: str, *, subject: str | None = None, sid: str | None = None
    ) -> int:
        """End the sessions of an IdP session (``sid``) or of an IdP subject (``sub``), as
        asked by a back-channel logout token. The sessions live in this process only
        (one worker); the scan is bounded by ``max_sessions``."""
        prefix = f"{issuer}#"
        with self._lock:
            victims = [
                key for key, s in self._sessions.items()
                if isinstance(s, ChatSession) and s.sso_external_id is not None
                and s.sso_external_id.startswith(prefix)
                and (subject is None or s.sso_external_id == prefix + subject)
                and (sid is None or s.sso_sid == sid)
            ]  # fmt: skip
            for key in victims:
                del self._sessions[key]
        return len(victims)


# -- account lookups -------------------------------------------------------------------------
class UserDirectory:
    """Read-through cache of ``users.json`` keyed by the file's (mtime, size, inode)."""

    def __init__(self, store: ChatUserStore) -> None:
        self.store = store
        self._stamp: tuple[int, int, int] | None = None
        self._users: dict[str, ChatUser] = {}
        self._groups: dict[str, ChatGroup] = {}
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        try:
            st = self.store.path.stat()
            stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            stamp, self._users, self._groups = None, {}, {}
        if stamp is not None and stamp != self._stamp:
            try:
                self._users = self.store.load()
                self._groups = self.store.load_groups()
            except (ConfigError, OSError) as exc:
                # Fail closed: nobody is authenticated while the store is unreadable.
                log.warning("chat user store unreadable: %s", exc)
                self._users, self._groups = {}, {}
                stamp = None
        self._stamp = stamp

    def get(self, username: str) -> ChatUser | None:
        with self._lock:
            self._refresh()
            return self._users.get(username)

    def find(self, login: str) -> ChatUser | None:
        """By username or e-mail (case-insensitive)."""
        with self._lock:
            self._refresh()
            return self.store.find(login, self._users)

    def groups(self) -> dict[str, ChatGroup]:
        with self._lock:
            self._refresh()
            return dict(self._groups)

    def invalidate(self) -> None:
        with self._lock:
            self._stamp = None


Stage = Literal["mfa", "password", "enroll", "ok"]
STAGE_PATHS: dict[str, str] = {
    "mfa": f"{AUTH_PREFIX}mfa",
    "password": f"{AUTH_PREFIX}password",
    "enroll": f"{AUTH_PREFIX}mfa/enroll",
}


@dataclass(frozen=True)
class Identity:
    session: ChatSession
    user: ChatUser
    mfa_needed: bool = False

    @property
    def stage(self) -> Stage:
        """What the user must do next. Order: second factor of an enrolled account first
        (so a leaked temporary password alone changes nothing), then the forced password
        change, then the enrollment required by policy."""
        if self.mfa_needed and self.user.mfa_enabled and not self.session.mfa_ok:
            return "mfa"
        if self.user.must_change_password:
            return "password"
        if self.mfa_needed and not self.user.mfa_enabled and not self.session.mfa_ok:
            return "enroll"
        return "ok"

    @property
    def restricted(self) -> bool:
        """Logged in with the password, but a step is pending (no access yet)."""
        return self.stage != "ok"


def resolve(
    sessions: ChatSessionManager,
    users: UserDirectory,
    cookie: str | None,
    policy: MfaPolicy = "optional",
) -> Identity | None:
    """The logged-in identity, or ``None`` (and the stale session is destroyed)."""
    session = sessions.get(cookie)
    if session is None or session.user is None:
        return None
    user = users.get(session.user)
    if user is None or user.disabled or user.password_changed != session.stamp:
        sessions.destroy(session)
        return None
    if user.external_id != session.sso_external_id and (
        session.sso_external_id is not None or user.is_sso
    ):
        # Unlinked, relinked or newly linked by an admin: the session ends with its binding.
        sessions.destroy(session)
        return None
    return Identity(session, user, mfa_needed(user, users.groups(), policy))


def mfa_required_by_policy(user: ChatUser, groups: dict[str, ChatGroup], policy: MfaPolicy) -> bool:
    """Required by the server, the account or a group (the user may not turn it off)."""
    if policy == "off":
        return False
    return (
        policy == "required"
        or user.mfa_required
        or any(groups[g].mfa_required for g in user.groups if g in groups)
    )


# -- request helpers ---------------------------------------------------------------------------
def safe_next(target: str | None, default: str = "/") -> str:
    """A same-origin path to return to after login (open-redirect safe)."""
    if not target or len(target) > MAX_NEXT:
        return default
    if any(ord(c) < 32 or c == "\\" for c in target):
        return default
    if not target.startswith("/") or target.startswith("//"):
        return default
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return default
    if parts.path.startswith(AUTH_PREFIX) and not parts.path.startswith(RETURNABLE):
        return default
    return target


def login_url(next_path: str) -> str:
    return f"{AUTH_PREFIX}login?next={quote(safe_next(next_path), safe='')}"


def stage_url(stage: str, next_path: str, default: str = "/") -> str:
    """Where a session in ``stage`` goes next (``ok``: the target itself)."""
    target = safe_next(next_path, default)
    if stage == "ok":
        return target
    return f"{STAGE_PATHS[stage]}?next={quote(target, safe='')}"


def header_value(text: str) -> str:
    """ASCII-safe header value: printable ASCII kept, anything else percent-encoded (UTF-8)."""
    return "".join(c if 32 <= ord(c) < 127 and c != "%" else quote(c, safe="") for c in text)


def wants_redirect(headers: dict[str, str], method: str) -> bool:
    """``True`` for a top-level browser navigation, ``False`` for XHR/fetch/API calls."""
    if headers.get("x-requested-with") or headers.get("hx-request"):
        return False
    mode = headers.get("sec-fetch-mode")
    if mode:
        return mode == "navigate"
    original = headers.get("x-forwarded-method", method).upper()
    return original in ("GET", "HEAD") and "text/html" in headers.get("accept", "")


def now() -> float:
    return time.time()
