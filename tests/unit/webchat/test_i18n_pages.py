"""Web chat in every UI language: pages, language selector, resolution, guide fallback."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core import totp
from local_ai_infra.core.context import AppContext
from local_ai_infra.i18n import AVAILABLE_LANGUAGES, catalog
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webchat import guide
from local_ai_infra.webchat.app import ChatState
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.webchat.chatkit import (
    NEW_PASSWORD,
    PASSWORD,
    FakeApiFront,
    add_user,
    client_for,
    csrf_of,
    login,
    make_state,
)

HTML_LANG = re.compile(r'<html lang="([^"]+)"')
USER_PAGES = ["/", "/_auth/account", "/_auth/password", "/_auth/guide", "/_auth/mfa/enroll",
              "/_auth/logout"]  # fmt: skip
SECRET_RE = re.compile(r'id="totp-secret">([A-Z2-7 ]+)<')
ANONYMOUS_PAGES = ["/_auth/login", "/_auth/guide"]  # /_auth/logout: user page (303 here)


@pytest.fixture
def state(app_ctx: AppContext) -> ChatState:
    add_user(app_ctx)
    return make_state(app_ctx, api=FakeApiFront())


@pytest.fixture
def anonymous(state: ChatState) -> Iterator[TestClient]:
    with client_for(state) as test_client:
        yield test_client


@pytest.fixture
def client(anonymous: TestClient) -> TestClient:
    assert login(anonymous).status_code == 303
    return anonymous


@pytest.fixture
def misses() -> Iterator[set[str]]:
    catalog.MISSES = set()
    try:
        yield catalog.MISSES
    finally:
        catalog.MISSES = None


def _check(response_text: str, lang: str, path: str) -> None:
    found = HTML_LANG.search(response_text)
    assert found is not None, path
    assert found.group(1) == lang, path


@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
def test_every_page_in_every_language(
    client: TestClient, anonymous: TestClient, state: ChatState, lang: str, misses: set[str]
) -> None:
    client.cookies.set("lang", lang)
    csrf = csrf_of(client.get("/").text)
    created = client.post("/api/chat", json={"content": "hi", "model": "qwen3-coder"},
                          headers={"X-CSRF-Token": csrf})  # fmt: skip
    cid = re.search(r'"conversation_id":"([0-9a-f]{24})"', created.text)
    assert cid is not None
    for path in [*USER_PAGES, f"/c/{cid.group(1)}", "/c/" + "0" * 24]:
        response = client.get(path)
        assert response.status_code in (200, 404), (path, response.status_code)
        _check(response.text, lang, path)
    assert client.get(f"/c/{cid.group(1)}/export.md").status_code == 200
    # Account page with a new token (secret, client setup) and form errors.
    form = {"csrf_token": csrf, "label": "laptop", "days": "7", "current_password": PASSWORD}
    created = client.post("/_auth/account/tokens", data=form)
    assert created.status_code == 200
    _check(created.text, lang, "token")
    form = {"csrf_token": csrf, "label": "", "days": "0", "current_password": "wrong"}
    refused = client.post("/_auth/account/tokens", data=form)
    assert refused.status_code == 400
    assert misses == set(), f"{lang}: not in the catalog: {sorted(misses)[:30]}"


@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
def test_pending_steps_in_every_language(app_ctx: AppContext, lang: str, misses: set[str]) -> None:
    """Forced password change, second factor enrollment, recovery codes, code prompt and
    the login errors."""
    add_user(app_ctx, "bob", must_change=True)
    add_user(app_ctx, "carol", mfa_required=True)
    state = make_state(app_ctx, api=FakeApiFront())
    with client_for(state) as bob:
        bob.cookies.set("lang", lang)
        assert login(bob, "bob", "wrong password value").status_code == 401
        assert login(bob, "bob").status_code == 303
        page = bob.get("/_auth/password")
        assert page.status_code == 200
        _check(page.text, lang, "/_auth/password (forced)")
        refused = bob.post("/_auth/password", data={
            "csrf_token": csrf_of(page.text), "current_password": "wrong",
            "new_password": NEW_PASSWORD, "repeat_password": NEW_PASSWORD + "x"})  # fmt: skip
        assert refused.status_code == 400
    with client_for(state) as carol:
        carol.cookies.set("lang", lang)
        assert login(carol, "carol").status_code == 303
        page = carol.get("/_auth/mfa/enroll")
        _check(page.text, lang, "/_auth/mfa/enroll (required)")
        secret = SECRET_RE.search(page.text)
        assert secret is not None
        raw = secret.group(1).replace(" ", "")
        wrong = carol.post("/_auth/mfa/enroll",
                           data={"csrf_token": csrf_of(page.text), "code": "000000"})  # fmt: skip
        assert wrong.status_code == 400
        form = {"csrf_token": csrf_of(page.text), "code": totp.totp(raw)}
        codes = carol.post("/_auth/mfa/enroll", data=form)
        assert codes.status_code == 200
        _check(codes.text, lang, "recovery codes")
    with client_for(state) as carol:
        carol.cookies.set("lang", lang)
        assert login(carol, "carol").status_code == 303
        page = carol.get("/_auth/mfa")
        assert page.status_code == 200
        _check(page.text, lang, "/_auth/mfa")
        wrong = carol.post("/_auth/mfa", data={"csrf_token": csrf_of(page.text), "code": "1"})
        assert wrong.status_code == 401
    assert misses == set(), f"{lang}: not in the catalog: {sorted(misses)[:30]}"


@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
def test_anonymous_pages_in_every_language(
    app_ctx: AppContext, lang: str, misses: set[str]
) -> None:
    state = make_state(app_ctx, api=FakeApiFront())
    with client_for(state) as anonymous:
        anonymous.cookies.set("lang", lang)
        with app_ctx.transaction("t") as tx:
            store = ChatUserStore(app_ctx.paths)
            store.create(tx, "carol", None, email="carol@example.org", first_name="Carol",
                         last_name="", actor="admin")  # fmt: skip
            secret = store.create_link(tx, "carol", "invite", actor="admin")
        for path in [*ANONYMOUS_PAGES, f"/_auth/link/{secret}", "/_auth/link/bogus"]:
            response = anonymous.get(path)
            assert response.status_code in (200, 400, 404), (path, response.status_code)
            _check(response.text, lang, path)
    assert misses == set(), f"{lang}: not in the catalog: {sorted(misses)[:30]}"


# -- resolution and selector ----------------------------------------------------------------
def test_accept_language_then_default(app_ctx: AppContext) -> None:
    state = make_state(app_ctx, chat=ChatSettings(enabled=True, default_language="de"))
    with client_for(state) as anonymous:
        page = anonymous.get("/_auth/login", headers={"Accept-Language": "ja,en;q=0.5"})
        assert '<html lang="ja">' in page.text
        assert page.headers["content-language"] == "ja"
        page = anonymous.get("/_auth/login", headers={"Accept-Language": "zh-CN"})
        assert '<html lang="de">' in page.text


def test_anonymous_selector_sets_cookie(anonymous: TestClient) -> None:
    response = anonymous.post("/_auth/language", data={"language": "fr", "next": "/_auth/guide"})
    assert response.status_code == 303
    assert response.headers["location"] == "/_auth/guide"
    cookie = response.headers["set-cookie"]
    assert "lang=fr" in cookie
    assert "Path=/" in cookie
    assert "SameSite=lax" in cookie or "samesite=lax" in cookie.lower()
    assert "secure" in cookie.lower()
    assert '<html lang="fr">' in anonymous.get("/_auth/login").text


def test_selector_refuses_open_redirect_and_unknown_language(anonymous: TestClient) -> None:
    for target in ("https://evil.example/", "//evil.example/", "/\\evil"):
        response = anonymous.post("/_auth/language", data={"language": "de", "next": target})
        assert response.status_code == 303
        assert response.headers["location"] in ("/", "/_auth/account")
    assert anonymous.post("/_auth/language", data={"language": "xx"}).status_code == 400
    cross = anonymous.post("/_auth/language", data={"language": "de"},
                           headers={"Origin": "https://evil.example"})  # fmt: skip
    assert cross.status_code == 403


def test_user_preference_saved_with_csrf(client: TestClient, app_ctx: AppContext) -> None:
    refused = client.post("/_auth/language", data={"language": "ko", "csrf_token": "bad"})
    assert refused.status_code == 403
    csrf = csrf_of(client.get("/_auth/account").text)
    form = {"language": "ko", "csrf_token": csrf, "next": "/_auth/account"}
    response = client.post("/_auth/language", data=form)
    assert response.status_code == 303
    assert response.headers["location"] == "/_auth/account"
    assert ChatUserStore(app_ctx.paths).get("alice").language == "ko"  # type: ignore[union-attr]
    # The preference beats the cookie and Accept-Language.
    client.cookies.set("lang", "fr")
    page = client.get("/_auth/account", headers={"Accept-Language": "de"})
    assert '<html lang="ko">' in page.text
    # "" = automatic again.
    csrf = csrf_of(page.text)
    client.post("/_auth/language", data={"language": "", "csrf_token": csrf})
    assert ChatUserStore(app_ctx.paths).get("alice").language is None  # type: ignore[union-attr]


def test_selector_keeps_only_harmless_query(client: TestClient) -> None:
    page = client.get("/?q=hello&code=secret-code")
    field = re.search(r'name="next" value="([^"]*)"', page.text)
    assert field is not None
    assert field.group(1) == "/?q=hello"


def test_translated_page_escapes_user_data(app_ctx: AppContext) -> None:
    add_user(app_ctx, "mallory", first="<script>alert(1)</script>", last="")
    state = make_state(app_ctx, api=FakeApiFront())
    with client_for(state) as test_client:
        assert login(test_client, "mallory").status_code == 303
        for lang in ("fr", "ja", "ru"):
            test_client.cookies.set("lang", lang)
            page = test_client.get("/_auth/account").text
            assert "<script>alert(1)</script>" not in page
            assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


# -- guide --------------------------------------------------------------------------------------
def test_guide_fallback_per_page(monkeypatch: pytest.MonkeyPatch, tmp_path: object) -> None:
    files = guide.guide_files("fr")
    english = guide.guide_files("en")
    assert [p.name for p, _ in files] == [p.name for p, _ in english]
    assert all(lang == "en" for _, lang in english)
    for path, lang in files:
        assert (lang == "fr") == (path.parent.name == "fr")


@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
def test_guide_says_which_language_is_shown(anonymous: TestClient, lang: str) -> None:
    anonymous.cookies.set("lang", lang)
    page = anonymous.get("/_auth/guide").text
    shown, fallback = guide.guide_languages(lang)
    assert shown in page
    if lang != "en":
        assert not fallback, f"user guide not fully translated in {lang}"
