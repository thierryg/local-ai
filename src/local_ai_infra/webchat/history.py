"""Conversation history of the built-in chat UI (decision C-7).

SQLite database ``/var/lib/local-ai/chat/history.db`` in WAL mode, written only by
``local-ai-chat.service``. Isolation: **every** query carries ``username = ?``; a
conversation id alone never grants access (ids are random, but are not treated as secrets).

Limits (documented in ``docs/administration/web-chat.md``) bound the footprint of one user:

* :data:`MAX_MESSAGE_CHARS` per user message (longer input is refused),
* :data:`MAX_ANSWER_CHARS` per stored answer (longer answers are truncated, marked),
* :data:`MAX_MESSAGES_PER_CONVERSATION` messages per conversation (then start a new one),
* :data:`MAX_CONVERSATIONS_PER_USER` conversations per user (then delete old ones),
* :data:`MAX_TITLE_CHARS` per title.

The same database keeps each user's login history (:meth:`History.record_login`, shown on
"My account"), in every front-end mode, with the same retention.

Retention: :meth:`History.purge` deletes conversations not updated (and login records older
than) ``chat.history_retention_days`` days (``0`` keeps them forever); the service runs it at start
and then daily. With ``chat.history: false`` the store is disabled: nothing is written, and
rows left from an earlier configuration are deleted at service start.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from local_ai_infra.core.errors import UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.i18n import gettext

MAX_MESSAGE_CHARS = 32_000
MAX_ANSWER_CHARS = 200_000
MAX_MESSAGES_PER_CONVERSATION = 400
MAX_CONVERSATIONS_PER_USER = 1_000
MAX_TITLE_CHARS = 120
MAX_CONTEXT_CHARS = 120_000
"""Characters of earlier messages sent back to the model with a new question (oldest
messages are dropped first; the model's own context window may be smaller)."""
DB_MODE = 0o600
SCHEMA_VERSION = 1

Role = Literal["user", "assistant"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    title TEXT NOT NULL,
    model TEXT,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS conversations_user ON conversations (username, updated);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    username TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    model TEXT,
    created REAL NOT NULL,
    stopped INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
CREATE INDEX IF NOT EXISTS messages_conversation ON messages (conversation_id, username, id);
CREATE TABLE IF NOT EXISTS logins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    created REAL NOT NULL,
    ip TEXT,
    user_agent TEXT,
    mfa INTEGER NOT NULL DEFAULT 0,
    result TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS logins_user ON logins (username, created);
"""
LOGINS_SHOWN = 20
MAX_USER_AGENT = 200


def chat_data_dir(paths: Paths) -> Path:
    return paths.state / "chat"


def history_file(paths: Paths) -> Path:
    return chat_data_dir(paths) / "history.db"


@dataclass(frozen=True)
class Conversation:
    id: str
    title: str
    model: str | None
    created: float
    updated: float

    @property
    def display_title(self) -> str:
        """The title, or the start timestamp (UTC) until the user renames it."""
        return self.title or gettext("Conversation of %(date)s", date=iso_utc(self.created))

    @property
    def created_iso(self) -> str:
        return iso_utc(self.created)

    @property
    def updated_iso(self) -> str:
        return iso_utc(self.updated)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.display_title,
            "model": self.model,
            "created": iso_utc(self.created),
            "updated": iso_utc(self.updated),
        }


@dataclass(frozen=True)
class Message:
    id: int
    role: Role
    content: str
    model: str | None
    created: float
    stopped: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "content": self.content,
            "model": self.model,
            "created": iso_utc(self.created),
            "stopped": self.stopped,
            "error": self.error,
        }


def iso_utc(stamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def clean_title(title: str) -> str:
    """One printable line of at most :data:`MAX_TITLE_CHARS` characters (``""``: untitled,
    shown as its start timestamp)."""
    text = " ".join("".join(c if c.isprintable() else " " for c in title).split())
    return text[:MAX_TITLE_CHARS]


@dataclass(frozen=True)
class LoginRecord:
    created: float
    ip: str | None
    user_agent: str | None
    mfa: bool
    result: str

    @property
    def created_iso(self) -> str:
        return iso_utc(self.created)


def check_message(content: str) -> str:
    text = content.replace("\x00", "")
    if not text.strip():
        raise UsageError(gettext("the message is empty"))
    if len(text) > MAX_MESSAGE_CHARS:
        raise UsageError(
            gettext("the message is longer than %(max)d characters", max=MAX_MESSAGE_CHARS)
        )
    return text


class History:
    """Per-user conversation store. ``enabled=False`` turns every write into a no-op."""

    def __init__(
        self,
        path: Path,
        *,
        enabled: bool = True,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = path
        self.enabled = enabled
        self._clock = clock
        self._lock = threading.Lock()
        self._ready = False

    # -- plumbing ------------------------------------------------------------------------
    def _init(self) -> None:
        if self._ready:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, DB_MODE)
            os.close(fd)
        with contextlib.closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        self._ready = True

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._init()
            db = sqlite3.connect(self.path, timeout=10)
            try:
                db.execute("PRAGMA foreign_keys=ON")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    def _now(self) -> float:
        return float(self._clock())

    # -- conversations -----------------------------------------------------------------------
    def list_conversations(self, username: str, *, limit: int = 200) -> list[Conversation]:
        if not self.enabled or not self.path.exists():
            return []
        with self._db() as db:
            rows = db.execute(
                "SELECT id, title, model, created, updated FROM conversations "
                "WHERE username = ? ORDER BY updated DESC LIMIT ?",
                (username, limit),
            ).fetchall()
        return [Conversation(*row) for row in rows]

    def get(self, username: str, conversation_id: str) -> Conversation | None:
        if not self.enabled or not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute(
                "SELECT id, title, model, created, updated FROM conversations "
                "WHERE username = ? AND id = ?",
                (username, conversation_id),
            ).fetchone()
        return Conversation(*row) if row else None

    def create(self, username: str, title: str, model: str | None) -> Conversation:
        now = self._now()
        conv = Conversation(secrets.token_hex(12), clean_title(title), model, now, now)
        if not self.enabled:
            return conv
        with self._db() as db:
            (count,) = db.execute(
                "SELECT COUNT(*) FROM conversations WHERE username = ?", (username,)
            ).fetchone()
            if count >= MAX_CONVERSATIONS_PER_USER:
                raise UsageError(
                    gettext(
                        "you have %(count)d conversations, the limit is %(limit)d: delete old "
                        "conversations first",
                        count=count,
                        limit=MAX_CONVERSATIONS_PER_USER,
                    ),
                )
            db.execute(
                "INSERT INTO conversations (id, username, title, model, created, updated) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (conv.id, username, conv.title, model, now, now),
            )
        return conv

    def rename(self, username: str, conversation_id: str, title: str) -> bool:
        if not self.enabled:
            return False
        with self._db() as db:
            cur = db.execute(
                "UPDATE conversations SET title = ? WHERE username = ? AND id = ?",
                (clean_title(title), username, conversation_id),
            )
        return cur.rowcount > 0

    def delete(self, username: str, conversation_id: str) -> bool:
        if not self.enabled or not self.path.exists():
            return False
        with self._db() as db:
            db.execute(
                "DELETE FROM messages WHERE username = ? AND conversation_id = ?",
                (username, conversation_id),
            )
            cur = db.execute(
                "DELETE FROM conversations WHERE username = ? AND id = ?",
                (username, conversation_id),
            )
        return cur.rowcount > 0

    def delete_all(self, username: str) -> int:
        """Delete every conversation of ``username``; return how many (logins are kept)."""
        if not self.path.exists():
            return 0
        with self._db() as db:
            db.execute("DELETE FROM messages WHERE username = ?", (username,))
            cur = db.execute("DELETE FROM conversations WHERE username = ?", (username,))
        return cur.rowcount

    # -- messages ------------------------------------------------------------------------------
    def messages(self, username: str, conversation_id: str) -> list[Message]:
        if not self.enabled or not self.path.exists():
            return []
        with self._db() as db:
            rows = db.execute(
                "SELECT id, role, content, model, created, stopped, error FROM messages "
                "WHERE username = ? AND conversation_id = ? ORDER BY id",
                (username, conversation_id),
            ).fetchall()
        return [Message(r[0], r[1], r[2], r[3], r[4], bool(r[5]), r[6]) for r in rows]

    def add(
        self,
        username: str,
        conversation_id: str,
        role: Role,
        content: str,
        *,
        model: str | None = None,
        stopped: bool = False,
        error: str | None = None,
    ) -> int | None:
        """Append a message (``None`` when history is disabled)."""
        if not self.enabled:
            return None
        limit = MAX_MESSAGE_CHARS if role == "user" else MAX_ANSWER_CHARS
        if len(content) > limit:
            content = content[:limit] + "\n\n[truncated]"
        now = self._now()
        with self._db() as db:
            owned = db.execute(
                "SELECT 1 FROM conversations WHERE username = ? AND id = ?",
                (username, conversation_id),
            ).fetchone()
            if owned is None:
                raise UsageError(gettext("no such conversation"))
            (count,) = db.execute(
                "SELECT COUNT(*) FROM messages WHERE username = ? AND conversation_id = ?",
                (username, conversation_id),
            ).fetchone()
            if count >= MAX_MESSAGES_PER_CONVERSATION:
                raise UsageError(
                    gettext(
                        "this conversation reached %(limit)d messages: start a new conversation",
                        limit=MAX_MESSAGES_PER_CONVERSATION,
                    ),
                )
            cur = db.execute(
                "INSERT INTO messages (conversation_id, username, role, content, model, created, "
                "stopped, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (conversation_id, username, role, content, model, now, int(stopped), error),
            )
            db.execute(
                "UPDATE conversations SET updated = ?, model = COALESCE(?, model) "
                "WHERE username = ? AND id = ?",
                (now, model, username, conversation_id),
            )
        return cur.lastrowid

    def search(self, username: str, query: str, *, limit: int = 200) -> list[Conversation]:
        """Conversations of ``username`` whose title or any message contains ``query``."""
        if not self.enabled or not self.path.exists():
            return []
        needle = query.strip()[:200]
        if not needle:
            return self.list_conversations(username, limit=limit)
        pattern = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self._db() as db:
            rows = db.execute(
                "SELECT id, title, model, created, updated FROM conversations c "
                "WHERE c.username = ? AND (c.title LIKE ? ESCAPE '\\' OR EXISTS ("
                "SELECT 1 FROM messages m WHERE m.username = ? AND m.conversation_id = c.id "
                "AND m.content LIKE ? ESCAPE '\\')) ORDER BY c.updated DESC LIMIT ?",
                (username, pattern, username, pattern, limit),
            ).fetchall()
        return [Conversation(*row) for row in rows]

    # -- login history (kept whatever chat.history says: it is a security record) ---------
    def record_login(
        self,
        username: str,
        *,
        ip: str | None,
        user_agent: str | None,
        mfa: bool,
        result: str,
    ) -> None:
        agent = "".join(c for c in (user_agent or "") if c.isprintable())[:MAX_USER_AGENT]
        with self._db() as db:
            db.execute(
                "INSERT INTO logins (username, created, ip, user_agent, mfa, result) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (username, self._now(), ip, agent or None, int(mfa), result[:32]),
            )

    def recent_logins(self, username: str, limit: int = LOGINS_SHOWN) -> list[LoginRecord]:
        if not self.path.exists():
            return []
        with self._db() as db:
            rows = db.execute(
                "SELECT created, ip, user_agent, mfa, result FROM logins WHERE username = ? "
                "ORDER BY id DESC LIMIT ?",
                (username, limit),
            ).fetchall()
        return [LoginRecord(r[0], r[1], r[2], bool(r[3]), r[4]) for r in rows]

    # -- maintenance -----------------------------------------------------------------------------
    def purge(self, retention_days: int) -> int:
        """Delete conversations idle for more than ``retention_days`` (0 = keep forever)."""
        if retention_days <= 0 or not self.path.exists():
            return 0
        cutoff = self._now() - retention_days * 86400
        with self._db() as db:
            db.execute(
                "DELETE FROM messages WHERE conversation_id IN "
                "(SELECT id FROM conversations WHERE updated < ?)",
                (cutoff,),
            )
            cur = db.execute("DELETE FROM conversations WHERE updated < ?", (cutoff,))
            db.execute("DELETE FROM logins WHERE created < ?", (cutoff,))
        return cur.rowcount

    def purge_all(self) -> int:
        """Delete everything (``chat.history: false``); keeps the empty database file."""
        if not self.path.exists():
            return 0
        with self._db() as db:
            db.execute("DELETE FROM messages")
            cur = db.execute("DELETE FROM conversations")
        return cur.rowcount

    def stats(self) -> dict[str, Any]:
        """Totals for ``local-ai chat status`` (no content, no titles)."""
        if not self.path.exists():
            return {"enabled": self.enabled, "conversations": 0, "users": 0, "bytes": 0}
        with self._db() as db:
            convs, users = db.execute(
                "SELECT COUNT(*), COUNT(DISTINCT username) FROM conversations"
            ).fetchone()
            (messages,) = db.execute("SELECT COUNT(*) FROM messages").fetchone()
        size = sum(
            p.stat().st_size
            for p in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm"))
            if p.exists()
        )
        return {
            "enabled": self.enabled,
            "conversations": convs,
            "messages": messages,
            "users": users,
            "bytes": size,
        }
