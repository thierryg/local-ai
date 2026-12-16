"""E-mails in the recipient's language (chat user or admin preference, else the default)."""

from __future__ import annotations

from collections.abc import Iterator
from email.header import decode_header, make_header

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.i18n import AVAILABLE_LANGUAGES, use_language
from local_ai_infra.notify import chat as notify_chat
from local_ai_infra.notify import cve, render
from local_ai_infra.webadmin.stores import AdminStore
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.notify.test_cve_alerts import ADMIN_PASSWORD, body, configure
from tests.unit.notify.test_notify import SMTP_PASSWORD, _Server, settings_for

VALUES = {"name": "<script>alert(1)</script>", "username": "alice",
          "url": "https://chat.example.org/", "link_url": "https://chat.example.org/_auth/link/x",
          "hours": 48, "host": "ai.example.org"}  # fmt: skip


@pytest.fixture
def server() -> Iterator[_Server]:
    import threading  # noqa: PLC0415

    srv = _Server(starttls=False, password=SMTP_PASSWORD)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def subject(msg: object) -> str:
    return str(make_header(decode_header(msg["Subject"])))  # type: ignore[index]


@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
@pytest.mark.parametrize("kind", ["invitation", "password-reset", "mfa-reset", "test"])
def test_every_mail_in_every_language_escapes_values(kind: str, lang: str) -> None:
    mail = render(kind, lang=lang, **VALUES)
    english = render(kind, lang="en", **VALUES)
    assert f'<html lang="{lang}">' in mail.html
    assert "<script>" not in mail.html
    assert VALUES["link_url"] in mail.text or kind in ("mfa-reset", "test")
    if lang != "en":
        assert mail.subject != english.subject
        assert mail.text != english.text


def test_mail_language_does_not_leak_into_the_caller() -> None:
    with use_language("de"):
        render("test", lang="ja", host="h")
        from local_ai_infra.i18n import get_language  # noqa: PLC0415

        assert get_language() == "de"


def test_invitation_uses_the_user_language_else_the_default(
    app_ctx: AppContext, server: _Server
) -> None:
    configure(app_ctx, settings_for(server))
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        anna = store.create(tx, "anna", None, email="anna@example.org", first_name="Anna",
                            last_name="", actor="admin")  # fmt: skip
        store.set_language(tx, "anna", "fr")
        bob = store.create(tx, "bob", None, email="bob@example.org", first_name="Bob",
                           last_name="", actor="admin")  # fmt: skip
    anna = store.get("anna")
    assert anna is not None
    assert notify_chat.user_language(app_ctx, anna) == "fr"
    assert notify_chat.user_language(app_ctx, bob) == app_ctx.settings.chat.default_language
    notify_chat.send_invitation(app_ctx, anna, "secret")
    notify_chat.send_invitation(app_ctx, bob, "secret")
    first, second = server.received.messages
    assert subject(first) == render("invitation", lang="fr", **VALUES).subject
    assert subject(second) == render("invitation", lang="en", **VALUES).subject


def test_cve_alert_per_recipient_language(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server), recipients=("sec@example.org",))
    admins = AdminStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        admins.set_password(tx, "root", ADMIN_PASSWORD)
        admins.set_email(tx, "root", "root@example.org")
        admins.set_language(tx, "root", "de")
    groups = cve.recipient_languages(app_ctx, ["root@example.org", "sec@example.org"])
    assert groups == {"de": ["root@example.org"], "en": ["sec@example.org"]}
    cve.send_test_alert(app_ctx, actor="admin")
    by_to = {msg["To"]: msg for msg in server.received.messages}
    german = by_to["root@example.org"]
    english = by_to["sec@example.org"]
    assert subject(english).startswith("[local-ai] TEST: 1 new vulnerability")
    assert subject(german) != subject(english)
    assert '<html lang="de">' in body(german, "html")
    assert cve.TEST_ID in body(german)
