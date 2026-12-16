"""Chat gateway identity on the API front (decision C-4): gateway token + X-Local-AI-User.

The gateway token alone is useless: the identity header must name an enabled chat user of
``/etc/local-ai/chat/users.json``; the user's ``allowed_models`` apply and usage is labelled
``chat:<user>``. Any other token's identity header is ignored, and identity headers never
reach a runtime.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

pytest.importorskip("argon2")

from local_ai_infra.core.context import AppContext
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.apifront.conftest import (
    CLIENT_TOKEN,
    OTHER_TOKEN,
    Harness,
    run,
    token_record,
    write_tokens,
)

Factory = Callable[..., Harness]
GATEWAY = "lai_chat-gateway-0123456789abcdefghijklmnopq"
CUSTOM = "lai_chat-custom-0123456789abcdefghijklmnopqr"
OWUI = "lai_chat-owui-0123456789abcdefghijklmnopqrstu"
LIBRE = "lai_chat-libre-0123456789abcdefghijklmnopqrst"
PASSWORD = "a temporary passphrase"  # noqa: S105 - test value
CHAT = {"model": "qwen3-coder", "messages": [{"role": "user", "content": "hi"}]}


def gw(user: str | None = None, *, token: str = GATEWAY, header: str = "X-Local-AI-User") -> Any:
    headers = {"Authorization": f"Bearer {token}"}
    if user is not None:
        headers[header] = user
    return headers


async def call(h: Harness, method: str, path: str, **kwargs: Any) -> httpx.Response:
    async with h.client() as client:
        return await client.request(method, path, **kwargs)


def add_user(
    ctx: AppContext, name: str, models: list[str] | None = None, groups: tuple[str, ...] = ()
) -> None:
    with ctx.transaction("test-chat-user") as tx:
        ChatUserStore(ctx.paths).create(
            tx, name, PASSWORD, email=f"{name}@Example.org", first_name=name.title(),
            last_name="Doe", actor="test", allowed_models=models, groups=groups,
        )  # fmt: skip


@pytest.fixture
def front(make_front: Factory, app_ctx: AppContext) -> Harness:
    write_tokens(
        app_ctx.paths.etc,
        [
            token_record("tok_laptop", "laptop", CLIENT_TOKEN),
            token_record("tok_ci", "ci", OTHER_TOKEN, models=["embed-*"]),
            token_record("tok_gw", "chat-gateway", GATEWAY, scope="chat-gateway",
                         user_header="X-Local-AI-User"),
            token_record("tok_custom", "chat-custom", CUSTOM, scope="chat-gateway",
                         user_header="X-Remote-User"),
            token_record("tok_owui", "chat-gateway-openwebui", OWUI, scope="chat-gateway",
                         user_header="X-OpenWebUI-User-Email"),
            token_record("tok_libre", "chat-gateway-librechat", LIBRE, scope="chat-gateway",
                         user_header="X-Local-AI-User"),
        ],
    )  # fmt: skip
    add_user(app_ctx, "alice")
    add_user(app_ctx, "bob", ["llama3*"])
    return make_front()


# -- accepted identities ----------------------------------------------------------------------
def test_gateway_request_is_attributed_to_the_chat_user(front: Harness) -> None:
    resp = run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=gw("alice")))
    assert resp.status_code == 200, resp.text
    entry = front.access_entries()[-1]
    assert entry["client"] == "chat:alice"
    assert entry["token_id"] == "tok_gw"  # noqa: S105 - token id, not a secret
    metrics = front.state.metrics.render()
    assert 'client="chat:alice"' in metrics
    upstream = front.runtimes.requests[-1]
    assert not any(name.lower().startswith("x-local-ai-") for name in upstream.headers)
    assert GATEWAY not in str(upstream.headers)


def test_email_identifies_the_user(front: Harness) -> None:
    resp = run(
        call(front, "POST", "/v1/chat/completions", json=CHAT,
             headers=gw("ALICE@example.org"))
    )  # fmt: skip
    assert resp.status_code == 200, resp.text
    assert front.access_entries()[-1]["client"] == "chat:alice"


def test_models_list_is_filtered_by_the_user_allowlist(front: Harness) -> None:
    resp = run(call(front, "GET", "/v1/models", headers=gw("bob")))
    assert resp.status_code == 200
    assert [m["id"] for m in resp.json()["data"]] == ["llama3:8b"]
    everything = run(call(front, "GET", "/v1/models", headers=gw("alice")))
    assert len(everything.json()["data"]) == 3


def test_model_outside_the_user_allowlist_is_refused(front: Harness) -> None:
    resp = run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=gw("bob")))
    assert resp.status_code == 403
    error = resp.json()["error"]
    assert error["type"] == "permission_error"
    assert "chat user 'bob'" in error["message"]
    allowed = dict(CHAT, model="llama3:8b")
    ok = run(call(front, "POST", "/v1/chat/completions", json=allowed, headers=gw("bob")))
    assert ok.status_code == 200


def test_custom_identity_header_from_the_token_record(front: Harness) -> None:
    headers = gw("alice", token=CUSTOM, header="X-Remote-User")
    assert run(call(front, "GET", "/v1/models", headers=headers)).status_code == 200
    # This token reads X-Remote-User only: the default header is not an identity for it.
    wrong = gw("alice", token=CUSTOM)
    assert run(call(front, "GET", "/v1/models", headers=wrong)).status_code == 403
    run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=headers))
    assert "x-remote-user" not in front.runtimes.requests[-1].headers


def test_open_webui_sends_the_real_e_mail(front: Harness) -> None:
    """chat-gateway-openwebui: X-OpenWebUI-User-Email carries the user's real address."""
    headers = gw("bob@example.org", token=OWUI, header="X-OpenWebUI-User-Email")
    models = run(call(front, "GET", "/v1/models", headers=headers))
    assert models.status_code == 200, models.text
    assert [m["id"] for m in models.json()["data"]] == ["llama3:8b"]
    ok = run(call(front, "POST", "/v1/chat/completions", json=dict(CHAT, model="llama3:8b"),
                  headers=headers))  # fmt: skip
    assert ok.status_code == 200
    assert front.access_entries()[-1]["client"] == "chat:bob"
    assert "x-openwebui-user-email" not in front.runtimes.requests[-1].headers
    # An address no chat user has (e.g. Open WebUI's own service admin) is refused.
    ghost = gw("admin-0123@openwebui-admin.local-ai.invalid", token=OWUI,
               header="X-OpenWebUI-User-Email")  # fmt: skip
    assert run(call(front, "GET", "/v1/models", headers=ghost)).status_code == 403
    # The LibreChat-style header means nothing to the Open WebUI token.
    wrong = gw("bob", token=OWUI)
    assert run(call(front, "GET", "/v1/models", headers=wrong)).status_code == 403


def test_librechat_sends_the_username(front: Harness) -> None:
    """chat-gateway-librechat: X-Local-AI-User carries the username."""
    headers = gw("alice", token=LIBRE)
    resp = run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=headers))
    assert resp.status_code == 200, resp.text
    entry = front.access_entries()[-1]
    assert entry["client"] == "chat:alice"
    assert entry["token_id"] == "tok_libre"  # noqa: S105 - token id, not a secret
    spoof = gw("alice", token=LIBRE, header="X-OpenWebUI-User-Email")
    assert run(call(front, "GET", "/v1/models", headers=spoof)).status_code == 403


# -- refused identities -----------------------------------------------------------------------
@pytest.mark.parametrize(
    "value",
    [
        None,  # header missing
        "",
        "mallory",  # unknown user
        "Alice",  # user names are lowercase: no case folding
        "alice\r\nX-Evil: 1",
        "../alice",
        "mallory@example.org",  # unknown e-mail
        "alice@",  # malformed e-mail
        "a" * 200,
        "chat:alice",
    ],
)
def test_gateway_without_a_valid_identity_is_refused(front: Harness, value: str | None) -> None:
    headers = gw()
    if value is not None:
        headers["X-Local-AI-User"] = value
    try:
        resp = run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=headers))
    except httpx.LocalProtocolError:  # httpx refuses CR/LF in header values itself
        return
    assert resp.status_code == 403, value
    assert resp.json()["error"]["type"] == "permission_error"
    assert front.runtimes.requests == [] or all(
        r.url.path == "/v1/models" for r in front.runtimes.requests
    )
    assert front.access_entries()[-1]["outcome"] == "rejected"


def test_refusals_use_the_anthropic_dialect(front: Harness) -> None:
    resp = run(call(front, "POST", "/v1/messages", json=CHAT, headers=gw()))
    assert resp.status_code == 403
    body = resp.json()
    assert body["type"] == "error"
    assert body["error"]["type"] == "permission_error"


def test_disabled_and_deleted_users_are_refused_at_the_next_request(
    front: Harness, app_ctx: AppContext
) -> None:
    store = ChatUserStore(app_ctx.paths)
    assert run(call(front, "GET", "/v1/models", headers=gw("alice"))).status_code == 200
    with app_ctx.transaction("t") as tx:
        store.update(tx, "alice", disabled=True)
    disabled = run(call(front, "GET", "/v1/models", headers=gw("alice")))
    assert disabled.status_code == 403
    unknown = run(call(front, "GET", "/v1/models", headers=gw("mallory")))
    # Same message for unknown and disabled: no account enumeration.
    assert disabled.json() == unknown.json()
    with app_ctx.transaction("t") as tx:
        store.update(tx, "alice", disabled=False)
    assert run(call(front, "GET", "/v1/models", headers=gw("alice"))).status_code == 200
    with app_ctx.transaction("t") as tx:
        store.delete(tx, "alice")
    assert run(call(front, "GET", "/v1/models", headers=gw("alice"))).status_code == 403


def test_conflicting_identity_headers_are_refused(front: Harness) -> None:
    headers = [
        ("Authorization", f"Bearer {GATEWAY}"),
        ("X-Local-AI-User", "alice"),
        ("X-Local-AI-User", "bob"),
    ]
    assert run(call(front, "GET", "/v1/models", headers=headers)).status_code == 403


def test_gateway_scope_not_accepted_when_removed_from_token_scopes(
    make_front: Factory, front: Harness
) -> None:
    h = make_front(token_scopes=("inference",))
    assert run(call(h, "GET", "/v1/models", headers=gw("alice"))).status_code == 401


def test_gateway_without_chat_user_store_is_refused(front: Harness) -> None:
    front.state.chat_users = None
    resp = run(call(front, "GET", "/v1/models", headers=gw("alice")))
    assert resp.status_code == 403


def test_missing_user_store_refuses_everyone(front: Harness, app_ctx: AppContext) -> None:
    ChatUserStore(app_ctx.paths).path.unlink()
    assert run(call(front, "GET", "/v1/models", headers=gw("alice"))).status_code == 403


# -- spoofing with ordinary tokens ------------------------------------------------------------
def test_inference_token_identity_header_is_ignored_and_stripped(front: Harness) -> None:
    headers = {
        "Authorization": f"Bearer {CLIENT_TOKEN}",
        "X-Local-AI-User": "bob",
        "X-Local-AI-Email": "bob@example.org",
        "X-Local-AI-Name": "Bob",
    }
    resp = run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=headers))
    assert resp.status_code == 200  # bob's allowlist does not apply: the header is ignored
    assert front.access_entries()[-1]["client"] == "laptop"
    upstream = front.runtimes.requests[-1]
    assert not any(name.lower().startswith("x-local-ai-") for name in upstream.headers)
    models = run(call(front, "GET", "/v1/models", headers=headers))
    assert len(models.json()["data"]) == 3


def test_restricted_token_cannot_widen_its_models_with_a_header(front: Harness) -> None:
    headers = {"Authorization": f"Bearer {OTHER_TOKEN}", "X-Local-AI-User": "alice"}
    resp = run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=headers))
    assert resp.status_code == 403
    assert front.access_entries()[-1]["client"] == "ci"


def test_gateway_token_restrictions_also_apply(front: Harness, app_ctx: AppContext) -> None:
    write_tokens(
        app_ctx.paths.etc,
        [token_record("tok_gw2", "chat-gateway", GATEWAY, scope="chat-gateway",
                      models=["embed-*"])],
    )  # fmt: skip
    resp = run(call(front, "POST", "/v1/chat/completions", json=CHAT, headers=gw("alice")))
    assert resp.status_code == 403
    listed = run(call(front, "GET", "/v1/models", headers=gw("alice")))
    assert [m["id"] for m in listed.json()["data"]] == ["embed-small"]


def test_misconfigured_header_name_fails_closed(front: Harness, app_ctx: AppContext) -> None:
    write_tokens(
        app_ctx.paths.etc,
        [token_record("tok_gw3", "chat-gateway", GATEWAY, scope="chat-gateway",
                      user_header="Authorization")],
    )  # fmt: skip
    headers = gw("alice", header="Authorization")
    headers["Authorization"] = f"Bearer {GATEWAY}"
    assert run(call(front, "GET", "/v1/models", headers=headers)).status_code == 403


# -- per-user limits and logs ------------------------------------------------------------------
def test_rate_limit_is_per_chat_user(make_front: Factory, front: Harness) -> None:
    h = make_front(rate_per_minute=1.0, rate_burst=1)
    body = dict(CHAT, model="llama3:8b")
    first = run(call(h, "POST", "/v1/chat/completions", json=body, headers=gw("alice")))
    assert first.status_code == 200
    second = run(call(h, "POST", "/v1/chat/completions", json=body, headers=gw("alice")))
    assert second.status_code == 429
    other = run(call(h, "POST", "/v1/chat/completions", json=body, headers=gw("bob")))
    assert other.status_code == 200


def test_refusal_logs_carry_no_secret(front: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="local_ai.apifront")
    run(call(front, "GET", "/v1/models", headers=gw("mallory")))
    text = caplog.text + front.access_log.read_text()
    assert GATEWAY not in text
    assert PASSWORD not in text
    assert "unknown-or-disabled" in caplog.text


# -- personal tokens (extra.owner) ------------------------------------------------------------
PERSONAL = "lai_personal-alice-0123456789abcdefghijklmn"
PERSONAL_BOB = "lai_personal-bob-0123456789abcdefghijklmnop"


@pytest.fixture
def personal(front: Harness, app_ctx: AppContext) -> Harness:
    write_tokens(
        app_ctx.paths.etc,
        [
            token_record("tok_pa", "user:alice/laptop", PERSONAL, owner="alice",
                         label="laptop", kind="personal", expires="2099-01-01T00:00:00Z"),
            token_record("tok_pb", "user:bob/ide", PERSONAL_BOB, owner="bob", label="ide",
                         kind="personal", expires="2099-01-01T00:00:00Z", models=["*:8b"]),
        ],
    )  # fmt: skip
    return front


def bearer(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def test_personal_token_is_attributed_to_its_owner(personal: Harness) -> None:
    resp = run(call(personal, "POST", "/v1/chat/completions", json=CHAT, headers=bearer(PERSONAL)))
    assert resp.status_code == 200, resp.text
    entry = personal.access_entries()[-1]
    assert (entry["client"], entry["token_id"]) == ("chat:alice", "tok_pa")
    assert 'client="chat:alice"' in personal.state.metrics.render()


def test_personal_token_ignores_identity_headers(personal: Harness) -> None:
    headers = bearer(PERSONAL_BOB, **{"X-Local-AI-User": "alice"})
    resp = run(call(personal, "POST", "/v1/chat/completions", json=CHAT, headers=headers))
    assert resp.status_code == 403  # bob may not use qwen3-coder, whatever the header says
    assert personal.access_entries()[-1]["client"] == "chat:bob"


def test_personal_token_models_are_the_intersection(personal: Harness) -> None:
    listed = run(call(personal, "GET", "/v1/models", headers=bearer(PERSONAL_BOB)))
    assert [m["id"] for m in listed.json()["data"]] == ["llama3:8b"]
    body = dict(CHAT, model="embed-small")
    refused = run(call(personal, "POST", "/v1/embeddings", json=body, headers=bearer(PERSONAL_BOB)))
    assert refused.status_code == 403


def test_personal_token_of_disabled_or_deleted_user(personal: Harness, app_ctx: AppContext) -> None:
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        store.update(tx, "alice", disabled=True)
    assert run(call(personal, "GET", "/v1/models", headers=bearer(PERSONAL))).status_code == 403
    with app_ctx.transaction("t") as tx:
        store.update(tx, "alice", disabled=False)
    assert run(call(personal, "GET", "/v1/models", headers=bearer(PERSONAL))).status_code == 200
    with app_ctx.transaction("t") as tx:
        store.delete(tx, "alice")
    assert run(call(personal, "GET", "/v1/models", headers=bearer(PERSONAL))).status_code == 403


def test_expired_personal_token_is_refused(front: Harness, app_ctx: AppContext) -> None:
    write_tokens(
        app_ctx.paths.etc,
        [token_record("tok_old", "user:alice/old", PERSONAL, owner="alice",
                      expires="2020-01-01T00:00:00Z")],
    )  # fmt: skip
    assert run(call(front, "GET", "/v1/models", headers=bearer(PERSONAL))).status_code == 401


def test_malformed_owner_fails_closed(front: Harness, app_ctx: AppContext) -> None:
    write_tokens(
        app_ctx.paths.etc,
        [token_record("tok_bad", "user:x/y", PERSONAL, owner="../Alice")],
    )  # fmt: skip
    assert run(call(front, "GET", "/v1/models", headers=bearer(PERSONAL))).status_code == 403


def test_group_models_apply_when_the_user_has_no_own_list(
    make_front: Factory, front: Harness, app_ctx: AppContext
) -> None:
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        store.create_group(tx, "embedders", allowed_models=["embed-*"])
    add_user(app_ctx, "carol", groups=("embedders",))
    listed = run(call(front, "GET", "/v1/models", headers=gw("carol")))
    assert [m["id"] for m in listed.json()["data"]] == ["embed-small"]
    with app_ctx.transaction("t") as tx:
        store.update(tx, "carol", allowed_models=["llama3*"])  # the user's own list wins
    listed = run(call(front, "GET", "/v1/models", headers=gw("carol")))
    assert [m["id"] for m in listed.json()["data"]] == ["llama3:8b"]


def test_invited_user_without_password_still_needs_enabled_account(
    front: Harness, app_ctx: AppContext
) -> None:
    with app_ctx.transaction("t") as tx:
        ChatUserStore(app_ctx.paths).create(
            tx, "dave", None, email="dave@example.org", first_name="D", last_name="E",
            actor="test",
        )  # fmt: skip
        ChatUserStore(app_ctx.paths).update(tx, "dave", disabled=True)
    assert run(call(front, "GET", "/v1/models", headers=gw("dave"))).status_code == 403
