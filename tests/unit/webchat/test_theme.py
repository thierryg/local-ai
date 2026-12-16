"""Color theme of the web chat: switcher (no script), cookie, account storage, <html> tag."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.webadmin import theme
from local_ai_infra.webchat.app import ChatState
from local_ai_infra.webchat.users import ChatUserStore
from tests.unit.webchat.chatkit import NAVIGATE, add_user, client_for, login, make_state, page_csrf


@pytest.fixture
def state(app_ctx: AppContext) -> ChatState:
    add_user(app_ctx)
    return make_state(app_ctx)


@pytest.fixture
def anonymous(state: ChatState) -> Iterator[TestClient]:
    with client_for(state) as test_client:
        yield test_client


def html_tag(text: str) -> str:
    match = re.search(r"<html [^>]*>", text)
    assert match, "no <html> tag"
    return match.group(0)


@pytest.mark.parametrize("choice", ["light", "dark", "system"])
def test_login_page_renders_the_chosen_theme(anonymous: TestClient, choice: str) -> None:
    response = anonymous.post(
        "/_auth/theme", data={"theme": choice, "next": "/_auth/login"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/_auth/login"
    page = anonymous.get("/_auth/login", headers=NAVIGATE)
    tag = html_tag(page.text)
    if choice == "system":
        assert "data-theme" not in tag
    else:
        assert f'data-theme="{choice}"' in tag
    assert re.findall(r'value="(\w+)" title="[^"]*" aria-pressed="true"', page.text) == [choice]
    # Logo top left and the tagline on the login card.
    assert 'src="/_auth/static/logo-icon.svg"' in page.text
    assert "Local AI, made simple." in page.text


def test_switcher_refuses_unknown_theme_and_cross_site(anonymous: TestClient) -> None:
    assert anonymous.post("/_auth/theme", data={"theme": "neon"}).status_code == 400
    cross = anonymous.post("/_auth/theme", data={"theme": "dark"},
                           headers={"Origin": "https://evil.example"})  # fmt: skip
    assert cross.status_code == 403


def test_signed_in_preference_saved_with_csrf(state: ChatState, app_ctx: AppContext) -> None:
    with client_for(state) as client:
        login(client)
        refused = client.post("/_auth/theme", data={"theme": "dark", "csrf_token": "bad"})
        assert refused.status_code == 403
        csrf = page_csrf(client)
        response = client.post(
            "/_auth/theme", data={"theme": "dark", "csrf_token": csrf, "next": "/"}
        )
        assert response.status_code == 303
        assert ChatUserStore(app_ctx.paths).get("alice").theme == "dark"  # type: ignore[union-attr]
        client.cookies.set(theme.COOKIE, "light")  # the account wins over the cookie
        assert 'data-theme="dark"' in html_tag(client.get("/").text)
        client.post("/_auth/theme", data={"theme": "system", "csrf_token": csrf})
        assert ChatUserStore(app_ctx.paths).get("alice").theme is None  # type: ignore[union-attr]


def test_chat_home_has_logo_and_tagline(state: ChatState) -> None:
    with client_for(state) as client:
        login(client)
        page = client.get("/").text
    assert 'class="lai-brand brand" href="/"' in page
    assert 'id="empty"' in page
    assert "Local AI, made simple." in page
    assert 'rel="icon" type="image/svg+xml" href="/_auth/static/logo-icon.svg"' in page
