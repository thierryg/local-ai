"""The chat gateway token: idempotent creation, recovery, revocation, console restrictions."""

from __future__ import annotations

import stat

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.webadmin import security
from local_ai_infra.webadmin.stores import TokenStore
from local_ai_infra.webchat.frontends.base import GATEWAY_CLIENT, GATEWAY_SCOPE, USER_HEADER
from local_ai_infra.webchat.gateway import (
    active_gateway_records,
    ensure_gateway_token,
    gateway_token_file,
    read_gateway_token,
    revoke_gateway_token,
    valid_user_header,
)
from tests.conftest import FakeRunner


def ensure(ctx: AppContext, **kwargs: str) -> str:
    with ctx.transaction("test-gateway") as tx:
        path = ensure_gateway_token(ctx, tx, **kwargs)
    return path.read_text(encoding="utf-8").strip()


def test_creates_token_record_and_secret_file(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    secret = ensure(app_ctx)
    path = gateway_token_file(app_ctx.paths)
    assert path == app_ctx.paths.etc / "tokens" / "chat-gateway.token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    records = active_gateway_records(TokenStore(app_ctx.paths))
    assert len(records) == 1
    record = records[0]
    assert (record.client, record.scope) == (GATEWAY_CLIENT, GATEWAY_SCOPE)
    assert record.extra == {"user_header": USER_HEADER}
    assert record.digest == security.token_digest(secret)
    assert ("chown", "local-ai:local-ai", str(path)) in fake_runner.calls
    # Only the digest is stored.
    assert secret not in TokenStore(app_ctx.paths).path.read_text()
    assert read_gateway_token(app_ctx.paths) == secret


def test_is_idempotent(app_ctx: AppContext) -> None:
    first = ensure(app_ctx)
    second = ensure(app_ctx)
    assert first == second
    assert len(TokenStore(app_ctx.paths).load()) == 1


def test_missing_file_revokes_and_recreates(app_ctx: AppContext) -> None:
    first = ensure(app_ctx)
    gateway_token_file(app_ctx.paths).unlink()
    second = ensure(app_ctx)
    assert second != first
    records = TokenStore(app_ctx.paths).load()
    assert [r.active for r in records] == [False, True]
    assert records[1].digest == security.token_digest(second)


def test_revoked_record_is_replaced(app_ctx: AppContext) -> None:
    first = ensure(app_ctx)
    store = TokenStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        store.revoke(tx, store.load()[0].id)
    second = ensure(app_ctx)
    assert second != first
    assert len(active_gateway_records(store)) == 1


def test_header_change_rotates_the_token(app_ctx: AppContext) -> None:
    first = ensure(app_ctx)
    second = ensure(app_ctx, user_header="X-Remote-User")
    assert second != first
    (record,) = active_gateway_records(TokenStore(app_ctx.paths))
    assert record.extra["user_header"] == "X-Remote-User"


def test_other_client_and_invalid_header(app_ctx: AppContext) -> None:
    ensure(app_ctx, client="chat-librechat")
    assert gateway_token_file(app_ctx.paths, "chat-librechat").exists()
    with pytest.raises(UsageError):
        ensure(app_ctx, user_header="Authorization")
    assert not valid_user_header("Cookie")
    assert not valid_user_header("X-Bad Header")
    assert valid_user_header("X-Local-AI-User")


def test_failed_transaction_rolls_back(app_ctx: AppContext) -> None:
    def failing() -> None:
        with app_ctx.transaction("t") as tx:
            ensure_gateway_token(app_ctx, tx)
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        failing()
    assert not gateway_token_file(app_ctx.paths).exists()
    assert active_gateway_records(TokenStore(app_ctx.paths)) == []


def test_revoke(app_ctx: AppContext) -> None:
    ensure(app_ctx)
    with app_ctx.transaction("t") as tx:
        revoked = revoke_gateway_token(app_ctx, tx, GATEWAY_CLIENT)
    assert len(revoked) == 1
    assert not gateway_token_file(app_ctx.paths).exists()
    assert active_gateway_records(TokenStore(app_ctx.paths)) == []
    with app_ctx.transaction("t") as tx:
        assert revoke_gateway_token(app_ctx, tx) == []


def test_console_cannot_create_gateway_tokens(app_ctx: AppContext) -> None:
    store = TokenStore(app_ctx.paths)
    with pytest.raises(UsageError, match="managed by local-ai"), app_ctx.transaction("t") as tx:
        store.create(tx, "evil", GATEWAY_SCOPE, "admin")
    with pytest.raises(UsageError, match="invalid token scope"), app_ctx.transaction("t") as tx:
        store.create(tx, "evil", "root", "admin", internal=True)
    with app_ctx.transaction("t") as tx:
        record, _ = store.create(tx, "ci", "inference", "admin", extra={"models": ["a*"]})
    assert record.extra == {"models": ["a*"]}
    with app_ctx.transaction("t") as tx:
        legacy, _ = store.create(tx, "ci2", "inference", "admin")
    assert legacy.extra == {}
