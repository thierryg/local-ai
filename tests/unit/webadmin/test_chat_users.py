"""Console: chat users and groups pages + JSON API (auth, CSRF, audit, secrets, e-mail)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n import gettext, use_language
from local_ai_infra.notify import chat as notify_chat
from local_ai_infra.notify.mailer import MailError
from local_ai_infra.notify.templates import RenderedMail
from local_ai_infra.settings import Settings
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.stores import TokenStore
from local_ai_infra.webchat import frontends
from local_ai_infra.webchat.personal_tokens import list_personal_tokens
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.webadmin.conftest import audit_lines, page_csrf

TEMP = "a temporary passphrase 1"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str | None]]:
    """Captured e-mails (kind, user, link secret); no SMTP server involved."""
    mails: list[tuple[str, str, str | None]] = []

    def capture(kind: str) -> Any:
        def send(_ctx: Any, user: Any, secret: str | None = None) -> None:
            mails.append((kind, user.username, secret))

        return send

    for kind, name in (
        ("invitation", "send_invitation"),
        ("password-reset", "send_password_reset"),
        ("mfa-reset", "send_mfa_reset"),
        ("account-disabled", "send_account_disabled"),
    ):
        monkeypatch.setattr(notify_chat, name, capture(kind))
    return mails


_CSRF: dict[int, str] = {}


def csrf(client: TestClient) -> str:
    """The session's CSRF token, fetched once (every page render consumes flash messages)."""
    if id(client) not in _CSRF:
        _CSRF[id(client)] = page_csrf(client)
    return _CSRF[id(client)]


@pytest.fixture(autouse=True)
def _fresh_csrf() -> None:
    _CSRF.clear()


def post(client: TestClient, path: str, data: dict[str, Any] | None = None, **kw: Any) -> Any:
    form = {"csrf_token": csrf(client), **(data or {})}
    return client.post(path, data=form, follow_redirects=False, **kw)


def create(client: TestClient, name: str = "alice", **extra: Any) -> Any:
    data = {
        "username": name,
        "email": f"{name}@example.org",
        "first_name": name.title(),
        "last_name": "Doe",
        "mode": "password",
        "password": TEMP,
        "password_confirm": TEMP,
        "all_models": "1",
        **extra,
    }
    return post(client, "/admin/chat-users", data)


def audit_text(state: WebState) -> str:
    return state.audit.path.read_text() if state.audit.path.exists() else ""


def actions(state: WebState) -> list[tuple[str, str]]:
    return [(e["action"], e["result"]) for e in audit_lines(state)]


# -- authentication and CSRF -----------------------------------------------------------------
def test_pages_and_api_require_an_admin(client: TestClient) -> None:
    for path in ("/admin/chat-users", "/admin/chat-groups", "/admin/credentials", "/admin/smtp"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"].startswith("/admin/login")
    for path in (
        "/admin/api/chat-users",
        "/admin/api/chat-groups",
        "/admin/api/credentials",
        "/admin/api/smtp",
    ):
        assert client.get(path).status_code == 401
    assert client.post("/admin/api/chat-users", json={"confirm": True}).status_code == 401


def test_post_requires_csrf(admin_client: TestClient, web_state: WebState) -> None:
    data = {"username": "alice", "email": "a@example.org", "mode": "generate"}
    resp = admin_client.post("/admin/chat-users", data=data, follow_redirects=False)
    assert resp.status_code == 403
    assert ChatUserStore(web_state.ctx.paths).get("alice") is None
    assert ("csrf", "denied") in actions(web_state)
    api = admin_client.post("/admin/api/chat-users", json={"confirm": True, "username": "x"})
    assert api.status_code == 403


# -- users -------------------------------------------------------------------------------------
def test_create_with_temporary_password(admin_client: TestClient, web_state: WebState) -> None:
    resp = create(admin_client)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/admin/chat-users/alice"
    user = ChatUserStore(web_state.ctx.paths).get("alice")
    assert user is not None
    assert user.must_change_password
    assert user.email == "alice@example.org"
    page = admin_client.get("/admin/chat-users/alice").text
    assert "alice@example.org" in page
    assert TEMP not in page
    assert TEMP not in audit_text(web_state)
    assert ("chat-user.create", "ok") in actions(web_state)
    listing = admin_client.get("/admin/chat-users").text
    assert "Alice Doe" in listing
    assert "The web chat is not installed" in listing


def test_create_rejects_mismatch_duplicates_and_bad_input(
    admin_client: TestClient, web_state: WebState
) -> None:
    resp = create(admin_client, password_confirm="something else entirely")  # noqa: S106
    assert resp.status_code == 303
    assert ChatUserStore(web_state.ctx.paths).get("alice") is None
    create(admin_client)
    create(admin_client)  # duplicate
    create(admin_client, "bob", email="ALICE@example.org")  # e-mail already used
    create(admin_client, "Bad Name")
    page = admin_client.get("/admin/chat-users").text
    assert "already exists" in page
    results = [r for a, r in actions(web_state) if a == "chat-user.create"]
    assert results.count("failed") == 3


def test_generated_password_is_shown_once(admin_client: TestClient, web_state: WebState) -> None:
    resp = create(admin_client, mode="generate", password="", password_confirm="")
    assert resp.status_code == 200
    secret = resp.text.split('<code id="secret">')[1].split("</code>")[0]
    assert len(secret) >= 16
    assert ChatUserStore(web_state.ctx.paths).authenticate("alice", secret) is not None
    assert secret not in admin_client.get("/admin/chat-users/alice").text
    assert secret not in audit_text(web_state)


def test_invitation_e_mail(admin_client: TestClient, web_state: WebState, sent: list[Any]) -> None:
    resp = create(admin_client, mode="invite", password="", password_confirm="")
    assert resp.status_code == 303
    user = ChatUserStore(web_state.ctx.paths).get("alice")
    assert user is not None
    assert not user.has_password
    kind, name, secret = sent[-1]
    assert (kind, name) == ("invitation", "alice")
    assert secret
    assert secret not in audit_text(web_state)
    entry = [e for e in audit_lines(web_state) if e["action"] == "chat-user.invite"][-1]
    assert entry["details"]["mail"] == "sent"
    # Resend, then the user has a password: the action becomes a reset link.
    post(admin_client, "/admin/chat-users/alice/invite")
    assert sent[-1][0] == "invitation"


def test_failed_e_mail_is_reported_and_link_shown_once(
    admin_client: TestClient, web_state: WebState, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_a: Any, **_k: Any) -> None:
        raise MailError("SMTP is not configured/enabled")

    monkeypatch.setattr(notify_chat, "send_invitation", fail)
    resp = create(admin_client, mode="invite", password="", password_confirm="")
    assert resp.status_code == 200
    assert "NOT sent" in resp.text
    assert "/_auth/link/" in resp.text
    link = resp.text.split('<code id="secret">')[1].split("</code>")[0]
    entry = [e for e in audit_lines(web_state) if e["action"] == "chat-user.invite"][-1]
    assert entry["result"] == "error"
    assert entry["details"]["mail"] == "failed"
    assert link.rsplit("/", 1)[-1] not in audit_text(web_state)


def test_reset_password_link_and_mfa(
    admin_client: TestClient, web_state: WebState, sent: list[Any]
) -> None:
    create(admin_client)
    resp = post(admin_client, "/admin/chat-users/alice/password", {"generate": "1"})
    assert resp.status_code == 200
    secret = resp.text.split('<code id="secret">')[1].split("</code>")[0]
    store = ChatUserStore(web_state.ctx.paths)
    assert store.authenticate("alice", secret) is not None
    typed = "another temporary pass 2"
    post(
        admin_client,
        "/admin/chat-users/alice/password",
        {"password": typed, "password_confirm": typed},
    )
    assert store.authenticate("alice", typed) is not None
    assert typed not in audit_text(web_state)
    assert post(admin_client, "/admin/chat-users/alice/send-reset").status_code == 303
    assert sent[-1][:2] == ("password-reset", "alice")
    confirm = post(admin_client, "/admin/chat-users/alice/reset-mfa")
    assert confirm.status_code == 200
    assert "Confirm" in confirm.text
    post(admin_client, "/admin/chat-users/alice/reset-mfa", {"confirmed": "1"})
    assert sent[-1][:2] == ("mfa-reset", "alice")
    acts = actions(web_state)
    for action in ("chat-user.reset-password", "chat-user.send-reset", "chat-user.reset-mfa"):
        assert (action, "ok") in acts


def test_disable_enable_update(admin_client: TestClient, web_state: WebState) -> None:
    create(admin_client)
    store = ChatUserStore(web_state.ctx.paths)
    first = post(admin_client, "/admin/chat-users/alice/disable")
    assert first.status_code == 200
    assert "Confirm" in first.text
    user = store.get("alice")
    assert user is not None
    assert not user.disabled
    post(admin_client, "/admin/chat-users/alice/disable", {"confirmed": "1"})
    user = store.get("alice")
    assert user is not None
    assert user.disabled
    post(admin_client, "/admin/chat-users/alice/enable")
    user = store.get("alice")
    assert user is not None
    assert not user.disabled
    with web_state.ctx.transaction("t") as tx:
        store.create_group(tx, "devs", allowed_models=["qwen*"])
    data = {
        "first_name": "Alicia",
        "last_name": "D",
        "groups": ["devs"],
        "models": "llama3* embed-small",
        "mfa_required": "1",
    }
    post(admin_client, "/admin/chat-users/alice/update", data)
    user = store.get("alice")
    assert user is not None
    assert (user.first_name, user.groups) == ("Alicia", ["devs"])
    assert user.allowed_models == ["llama3*", "embed-small"]
    assert user.mfa_required
    post(admin_client, "/admin/chat-users/alice/update", {"all_models": "1", "groups": ["devs"]})
    user = store.get("alice")
    assert user is not None
    assert user.allowed_models is None
    for action in ("chat-user.disable", "chat-user.enable", "chat-user.update"):
        assert (action, "ok") in actions(web_state)


def test_delete_revokes_personal_tokens(admin_client: TestClient, web_state: WebState) -> None:
    create(admin_client)
    resp = post(
        admin_client, "/admin/chat-users/alice/tokens/create", {"label": "laptop", "days": "7"}
    )
    assert resp.status_code == 200
    secret = resp.text.split('<code id="secret">')[1].split("</code>")[0]
    assert secret.startswith("lai_")
    assert secret not in admin_client.get("/admin/chat-users/alice").text
    assert secret not in audit_text(web_state)
    post(admin_client, "/admin/chat-users/alice/delete", {"confirmed": "1"})
    assert ChatUserStore(web_state.ctx.paths).get("alice") is None
    tokens = list_personal_tokens(web_state.ctx.paths, "alice")
    assert tokens
    assert not any(t.active for t in tokens)
    entry = [e for e in audit_lines(web_state) if e["action"] == "chat-user.delete"][-1]
    assert entry["details"]["revoked_count"] == 1


def test_personal_token_revoke_and_revoke_all(
    admin_client: TestClient, web_state: WebState
) -> None:
    create(admin_client)
    create(admin_client, "bob")
    for label in ("a", "b"):
        post(admin_client, "/admin/chat-users/alice/tokens/create", {"label": label})
    post(admin_client, "/admin/chat-users/bob/tokens/create", {"label": "x"})
    alice = list_personal_tokens(web_state.ctx.paths, "alice")
    bob = list_personal_tokens(web_state.ctx.paths, "bob")
    # bob's token through alice's URL: refused like an unknown id.
    post(admin_client, f"/admin/chat-users/alice/tokens/{bob[0].id}/revoke", {"confirmed": "1"})
    assert list_personal_tokens(web_state.ctx.paths, "bob")[0].active
    post(admin_client, f"/admin/chat-users/alice/tokens/{alice[0].id}/revoke", {"confirmed": "1"})
    post(admin_client, "/admin/chat-users/alice/revoke-tokens", {"confirmed": "1"})
    assert not any(t.active for t in list_personal_tokens(web_state.ctx.paths, "alice"))
    assert ("personal-token.revoke", "failed") in actions(web_state)
    assert ("chat-user.revoke-tokens", "ok") in actions(web_state)


# -- language -------------------------------------------------------------------------------
def test_create_with_language_invites_in_that_language(
    admin_client: TestClient, web_state: WebState, monkeypatch: pytest.MonkeyPatch
) -> None:
    mails: list[tuple[str, RenderedMail]] = []

    class FakeMailer:
        @classmethod
        def from_paths(cls, _etc: Any) -> FakeMailer:
            return cls()

        def send(self, to: str, mail: RenderedMail) -> None:
            mails.append((to, mail))

    monkeypatch.setattr(notify_chat, "Mailer", FakeMailer)
    resp = create(admin_client, mode="invite", password="", password_confirm="", language="fr")
    assert resp.status_code == 303
    user = ChatUserStore(web_state.ctx.paths).get("alice")
    assert user is not None
    assert user.language == "fr"
    to, mail = mails[-1]
    assert to == "alice@example.org"
    assert '<html lang="fr">' in mail.html
    with use_language("fr"):
        assert mail.subject == gettext("Your local-ai chat account")
    page = admin_client.get("/admin/chat-users/alice").text
    assert '<option value="fr" lang="fr" selected>Français</option>' in page


def test_create_without_language_is_automatic(
    admin_client: TestClient, web_state: WebState
) -> None:
    create(admin_client)
    user = ChatUserStore(web_state.ctx.paths).get("alice")
    assert user is not None
    assert user.language is None


def test_edit_language(admin_client: TestClient, web_state: WebState) -> None:
    create(admin_client)
    store = ChatUserStore(web_state.ctx.paths)
    base = {"first_name": "Alice", "last_name": "Doe", "all_models": "1"}
    post(admin_client, "/admin/chat-users/alice/update", {**base, "language": "de"})
    user = store.get("alice")
    assert user is not None
    assert user.language == "de"
    post(admin_client, "/admin/chat-users/alice/update", base)  # no field: kept
    user = store.get("alice")
    assert user is not None
    assert user.language == "de"
    assert "Deutsch" in admin_client.get("/admin/chat-users").text
    post(admin_client, "/admin/chat-users/alice/update", {**base, "language": ""})
    user = store.get("alice")
    assert user is not None
    assert user.language is None


def test_invalid_language_is_refused(admin_client: TestClient, web_state: WebState) -> None:
    store = ChatUserStore(web_state.ctx.paths)
    resp = create(admin_client, language="xx")
    assert resp.status_code == 303
    assert store.get("alice") is None
    assert "unknown language code" in admin_client.get("/admin/chat-users").text
    assert ("chat-user.create", "failed") in actions(web_state)
    create(admin_client, language="fr")
    post(admin_client, "/admin/chat-users/alice/update", {"all_models": "1", "language": "xx"})
    user = store.get("alice")
    assert user is not None
    assert user.language == "fr"
    assert ("chat-user.update", "failed") in actions(web_state)


def test_unknown_user_and_action_404(admin_client: TestClient) -> None:
    assert admin_client.get("/admin/chat-users/nobody").status_code == 404
    assert admin_client.get("/admin/chat-users/BAD%20NAME").status_code == 404
    create(admin_client)
    assert post(admin_client, "/admin/chat-users/alice/explode").status_code == 404


def test_frontend_sync_failure_is_audited(
    admin_client: TestClient, web_state: WebState, monkeypatch: pytest.MonkeyPatch
) -> None:
    web_state.ctx.__dict__["settings"] = Settings(
        chat=ChatSettings(enabled=True, frontend="openwebui")
    )

    class Broken:
        def sync_user(self, *_a: Any) -> None:
            raise LocalAIError("Open WebUI is down")

    monkeypatch.setattr(frontends, "get_frontend", lambda _name: Broken())
    create(admin_client)
    entry = [e for e in audit_lines(web_state) if e["action"] == "chat-user.sync"][-1]
    assert entry["result"] == "error"
    assert "Open WebUI is down" in entry["details"]["error"]
    assert "was not updated" in admin_client.get("/admin/chat-users/alice").text

    def missing(_name: str) -> Any:
        raise ModuleNotFoundError("local_ai_infra.webchat.frontends.librechat")

    monkeypatch.setattr(frontends, "get_frontend", missing)
    create(admin_client, "bob")
    assert ChatUserStore(web_state.ctx.paths).get("bob") is not None
    page = admin_client.get("/admin/chat-users").text
    assert "https://localhost/" in page


# -- groups ------------------------------------------------------------------------------------
def test_groups_crud(admin_client: TestClient, web_state: WebState) -> None:
    post(
        admin_client,
        "/admin/chat-groups",
        {"name": "devs", "description": "Developers", "models": "qwen3-*", "mfa_required": "1"},
    )
    store = ChatUserStore(web_state.ctx.paths)
    group = store.load_groups()["devs"]
    assert group.allowed_models == ["qwen3-*"]
    assert group.mfa_required
    create(admin_client, groups=["devs"])
    page = admin_client.get("/admin/chat-groups").text
    assert "1 member: alice" in page
    post(admin_client, "/admin/chat-groups/devs/update", {"description": "D", "all_models": "1"})
    assert store.load_groups()["devs"].allowed_models is None
    confirm = post(admin_client, "/admin/chat-groups/devs/delete")
    assert "Confirm" in confirm.text
    post(admin_client, "/admin/chat-groups/devs/delete", {"confirmed": "1"})
    assert "devs" not in store.load_groups()
    user = store.get("alice")
    assert user is not None
    assert user.groups == []
    for action in ("chat-group.create", "chat-group.update", "chat-group.delete"):
        assert (action, "ok") in actions(web_state)
    post(admin_client, "/admin/chat-groups", {"name": "BAD NAME"})
    assert ("chat-group.create", "failed") in actions(web_state)


# -- JSON API -----------------------------------------------------------------------------------
@pytest.fixture
def api(client: TestClient, web_state: WebState) -> TestClient:
    with web_state.ctx.transaction("t") as tx:
        _, secret = TokenStore(web_state.ctx.paths).create(tx, "automation", "admin", "admin")
    client.headers["Authorization"] = f"Bearer {secret}"
    return client


def test_api_lifecycle(api: TestClient, web_state: WebState, sent: list[Any]) -> None:
    body = {
        "confirm": True,
        "username": "alice",
        "email": "alice@example.org",
        "first_name": "Alice",
        "last_name": "Doe",
        "generate": True,
    }
    resp = api.post("/admin/api/chat-users", json=body)
    assert resp.status_code == 201, resp.text
    generated = resp.json()["password"]
    assert "password_hash" not in json.dumps(resp.json())
    assert api.post("/admin/api/chat-users", json=body).status_code == 409
    assert api.post("/admin/api/chat-users", json={**body, "confirm": False}).status_code == 400
    listing = api.get("/admin/api/chat-users").json()
    assert [u["username"] for u in listing["users"]] == ["alice"]
    assert generated not in json.dumps(listing)
    patched = api.patch(
        "/admin/api/chat-users/alice",
        json={"confirm": True, "models": ["qwen*"], "first_name": "Al"},
    )
    assert patched.json()["user"]["allowed_models"] == ["qwen*"]
    same = api.post("/admin/api/chat-users/alice", json={"confirm": True, "models": None})
    assert same.json()["user"]["allowed_models"] is None
    assert (
        api.post("/admin/api/chat-users/alice/disable", json={"confirm": True}).json()["user"][
            "disabled"
        ]
        is True
    )
    api.post("/admin/api/chat-users/alice/enable", json={"confirm": True})
    reset = api.post(
        "/admin/api/chat-users/alice/password", json={"confirm": True, "generate": True}
    )
    assert reset.json()["password"]
    link = api.post("/admin/api/chat-users/alice/send-reset", json={"confirm": True})
    assert link.json()["mail"] == "sent"
    assert "link" not in link.json()
    tok = api.post(
        "/admin/api/chat-users/alice/tokens", json={"confirm": True, "label": "cli", "days": 3}
    )
    assert tok.status_code == 201
    assert tok.json()["secret"].startswith("lai_")
    assert tok.json()["secret"] not in api.get("/admin/api/chat-users/alice/tokens").text
    assert (
        api.post(
            "/admin/api/chat-users/alice/tokens", json={"confirm": True, "label": "x", "days": 999}
        ).status_code
        == 400
    )
    assert api.get("/admin/api/chat-users/ghost").status_code == 404
    deleted = api.request("DELETE", "/admin/api/chat-users/alice", json={"confirm": True})
    assert deleted.json() == {"deleted": "alice", "tokens_revoked": 1, "sync": "skipped"}
    text = audit_text(web_state)
    assert generated not in text
    assert tok.json()["secret"] not in text
    assert reset.json()["password"] not in text


def test_api_invitation_failure_returns_the_link(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_a: Any, **_k: Any) -> None:
        raise MailError("connection refused")

    monkeypatch.setattr(notify_chat, "send_invitation", fail)
    resp = api.post(
        "/admin/api/chat-users",
        json={
            "confirm": True,
            "username": "bob",
            "email": "bob@example.org",
            "first_name": "B",
            "last_name": "C",
            "invite": True,
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["mail"] == "failed"
    assert "/_auth/link/" in data["link"]
    assert data["mail_error"] == "connection refused"


def test_api_groups(api: TestClient) -> None:
    resp = api.post(
        "/admin/api/chat-groups", json={"confirm": True, "name": "ops", "models": ["llama3*"]}
    )
    assert resp.status_code == 201
    assert (
        api.patch(
            "/admin/api/chat-groups/ops", json={"confirm": True, "mfa_required": True}
        ).json()["group"]["mfa_required"]
        is True
    )
    assert api.get("/admin/api/chat-groups").json()["groups"][0]["name"] == "ops"
    assert (
        api.request("DELETE", "/admin/api/chat-groups/ops", json={"confirm": True}).json()[
            "deleted"
        ]
        == "ops"
    )
    assert api.post("/admin/api/chat-groups/ops/update", json={"confirm": True}).status_code == 404
