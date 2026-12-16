"""Conversation history store: isolation, limits, search, retention, login history."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from local_ai_infra.core.errors import UsageError
from local_ai_infra.webchat import history as hist
from local_ai_infra.webchat.history import History


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> History:
    return History(tmp_path / "chat" / "history.db", clock=clock)


def test_create_add_read(store: History) -> None:
    conv = store.create("alice", "", "qwen")
    assert conv.display_title == "Conversation of 2027-01-15T08:00:00Z"
    store.add("alice", conv.id, "user", "hi", model="qwen")
    store.add("alice", conv.id, "assistant", "hello", model="qwen", stopped=True)
    messages = store.messages("alice", conv.id)
    assert [m.role for m in messages] == ["user", "assistant"]
    assert messages[1].stopped
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    with store._db() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_per_user_isolation(store: History) -> None:
    conv = store.create("alice", "secret plans", "qwen")
    store.add("alice", conv.id, "user", "the password is swordfish")
    assert store.get("bob", conv.id) is None
    assert store.messages("bob", conv.id) == []
    assert store.search("bob", "swordfish") == []
    assert not store.rename("bob", conv.id, "mine")
    assert not store.delete("bob", conv.id)
    with pytest.raises(UsageError):
        store.add("bob", conv.id, "user", "injected")
    assert store.delete_all("bob") == 0
    assert len(store.messages("alice", conv.id)) == 1
    assert store.get("alice", conv.id) is not None


def test_list_sorted_newest_first_and_search(store: History, clock: Clock) -> None:
    first = store.create("alice", "", "m")
    store.add("alice", first.id, "user", "about 100% of cats_and dogs")
    clock.now += 60
    second = store.create("alice", "Travel", "m")
    assert [c.id for c in store.list_conversations("alice")] == [second.id, first.id]
    assert [c.id for c in store.search("alice", "travel")] == [second.id]
    assert [c.id for c in store.search("alice", "100%")] == [first.id]
    assert [c.id for c in store.search("alice", "cats_and")] == [first.id]
    assert [c.id for c in store.search("alice", "%")] == [first.id]  # literal, not a wildcard
    assert store.search("alice", "a_o") == []  # "_" is literal ("abo" would match a wildcard)
    assert len(store.search("alice", "  ")) == 2


def test_rename_and_titles(store: History) -> None:
    conv = store.create("alice", "", None)
    store.rename("alice", conv.id, "  My\nnew\ttitle " + "x" * 300)
    renamed = store.get("alice", conv.id)
    assert renamed is not None
    assert renamed.title.startswith("My new title x")
    assert len(renamed.title) == hist.MAX_TITLE_CHARS
    store.rename("alice", conv.id, "")
    reset = store.get("alice", conv.id)
    assert reset is not None
    assert reset.display_title.startswith("Conversation of ")


def test_limits(store: History, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(UsageError):
        hist.check_message("")
    with pytest.raises(UsageError):
        hist.check_message("x" * (hist.MAX_MESSAGE_CHARS + 1))
    conv = store.create("alice", "t", None)
    store.add("alice", conv.id, "assistant", "y" * (hist.MAX_ANSWER_CHARS + 10))
    assert store.messages("alice", conv.id)[0].content.endswith("[truncated]")
    monkeypatch.setattr(hist, "MAX_MESSAGES_PER_CONVERSATION", 2)
    store.add("alice", conv.id, "user", "two")
    with pytest.raises(UsageError, match="reached"):
        store.add("alice", conv.id, "user", "three")
    monkeypatch.setattr(hist, "MAX_CONVERSATIONS_PER_USER", 1)
    with pytest.raises(UsageError, match="limit"):
        store.create("alice", "another", None)


def test_retention_purge(store: History, clock: Clock) -> None:
    old = store.create("alice", "old", None)
    store.add("alice", old.id, "user", "x")
    store.record_login("alice", ip="10.0.0.1", user_agent="ua", mfa=False, result="ok")
    clock.now += 10 * 86400
    recent = store.create("alice", "recent", None)
    assert store.purge(0) == 0  # keep forever
    assert store.purge(5) == 1
    assert [c.id for c in store.list_conversations("alice")] == [recent.id]
    assert store.recent_logins("alice") == []


def test_disabled_history_stores_nothing(tmp_path: Path) -> None:
    store = History(tmp_path / "history.db", enabled=False)
    conv = store.create("alice", "t", None)
    assert store.add("alice", conv.id, "user", "hi") is None
    assert store.list_conversations("alice") == []
    assert not store.path.exists()


def test_purge_all(store: History) -> None:
    conv = store.create("alice", "t", None)
    store.add("alice", conv.id, "user", "hi")
    assert store.purge_all() == 1
    assert store.stats()["conversations"] == 0


def test_login_history(store: History, clock: Clock) -> None:
    for i in range(25):
        clock.now += 1
        store.record_login(
            "alice",
            ip="192.0.2.1",
            user_agent="agent\x00\n" + "x" * 500,
            mfa=i % 2 == 0,
            result=f"r{i}",
        )
    store.record_login("bob", ip=None, user_agent=None, mfa=False, result="ok")
    logins = store.recent_logins("alice")
    assert len(logins) == hist.LOGINS_SHOWN
    assert logins[0].result == "r24"
    assert logins[0].user_agent is not None
    assert len(logins[0].user_agent) == hist.MAX_USER_AGENT
    assert "\x00" not in logins[0].user_agent
    assert all(r.result != "ok" for r in logins)


def test_stats(store: History) -> None:
    conv = store.create("alice", "t", None)
    store.add("alice", conv.id, "user", "hi")
    store.create("bob", "t", None)
    stats = store.stats()
    assert stats["conversations"] == 2
    assert stats["users"] == 2
    assert stats["messages"] == 1
    assert stats["bytes"] > 0
