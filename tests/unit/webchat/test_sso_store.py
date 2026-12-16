"""SSO additions of the account store: JIT upsert, linking rules, groups, sync application."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("argon2")

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, UsageError
from local_ai_infra.webchat.users import (
    ChatUserStore,
    ExternalProfile,
    RemoteState,
    SsoConflictError,
)
from tests.unit.webchat.chatkit import PASSWORD, add_user

ISS = "https://idp.example.org/realms/acme"


def profile(
    sub: str = "s-1",
    username: str = "ada",
    email: str = "ada@corp.example",
    groups: tuple[str, ...] = ("chat-users",),
    managed: tuple[str, ...] = ("chat-users", "power"),
) -> ExternalProfile:
    return ExternalProfile(ISS, sub, username, email, "Ada", "Lovelace", groups, managed)


@pytest.fixture
def store(app_ctx: AppContext) -> ChatUserStore:
    s = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        for name in ("chat-users", "power", "local-extra"):
            s.create_group(tx, name)
    return s


def upsert(ctx: AppContext, store: ChatUserStore, prof: ExternalProfile, **kw: bool) -> object:
    with ctx.transaction("t") as tx:
        return store.sso_upsert(tx, prof, **kw)


def test_jit_create_then_update_by_subject(app_ctx: AppContext, store: ChatUserStore) -> None:
    result = upsert(app_ctx, store, profile())
    assert result.action == "created"  # type: ignore[attr-defined]
    user = store.get("ada")
    assert user is not None
    assert user.is_sso
    assert not user.has_password
    assert user.external_id == f"{ISS}#s-1"
    assert user.groups == ["chat-users"]
    assert user.created_by == "sso"
    assert user.last_sso_login
    assert user.public()["invitation_pending"] is False
    # E-mail and name changed at the IdP: same account (matched on sub).
    again = upsert(app_ctx, store, profile(email="ada.l@corp.example", username="ada2"))
    assert again.action == "updated"  # type: ignore[attr-defined]
    updated = store.get("ada")
    assert updated is not None
    assert updated.email == "ada.l@corp.example"
    assert store.get("ada2") is None


def test_groups_recomputed_local_groups_kept(app_ctx: AppContext, store: ChatUserStore) -> None:
    upsert(app_ctx, store, profile(groups=("chat-users", "power")))
    with app_ctx.transaction("t") as tx:
        store.update(tx, "ada", groups=["chat-users", "power", "local-extra"])
    upsert(app_ctx, store, profile(groups=("chat-users",)))
    user = store.get("ada")
    assert user is not None
    assert user.groups == ["chat-users", "local-extra"]


def test_missing_local_group_reported(app_ctx: AppContext, store: ChatUserStore) -> None:
    result = upsert(
        app_ctx, store, profile(groups=("chat-users", "ghost"), managed=("chat-users", "ghost"))
    )
    assert result.missing_groups == ["ghost"]  # type: ignore[attr-defined]


def test_local_account_with_same_email_conflict(app_ctx: AppContext, store: ChatUserStore) -> None:
    add_user(app_ctx, "ada")  # ada@example.org
    with pytest.raises(SsoConflictError) as err:
        upsert(app_ctx, store, profile(email="ada@example.org"))
    assert err.value.reason == "email-local"
    local = store.get("ada")
    assert local is not None
    assert not local.is_sso
    assert local.has_password


def test_link_existing_by_email(app_ctx: AppContext, store: ChatUserStore) -> None:
    add_user(app_ctx, "ada")
    with app_ctx.transaction("t") as tx:
        store.create_link(tx, "ada", "reset", actor="admin")
    result = upsert(app_ctx, store, profile(email="ada@example.org"), link_by_email=True)
    assert result.action == "linked"  # type: ignore[attr-defined]
    user = store.get("ada")
    assert user is not None
    assert user.is_sso
    assert not user.has_password
    assert json.loads(store.links_path.read_text())["links"] == []
    assert store.authenticate("ada", PASSWORD) is None


def test_email_of_another_sso_identity(app_ctx: AppContext, store: ChatUserStore) -> None:
    upsert(app_ctx, store, profile())
    with pytest.raises(SsoConflictError) as err:
        upsert(app_ctx, store, profile(sub="s-2", username="ada-other"))
    assert err.value.reason == "email-sso"


def test_username_collision_deterministic(app_ctx: AppContext, store: ChatUserStore) -> None:
    add_user(app_ctx, "ada")
    result = upsert(app_ctx, store, profile(email="other@corp.example"))
    name = result.user.username  # type: ignore[attr-defined]
    assert name.startswith("ada-")
    assert len(name) == 12
    with app_ctx.transaction("t") as tx:
        store.delete(tx, name)
    again = upsert(app_ctx, store, profile(email="other@corp.example"))
    assert again.user.username == name  # type: ignore[attr-defined]


def test_disabled_locally_stays_refused(app_ctx: AppContext, store: ChatUserStore) -> None:
    upsert(app_ctx, store, profile())
    with app_ctx.transaction("t") as tx:
        store.update(tx, "ada", disabled=True)
    with pytest.raises(SsoConflictError) as err:
        upsert(app_ctx, store, profile())
    assert err.value.reason == "disabled"


def test_disabled_by_idp_lifted_by_login(app_ctx: AppContext, store: ChatUserStore) -> None:
    upsert(app_ctx, store, profile())
    with app_ctx.transaction("t") as tx:
        store.sso_apply_remote(tx, [RemoteState("ada", f"{ISS}#s-1", "disabled")])
    user = store.get("ada")
    assert user is not None
    assert user.disabled
    assert user.idp_disabled
    result = upsert(app_ctx, store, profile())
    assert result.reenabled  # type: ignore[attr-defined]
    user = store.get("ada")
    assert user is not None
    assert not user.disabled


def test_password_paths_refused_for_sso(app_ctx: AppContext, store: ChatUserStore) -> None:
    upsert(app_ctx, store, profile())
    with app_ctx.transaction("t") as tx, pytest.raises(UsageError, match="single sign-on"):
        store.set_password(tx, "ada", "a brand new passphrase", must_change=True)
    with app_ctx.transaction("t") as tx, pytest.raises(UsageError, match="single sign-on"):
        store.create_link(tx, "ada", "reset", actor="admin")
    with app_ctx.transaction("t") as tx, pytest.raises(UsageError, match="IdP"):
        store.update(tx, "ada", first_name="Mallory")
    with app_ctx.transaction("t") as tx:  # unchanged names are accepted (console form)
        store.update(tx, "ada", first_name="Ada", groups=["chat-users", "local-extra"])


def test_admin_link_and_unlink(app_ctx: AppContext, store: ChatUserStore) -> None:
    add_user(app_ctx, "bob")
    add_user(app_ctx, "carol")
    with app_ctx.transaction("t") as tx:
        user = store.sso_link(tx, "bob", ISS, "s-bob")
    assert user.is_sso
    assert not user.has_password
    with app_ctx.transaction("t") as tx, pytest.raises(ConflictError):
        store.sso_link(tx, "carol", ISS, "s-bob")
    found = store.find_external(f"{ISS}#s-bob")
    assert found is not None
    assert found.username == "bob"
    with app_ctx.transaction("t") as tx:
        user = store.sso_unlink(tx, "bob")
    assert not user.is_sso
    assert user.external_id is None
    assert not user.has_password
    with app_ctx.transaction("t") as tx, pytest.raises(UsageError):
        store.sso_unlink(tx, "bob")


def test_apply_remote(app_ctx: AppContext, store: ChatUserStore) -> None:
    upsert(app_ctx, store, profile())
    upsert(app_ctx, store, profile(sub="s-2", username="bob", email="bob@corp.example"))
    with app_ctx.transaction("t") as tx:
        store.update(tx, "bob", disabled=True)  # admin decision
    items = [
        RemoteState(
            "ada",
            f"{ISS}#s-1",
            "active",
            email="ada@new.example",
            first_name="Ada",
            last_name="King",
            groups=("power",),
            managed=("chat-users", "power"),
        ),
        RemoteState("bob", f"{ISS}#s-2", "active"),
        RemoteState("ghost", f"{ISS}#s-9", "deleted"),
        RemoteState("ada", "https://other#s-1", "deleted"),  # other identity: ignored
    ]
    with app_ctx.transaction("t") as tx:
        changes = store.sso_apply_remote(tx, items)
    assert changes == [
        {
            "user": "ada",
            "change": "updated",
            "fields": ["last_name", "email", "groups"],
            "groups": ["power"],
        }
    ]
    bob = store.get("bob")
    assert bob is not None
    assert bob.disabled
    ada = store.get("ada")
    assert ada is not None
    assert ada.last_sync
    assert ada.email == "ada@new.example"
    with app_ctx.transaction("t") as tx:
        changes = store.sso_apply_remote(tx, [RemoteState("ada", f"{ISS}#s-1", "unknown")])
    assert changes == []
