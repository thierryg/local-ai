"""Personal API tokens of chat users: rules, ownership, lifecycle, store locking."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("argon2")

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, UsageError
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webadmin import security
from local_ai_infra.webadmin.stores import TokenRecord, TokenStore
from local_ai_infra.webchat.personal_tokens import (
    create_personal_token,
    expired,
    list_personal_tokens,
    revoke_all_for_user,
    revoke_personal_token,
)
from local_ai_infra.webchat.users import ChatUserStore

PASSWORD = "a temporary passphrase"  # noqa: S105 - test value


@pytest.fixture
def users(app_ctx: AppContext) -> ChatUserStore:
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        for name in ("alice", "bob"):
            store.create(
                tx, name, PASSWORD, email=f"{name}@example.org", first_name=name.title(),
                last_name="Doe", actor="admin",
            )  # fmt: skip
    return store


def create(ctx: AppContext, user: str, label: str, settings: ChatSettings | None = None,
           days: int | None = None) -> tuple[object, str]:  # fmt: skip
    with ctx.transaction("t") as tx:
        return create_personal_token(
            tx, ctx.paths, settings or ChatSettings(), user, label, expires_days=days,
            actor="admin",
        )  # fmt: skip


def test_create_records_owner_label_expiry(app_ctx: AppContext, users: ChatUserStore) -> None:
    record, secret = create(app_ctx, "alice", "laptop", days=7)
    (stored,) = list_personal_tokens(app_ctx.paths, "alice")
    assert stored.id == record.id  # type: ignore[attr-defined]
    assert stored.client == "user:alice/laptop"
    assert stored.scope == "inference"
    assert stored.extra["owner"] == "alice"
    assert stored.extra["label"] == "laptop"
    assert stored.extra["kind"] == "personal"
    when = datetime.fromisoformat(stored.extra["expires"].replace("Z", "+00:00"))
    assert timedelta(days=6) < when - datetime.now(UTC) <= timedelta(days=7)
    assert stored.digest == security.token_digest(secret)
    assert secret not in TokenStore(app_ctx.paths).path.read_text()
    assert list_personal_tokens(app_ctx.paths, "bob") == []


def test_default_expiry_is_the_maximum(app_ctx: AppContext, users: ChatUserStore) -> None:
    create(app_ctx, "alice", "x", ChatSettings(personal_token_max_days=30))
    (stored,) = list_personal_tokens(app_ctx.paths, "alice")
    when = datetime.fromisoformat(stored.extra["expires"].replace("Z", "+00:00"))
    assert timedelta(days=29) < when - datetime.now(UTC) <= timedelta(days=30)


@pytest.mark.parametrize("days", [0, 91, -1])
def test_validity_bounds(app_ctx: AppContext, users: ChatUserStore, days: int) -> None:
    with pytest.raises(UsageError):
        create(app_ctx, "alice", "x", days=days)


def test_rules(app_ctx: AppContext, users: ChatUserStore) -> None:
    with pytest.raises(UsageError, match="disabled"):
        create(app_ctx, "alice", "x", ChatSettings(personal_tokens=False))
    with pytest.raises(UsageError, match="no enabled chat user"):
        create(app_ctx, "mallory", "x")
    with app_ctx.transaction("t") as tx:
        users.update(tx, "bob", disabled=True)
    with pytest.raises(UsageError, match="no enabled chat user"):
        create(app_ctx, "bob", "x")
    for label in ("", "a/b", "x" * 60, "bad:label"):
        with pytest.raises(UsageError):
            create(app_ctx, "alice", label)
    create(app_ctx, "alice", "dup")
    with pytest.raises(ConflictError):
        create(app_ctx, "alice", "dup")


def test_quota_counts_active_unexpired(app_ctx: AppContext, users: ChatUserStore) -> None:
    settings = ChatSettings(personal_token_max_per_user=2)
    first, _ = create(app_ctx, "alice", "a", settings)
    create(app_ctx, "alice", "b", settings)
    with pytest.raises(ConflictError, match="2 active"):
        create(app_ctx, "alice", "c", settings)
    create(app_ctx, "bob", "a", settings)  # quota is per user
    with app_ctx.transaction("t") as tx:
        revoke_personal_token(tx, app_ctx.paths, "alice", first.id, "admin")  # type: ignore[attr-defined]
    create(app_ctx, "alice", "c", settings)


def test_revoke_refuses_other_users_tokens(app_ctx: AppContext, users: ChatUserStore) -> None:
    bob_token, _ = create(app_ctx, "bob", "ide")
    with pytest.raises(UsageError) as foreign, app_ctx.transaction("t") as tx:
        revoke_personal_token(tx, app_ctx.paths, "alice", bob_token.id, "alice")  # type: ignore[attr-defined]
    with pytest.raises(UsageError) as unknown, app_ctx.transaction("t") as tx:
        revoke_personal_token(tx, app_ctx.paths, "alice", "tok_000000000000", "alice")
    # Same wording apart from the id: no probing of other users' tokens.
    assert str(foreign.value).replace(bob_token.id, "X") == str(unknown.value).replace(  # type: ignore[attr-defined]
        "tok_000000000000", "X"
    )
    assert TokenStore(app_ctx.paths).load()[0].active


def test_revoke_all_for_user(app_ctx: AppContext, users: ChatUserStore) -> None:
    create(app_ctx, "alice", "a")
    create(app_ctx, "alice", "b")
    create(app_ctx, "bob", "a")
    with app_ctx.transaction("t") as tx:
        assert revoke_all_for_user(tx, app_ctx.paths, "alice", "admin") == 2
    assert all(not r.active for r in list_personal_tokens(app_ctx.paths, "alice"))
    assert all(r.active for r in list_personal_tokens(app_ctx.paths, "bob"))


def test_expired_helper() -> None:
    record = TokenRecord("t", "c", "inference", "d", "h", "now", "a",
                         extra={"expires": "2020-01-01T00:00:00Z"})  # fmt: skip
    assert expired(record)
    record.extra["expires"] = "garbage"
    assert expired(record)
    record.extra = {}
    assert not expired(record)


def test_token_store_writes_are_serialized(app_ctx: AppContext) -> None:
    store = TokenStore(app_ctx.paths)
    store.path.parent.mkdir(parents=True)  # exists on installed hosts
    errors: list[Exception] = []

    def worker(n: int) -> None:
        try:
            with app_ctx.transaction(f"t{n}") as tx:
                store.create(tx, f"client-{n}", "inference", "admin")
        except Exception as exc:  # noqa: BLE001 - pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(r.client for r in store.load()) == sorted(f"client-{n}" for n in range(8))
    assert store.lock_path.exists()


def test_console_scope_cannot_forge_personal_tokens(app_ctx: AppContext) -> None:
    store = TokenStore(app_ctx.paths)
    with pytest.raises(UsageError), app_ctx.transaction("t") as tx:
        store.create(tx, "user:alice/x", "inference", "admin", extra={"owner": "alice"})
    with pytest.raises(UsageError), app_ctx.transaction("t") as tx:
        store.create(tx, "user:alice/x", "inference", "admin")
