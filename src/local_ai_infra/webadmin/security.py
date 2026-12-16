# ruff: noqa: PLC0415 - lazy imports keep optional dependencies and peer subsystems out of import time
"""Security primitives of the web console: passwords, tokens, sessions, CSRF, lockout.

Choices (see docs/administration/web-console.md §Security):

* Passwords: **argon2id** through ``argon2-cffi`` (MIT) with the RFC 9106 "second
  recommended" low-memory profile (t=3, m=64 MiB, p=4) that argon2-cffi ships as its
  default. argon2id is the OWASP Password Storage Cheat Sheet first choice; ``hashlib.scrypt``
  would avoid the dependency but needs hand-tuned parameters and a custom encoding, while
  argon2-cffi gives a self-describing PHC string and ``check_needs_rehash``.
* API tokens are 256-bit random values: a single SHA-256 is sufficient (no brute force on
  high-entropy secrets), lookups are constant-time compared.
* Sessions are server-side; the cookie carries a random id signed with HMAC-SHA256 so a
  forged id is rejected before any lookup.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.i18n import gettext

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
TOKEN_PREFIX = "lai_"  # noqa: S105 - public prefix, not a secret  # matched by core.console redaction patterns


# -- passwords -------------------------------------------------------------------------
def _hasher() -> object:
    try:
        from argon2 import PasswordHasher
    except ImportError as exc:  # pragma: no cover - depends on installed extras
        raise ConfigError(
            "argon2-cffi is not installed",
            hint="install the web extra: pip install 'local-ai-infra[web]'",
        ) from exc
    return PasswordHasher()


def check_password_policy(username: str, password: str) -> list[str]:
    """Return the list of policy violations (empty = acceptable).

    The messages are shown to users by both web UIs: they are in the current request's
    language (English outside a request, e.g. in the CLI)."""
    problems: list[str] = []
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(
            gettext("must be at least %(length)d characters long", length=MIN_PASSWORD_LENGTH)
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        problems.append(
            gettext("must be at most %(length)d characters long", length=MAX_PASSWORD_LENGTH)
        )
    if password.strip().lower() == username.strip().lower():
        problems.append(gettext("must not be equal to the user name"))
    if password and len(set(password)) < 4:
        problems.append(gettext("must contain at least %(count)d distinct characters", count=4))
    if any(ch in password for ch in "\r\n\x00"):
        problems.append(gettext("must not contain line breaks or NUL characters"))
    return problems


def enforce_password_policy(username: str, password: str) -> None:
    problems = check_password_policy(username, password)
    if problems:
        raise UsageError(
            "password rejected: " + "; ".join(problems),
            hint=f"choose a passphrase of {MIN_PASSWORD_LENGTH}+ characters",
        )


def hash_password(password: str) -> str:
    from argon2 import PasswordHasher

    hasher = _hasher()
    if not isinstance(hasher, PasswordHasher):  # pragma: no cover
        raise TypeError("argon2 hasher unavailable")
    return hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    from argon2 import PasswordHasher
    from argon2.exceptions import InvalidHashError, VerificationError

    hasher = _hasher()
    if not isinstance(hasher, PasswordHasher):  # pragma: no cover
        raise TypeError("argon2 hasher unavailable")
    try:
        return hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    from argon2 import PasswordHasher
    from argon2.exceptions import InvalidHashError

    hasher = _hasher()
    if not isinstance(hasher, PasswordHasher):  # pragma: no cover
        raise TypeError("argon2 hasher unavailable")
    try:
        return hasher.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True


# Verifying against a dummy hash for unknown users keeps response time uniform.
_DUMMY_HASH: str | None = None


def dummy_verify(password: str) -> None:
    global _DUMMY_HASH  # noqa: PLW0603 - lazily computed constant
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    verify_password(_DUMMY_HASH, password)


# -- tokens ----------------------------------------------------------------------------
def new_token(nbytes: int = 32) -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(nbytes)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# -- sessions --------------------------------------------------------------------------
@dataclass
class Session:
    sid: str
    csrf: str
    created: float
    last_seen: float
    user: str | None = None
    flash: list[tuple[str, str]] = field(default_factory=list)
    mfa_user: str | None = None
    """Password verified, second factor pending (``user`` stays ``None``: no admin access)."""
    mfa_enroll: bool = False
    """The pending login must enroll a second factor first (``web.admin_mfa: required``)."""
    mfa_secret: str | None = None
    """TOTP secret being enrolled (server side only, until the first code confirms it)."""
    mfa_next: str = "/admin/"


class SessionManager:
    """In-memory server-side sessions with idle and absolute timeouts.

    The console runs one uvicorn worker, so process memory is the session store; a restart
    logs everybody out (documented). The store is bounded: anonymous (pre-login) sessions
    are evicted first when ``max_sessions`` is reached.
    """

    def __init__(
        self,
        secret: bytes,
        *,
        idle_seconds: int = 1800,
        absolute_seconds: int = 43200,
        anonymous_seconds: int = 900,
        max_sessions: int = 2000,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if len(secret) < 32:
            raise ValueError("session secret must be at least 32 bytes")
        self._secret = secret
        self.idle = idle_seconds
        self.absolute = absolute_seconds
        self.anonymous = anonymous_seconds
        self.max_sessions = max_sessions
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, Session] = OrderedDict()

    def _now(self) -> float:
        return float(self._clock())

    def _sign(self, sid: str) -> str:
        mac = hmac.new(self._secret, sid.encode(), hashlib.sha256).hexdigest()[:32]
        return f"{sid}.{mac}"

    def cookie_value(self, session: Session) -> str:
        return self._sign(session.sid)

    def _unsign(self, value: str) -> str | None:
        sid, _, mac = value.rpartition(".")
        if not sid or not constant_time_equal(self._sign(sid), f"{sid}.{mac}"):
            return None
        return sid

    def create(self, user: str | None = None) -> Session:
        now = self._now()
        session = Session(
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

    def get(self, cookie: str | None) -> Session | None:
        if not cookie:
            return None
        sid = self._unsign(cookie)
        if sid is None:
            return None
        now = self._now()
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return None
            if self._expired(session, now):
                del self._sessions[sid]
                return None
            session.last_seen = now
            self._sessions.move_to_end(sid)
            return session

    def _expired(self, session: Session, now: float) -> bool:
        if session.user is None:
            return now - session.created > self.anonymous
        return now - session.last_seen > self.idle or now - session.created > self.absolute

    def _prune(self, now: float) -> None:
        for sid in [s for s, v in self._sessions.items() if self._expired(v, now)]:
            del self._sessions[sid]
        while len(self._sessions) >= self.max_sessions:
            anon = next((s for s, v in self._sessions.items() if v.user is None), None)
            self._sessions.pop(anon if anon else next(iter(self._sessions)))

    def login(self, old: Session | None, user: str) -> Session:
        """Rotate the session id at login (prevents session fixation)."""
        if old is not None:
            self.destroy(old)
        return self.create(user)

    def destroy(self, session: Session) -> None:
        with self._lock:
            self._sessions.pop(session.sid, None)

    def destroy_user(self, user: str, *, keep: Session | None = None) -> int:
        with self._lock:
            victims = [s for s, v in self._sessions.items() if v.user == user and v is not keep]
            for sid in victims:
                del self._sessions[sid]
        return len(victims)

    def __len__(self) -> int:
        return len(self._sessions)


# -- login throttling ------------------------------------------------------------------
@dataclass
class _Counter:
    failures: int = 0
    first: float = 0.0
    locked_until: float = 0.0


class LoginThrottle:
    """Failed-login counter per key (user name and client address) with exponential lockout.

    After ``max_failures`` failures inside ``window`` seconds the key is locked for
    ``base * 2**(n - max_failures)`` seconds, capped at ``cap``. A success resets the key.
    """

    def __init__(
        self,
        *,
        max_failures: int = 5,
        base_seconds: int = 30,
        cap_seconds: int = 900,
        window_seconds: int = 900,
        clock: Callable[[], float] = time.time,
        max_keys: int = 10000,
    ) -> None:
        self.max_failures = max_failures
        self.base = base_seconds
        self.cap = cap_seconds
        self.window = window_seconds
        self._clock = clock
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._keys: OrderedDict[str, _Counter] = OrderedDict()

    def _now(self) -> float:
        return float(self._clock())

    def retry_after(self, *keys: str) -> int:
        """Seconds until every key is unlocked (0 = allowed now)."""
        now = self._now()
        with self._lock:
            waits = [
                self._keys[k].locked_until - now
                for k in keys
                if k in self._keys and self._keys[k].locked_until > now
            ]
        return int(max(waits) + 0.999) if waits else 0

    def failure(self, *keys: str) -> int:
        """Record a failure; return the lockout duration now in force (0 = none)."""
        now = self._now()
        longest = 0
        with self._lock:
            for key in keys:
                counter = self._keys.get(key)
                if counter is None or now - counter.first > self.window:
                    counter = _Counter(first=now)
                counter.failures += 1
                self._keys[key] = counter
                self._keys.move_to_end(key)
                if counter.failures >= self.max_failures:
                    exponent = min(counter.failures - self.max_failures, 16)
                    duration = min(self.cap, self.base * (2**exponent))
                    counter.locked_until = now + duration
                    longest = max(longest, duration)
            while len(self._keys) > self.max_keys:
                self._keys.popitem(last=False)
        return longest

    def success(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._keys.pop(key, None)
