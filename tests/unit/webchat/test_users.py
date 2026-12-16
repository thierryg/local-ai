"""Chat user store v2: e-mail key, names, groups, links, second factor, locking."""

from __future__ import annotations

import json
import stat
from typing import Any

import pytest

pytest.importorskip("argon2")

from local_ai_infra.core import totp
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, ConflictError, UsageError
from local_ai_infra.settings import load_settings
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webchat.users import (
    ChatUserStore,
    effective_models,
    may_use,
    mfa_needed,
)

PASSWORD = "correct horse battery staple"  # noqa: S105 - test fixture
OTHER = "another long passphrase 42"


@pytest.fixture
def store(app_ctx: AppContext) -> ChatUserStore:
    return ChatUserStore(app_ctx.paths)


def _create(
    app_ctx: AppContext,
    store: ChatUserStore,
    name: str = "alice",
    password: str | None = PASSWORD,
    **kw: Any,
) -> None:
    kw.setdefault("email", f"{name}@Example.org")
    kw.setdefault("first_name", name.title())
    kw.setdefault("last_name", "Doe")
    with app_ctx.transaction("chat-user") as tx:
        store.create(tx, name, password, actor="admin", **kw)


def test_create_hashes_password_and_sets_modes(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store)
    raw = store.path.read_text(encoding="utf-8")
    assert PASSWORD not in raw
    data = json.loads(raw)
    assert data["version"] == 2
    record = data["users"][0]
    assert record["password_hash"].startswith("$argon2id$")
    assert record["email"] == "alice@example.org"
    assert record["must_change_password"] is True
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o640
    user = store.get("alice")
    assert user is not None
    assert user.display_name == "Alice Doe"
    public = user.public()
    assert "password_hash" not in public
    assert public["invitation_pending"] is False


def test_login_by_username_or_email(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store)
    assert store.authenticate("alice", PASSWORD) is not None
    assert store.authenticate("ALICE@example.org", PASSWORD) is not None
    assert store.authenticate("alice", "wrong password here") is None
    assert store.authenticate("bob", PASSWORD) is None
    assert store.authenticate("x" * 300, PASSWORD) is None


def test_email_is_unique_and_validated(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store)
    with pytest.raises(ConflictError, match="e-mail"):
        _create(app_ctx, store, "alice2", email="ALICE@example.org")
    with pytest.raises(ConflictError):
        _create(app_ctx, store, "alice", email="other@example.org")
    with pytest.raises(UsageError, match="e-mail"):
        _create(app_ctx, store, "carol", email="not-an-address")


@pytest.mark.parametrize("name", ["Alice", "1abc", "a" * 33, "a b", "", "root/x"])
def test_invalid_usernames(app_ctx: AppContext, store: ChatUserStore, name: str) -> None:
    with pytest.raises(UsageError):
        _create(app_ctx, store, name, email="x@example.org")


def test_disabled_user_cannot_log_in(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store)
    with app_ctx.transaction("chat-user") as tx:
        store.update(tx, "alice", disabled=True)
    assert store.authenticate("alice", PASSWORD) is None


def test_password_policy(app_ctx: AppContext, store: ChatUserStore) -> None:
    with pytest.raises(UsageError):
        _create(app_ctx, store, password="short")  # noqa: S106 - rejected value


def test_admin_reset_then_self_service_change(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store, must_change_password=False)
    with app_ctx.transaction("chat-user") as tx:
        assert store.set_password(tx, "alice", OTHER, must_change=True).must_change_password
    with pytest.raises(UsageError), app_ctx.transaction("chat-user") as tx:
        store.set_password(tx, "alice", OTHER, must_change=False)
    with app_ctx.transaction("chat-user") as tx:
        assert not store.set_password(tx, "alice", PASSWORD, must_change=False).must_change_password
    assert store.authenticate("alice", PASSWORD) is not None


def test_invitation_link_flow(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store, password=None)
    user = store.get("alice")
    assert user is not None
    assert user.public()["invitation_pending"] is True
    assert store.authenticate("alice", "") is None
    with app_ctx.transaction("link") as tx:
        secret = store.create_link(tx, "alice", "invite", actor="admin")
    assert secret not in store.links_path.read_text(encoding="utf-8")
    assert stat.S_IMODE(store.links_path.stat().st_mode) == 0o600
    link = store.peek_link(secret)
    assert link is not None
    assert link.purpose == "invite"
    with app_ctx.transaction("link") as tx:
        store.consume_link(tx, secret, PASSWORD)
    assert store.authenticate("alice@example.org", PASSWORD) is not None
    assert store.peek_link(secret) is None
    with pytest.raises(UsageError, match="invalid or has expired"), app_ctx.transaction("l") as tx:
        store.consume_link(tx, secret, OTHER)


def test_new_link_replaces_older_and_expired_link(
    app_ctx: AppContext, store: ChatUserStore
) -> None:
    _create(app_ctx, store)
    with app_ctx.transaction("link") as tx:
        first = store.create_link(tx, "alice", "reset", actor="admin")
        second = store.create_link(tx, "alice", "reset", actor="admin")
    assert store.peek_link(first) is None
    assert store.peek_link(second) is not None
    with app_ctx.transaction("link") as tx:
        expired = store.create_link(tx, "alice", "reset", actor="admin", ttl_hours=0)
    assert store.peek_link(expired) is None


def test_groups_and_effective_models(app_ctx: AppContext, store: ChatUserStore) -> None:
    with app_ctx.transaction("group") as tx:
        store.create_group(tx, "dev", allowed_models=["qwen*"])
        store.create_group(tx, "ops", allowed_models=["llama*"], mfa_required=True)
        store.create_group(tx, "all")
    _create(app_ctx, store, groups=["dev", "ops"])
    groups = store.load_groups()
    user = store.get("alice")
    assert user is not None
    assert effective_models(user, groups) == ["qwen*", "llama*"]
    assert may_use(user, groups, "qwen3-8b")
    assert not may_use(user, groups, "mistral")
    assert mfa_needed(user, groups, "optional")
    assert not mfa_needed(user, groups, "off")
    with app_ctx.transaction("u") as tx:
        store.update(tx, "alice", groups=["dev", "all"])
    assert effective_models(store.get("alice"), groups) is None  # type: ignore[arg-type]
    with app_ctx.transaction("u") as tx:
        store.update(tx, "alice", allowed_models=["phi*"])
    assert effective_models(store.get("alice"), groups) == ["phi*"]  # type: ignore[arg-type]
    with pytest.raises(UsageError, match="unknown group"), app_ctx.transaction("u") as tx:
        store.update(tx, "alice", groups=["nope"])
    with app_ctx.transaction("g") as tx:
        assert store.delete_group(tx, "dev") == 1
    assert store.get("alice").groups == ["all"]  # type: ignore[union-attr]


def test_mfa_enrollment_verification_recovery_reset(
    app_ctx: AppContext, store: ChatUserStore
) -> None:
    _create(app_ctx, store)
    secret = totp.generate_secret()
    wrong = "000000" if totp.totp(secret) != "000000" else "111111"
    with pytest.raises(UsageError), app_ctx.transaction("mfa") as tx:
        store.enroll_mfa(tx, "alice", secret, wrong)
    with app_ctx.transaction("mfa") as tx:
        codes = store.enroll_mfa(tx, "alice", secret, totp.totp(secret))
    assert store.get("alice").mfa_enabled  # type: ignore[union-attr]
    assert secret not in store.path.read_text(encoding="utf-8")
    assert stat.S_IMODE(store.mfa_path.stat().st_mode) == 0o600
    # The enrollment code is consumed: it cannot be replayed.
    with app_ctx.transaction("mfa") as tx:
        assert not store.verify_second_factor(tx, "alice", totp.totp(secret))
    with app_ctx.transaction("mfa") as tx:
        assert store.verify_second_factor(tx, "alice", codes[0])
    with app_ctx.transaction("mfa") as tx:
        assert not store.verify_second_factor(tx, "alice", codes[0])  # single use
    with app_ctx.transaction("mfa") as tx:
        store.reset_mfa(tx, "alice")
    assert store.get_mfa("alice") is None
    assert not store.get("alice").mfa_enabled  # type: ignore[union-attr]


def test_delete_removes_mfa_and_links(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store)
    secret = totp.generate_secret()
    with app_ctx.transaction("x") as tx:
        store.enroll_mfa(tx, "alice", secret, totp.totp(secret))
        link = store.create_link(tx, "alice", "reset", actor="admin")
    with app_ctx.transaction("x") as tx:
        store.delete(tx, "alice")
    assert store.get_mfa("alice") is None
    assert store.peek_link(link) is None
    with pytest.raises(UsageError), app_ctx.transaction("x") as tx:
        store.delete(tx, "alice")


def test_rollback_restores_previous_file(app_ctx: AppContext, store: ChatUserStore) -> None:
    _create(app_ctx, store)

    def _fail() -> None:
        with app_ctx.transaction("chat-user") as tx:
            store.delete(tx, "alice")
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        _fail()
    assert store.get("alice") is not None


def test_corrupt_file(store: ChatUserStore) -> None:
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        store.load()


def test_chat_settings_validation() -> None:
    with pytest.raises(ValueError, match="loopback"):
        ChatSettings(bind="0.0.0.0")  # noqa: S104 - rejected value
    with pytest.raises(ValueError, match="differ"):
        ChatSettings(internal_port=9000, frontend_port=9000)
    assert ChatSettings(public_port=8444).public_url("ai.example") == "https://ai.example:8444/"


def test_chat_public_port_must_not_clash() -> None:
    clash = {"LOCAL_AI__CHAT__ENABLED": "true", "LOCAL_AI__CHAT__PUBLIC_PORT": "8443"}
    with pytest.raises(ConfigError, match=r"chat\.public_port"):
        load_settings(environ=clash)
    assert load_settings(environ={"LOCAL_AI__CHAT__ENABLED": "true"}).chat.mfa == "optional"
