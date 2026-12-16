"""Pull synchronization (Keycloak adapter against the fake admin API)."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("argon2")
pytest.importorskip("cryptography")

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import SsoSettings
from local_ai_infra.webchat.sso_config import read_sync_report
from local_ai_infra.webchat.sso_sync import SAFETY_MIN, keycloak_admin_base, run_sync
from local_ai_infra.webchat.users import ChatUserStore, ExternalProfile
from tests.unit.webchat.fake_idp import (
    ISSUER,
    SYNC_ID,
    SYNC_SECRET,
    FakeIdp,
    sso_config,
    write_client_secret,
)


def pull_settings(**kw: Any) -> SsoSettings:
    data = sso_config(
        provisioning="jit+pull",
        roles_claim="realm_access.roles",
        group_mapping={"staff": ["chat-users"], "role:power": ["power"]},
        sync={"adapter": "keycloak", "client_id": SYNC_ID},
    )
    data.update(kw)
    return SsoSettings.model_validate(data)


@pytest.fixture
def idp() -> FakeIdp:
    fake = FakeIdp()
    fake.add_user("ada", roles=["power"])
    fake.add_user("bob")
    return fake


@pytest.fixture
def store(app_ctx: AppContext, idp: FakeIdp) -> ChatUserStore:
    write_client_secret(app_ctx.paths.root, SYNC_SECRET, "chat-sso-sync-secret")
    s = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        for group in ("chat-users", "power", "local-extra"):
            s.create_group(tx, group)
        for user in idp.users.values():
            s.sso_upsert(
                tx,
                ExternalProfile(
                    ISSUER,
                    user.sub,
                    user.username,
                    user.email,
                    "A",
                    "B",
                    ("chat-users",),
                    ("chat-users", "power"),
                ),
            )
    return s


def audit_sink() -> tuple[list[tuple[str, str, dict[str, Any]]], Any]:
    events: list[tuple[str, str, dict[str, Any]]] = []
    return events, lambda a, r, d: events.append((a, r, d))


def test_admin_base_derivation() -> None:
    assert keycloak_admin_base(pull_settings()) == "https://idp.example.org/admin/realms/acme"
    custom = pull_settings(sync={"adapter": "keycloak", "client_id": "x", "realm": "other"})
    assert keycloak_admin_base(custom) == "https://idp.example.org/admin/realms/other"


def test_sync_disables_refreshes_and_reports(
    app_ctx: AppContext, idp: FakeIdp, store: ChatUserStore
) -> None:
    idp.users["0000-bob"].enabled = False
    idp.users["0000-ada"].last = "King"
    events, audit = audit_sink()
    report = run_sync(app_ctx, pull_settings(), transport=idp.transport(), audit=audit)
    assert report["ok"], report
    assert report["checked"] == 2
    bob = store.get("bob")
    assert bob is not None
    assert bob.disabled
    assert bob.idp_disabled
    assert bob.last_sync
    ada = store.get("ada")
    assert ada is not None
    assert ada.groups == ["chat-users", "power"]
    assert ada.last_name == "King"
    assert {e[0] for e in events} >= {"chat.sso.sync", "chat.sso.sync.disabled"}
    saved = read_sync_report(app_ctx.paths)
    assert saved is not None
    assert saved["ok"]
    assert len(saved["changes"]) == 2
    assert SYNC_SECRET not in str(saved)
    assert "svc-access" not in str(saved)
    # Re-enabled in the IdP: the IdP lifts its own decision.
    idp.users["0000-bob"].enabled = True
    run_sync(app_ctx, pull_settings(), transport=idp.transport())
    bob = store.get("bob")
    assert bob is not None
    assert not bob.disabled


def test_deleted_user_disabled_admin_decision_kept(
    app_ctx: AppContext, idp: FakeIdp, store: ChatUserStore
) -> None:
    with app_ctx.transaction("t") as tx:
        store.update(tx, "ada", disabled=True)  # admin's decision
    del idp.users["0000-bob"]
    run_sync(app_ctx, pull_settings(), transport=idp.transport())
    bob, ada = store.get("bob"), store.get("ada")
    assert bob is not None
    assert bob.disabled
    assert ada is not None
    assert ada.disabled
    assert not ada.idp_disabled


def test_errors_change_nothing(app_ctx: AppContext, idp: FakeIdp, store: ChatUserStore) -> None:
    idp.fail_admin = True
    report = run_sync(app_ctx, pull_settings(), transport=idp.transport())
    assert not report["ok"]
    assert len(report["errors"]) == 2
    assert not any(u.disabled for u in store.all())


def test_bad_service_account(app_ctx: AppContext, idp: FakeIdp, store: ChatUserStore) -> None:
    write_client_secret(app_ctx.paths.root, "wrong", "chat-sso-sync-secret")
    report = run_sync(app_ctx, pull_settings(), transport=idp.transport())
    assert not report["ok"]
    assert "sync-token-401" in report["error"]


def test_not_configured(app_ctx: AppContext, idp: FakeIdp) -> None:
    report = run_sync(app_ctx, SsoSettings.model_validate(sso_config()), transport=idp.transport())
    assert not report["ok"]
    assert "jit+pull" in report["error"]


def test_safety_stop(app_ctx: AppContext, idp: FakeIdp, store: ChatUserStore) -> None:
    with app_ctx.transaction("t") as tx:
        for i in range(SAFETY_MIN + 2):
            user = idp.add_user(f"user{i}")
            store.sso_upsert(
                tx,
                ExternalProfile(
                    ISSUER,
                    user.sub,
                    user.username,
                    user.email,
                    "A",
                    "B",
                    ("chat-users",),
                    ("chat-users",),
                ),
            )
    idp.users.clear()  # e.g. the wrong realm: everybody "not found"
    report = run_sync(app_ctx, pull_settings(), transport=idp.transport())
    assert not report["ok"]
    assert "safety stop" in report["error"]
    assert not any(u.disabled for u in store.all())


def test_custom_roles_claim_leaves_groups(
    app_ctx: AppContext, idp: FakeIdp, store: ChatUserStore
) -> None:
    with app_ctx.transaction("t") as tx:
        store.update(tx, "ada", groups=["chat-users", "power"])
    idp.users["0000-ada"].groups = []
    settings = pull_settings(roles_claim="custom.roles")
    run_sync(app_ctx, settings, transport=idp.transport())
    ada = store.get("ada")
    assert ada is not None
    assert ada.groups == ["chat-users", "power"]
