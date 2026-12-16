"""Color theme of the console: resolution, switcher (no script), cookie, account storage."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.webadmin import theme
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.stores import AdminStore, admins_file
from tests.unit.webadmin.conftest import ADMIN, page_csrf

HTML_RE = re.compile(r"<html [^>]*>")


def html_tag(text: str) -> str:
    match = HTML_RE.search(text)
    assert match, "no <html> tag"
    return match.group(0)


@pytest.mark.parametrize(
    ("preference", "cookie", "expected"),
    [
        (None, None, "system"),
        (None, "dark", "dark"),
        (None, "light", "light"),
        (None, "system", "system"),
        (None, "bogus", "system"),
        ("light", "dark", "light"),  # the account wins over the cookie
        ("system", "dark", "dark"),  # a stored "system" is no preference
        ("bogus", None, "system"),
    ],
)
def test_resolution_order(preference: str | None, cookie: str | None, expected: str) -> None:
    cookies = {} if cookie is None else {theme.COOKIE: cookie}
    assert theme.resolve(preference, cookies) == expected


def test_stored_values() -> None:
    assert theme.stored("dark") == "dark"
    assert theme.stored("system") is None
    assert theme.stored("") is None
    assert theme.stored(None) is None
    assert theme.stored(["dark"]) is None


@pytest.mark.parametrize(("cookie", "attribute"), [("dark", ' data-theme="dark"'),
                                                   ("light", ' data-theme="light"'),
                                                   ("system", ""), ("x<y", "")])  # fmt: skip
def test_login_page_renders_the_cookie_theme(
    client: TestClient, cookie: str, attribute: str
) -> None:
    client.cookies.set(theme.COOKIE, cookie)
    page = client.get("/admin/login")
    assert html_tag(page.text) == f'<html lang="en"{attribute}>'
    pressed = re.findall(r'value="(\w+)" title="[^"]*" aria-pressed="true"', page.text)
    assert pressed == [cookie if attribute else "system"]


def test_anonymous_switcher_sets_cookie_and_returns(client: TestClient) -> None:
    response = client.post(
        "/admin/theme", data={"theme": "dark", "next": "/admin/login"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("theme=dark;")
    assert "SameSite=lax" in cookie
    assert "Max-Age=31536000" in cookie
    assert "Path=/" in cookie
    assert 'data-theme="dark"' in html_tag(client.get("/admin/login").text)
    response = client.post("/admin/theme", data={"theme": "system"}, follow_redirects=False)
    assert 'theme="";' in response.headers["set-cookie"]  # removed: back to the system


def test_switcher_refuses_unknown_theme_open_redirect_and_cross_site(client: TestClient) -> None:
    assert client.post("/admin/theme", data={"theme": "neon"}).status_code == 400
    response = client.post(
        "/admin/theme", data={"theme": "dark", "next": "https://evil.example/"},
        follow_redirects=False,
    )  # fmt: skip
    assert response.headers["location"] == "/admin/"
    cross = client.post("/admin/theme", data={"theme": "dark"},
                        headers={"Origin": "https://evil.example"})  # fmt: skip
    assert cross.status_code == 403


def test_signed_in_switcher_needs_csrf_and_saves_preference(
    admin_client: TestClient, app_ctx: AppContext, web_state: WebState
) -> None:
    refused = admin_client.post("/admin/theme", data={"theme": "light", "csrf_token": "bad"})
    assert refused.status_code == 403
    csrf = page_csrf(admin_client)
    response = admin_client.post(
        "/admin/theme", data={"theme": "light", "csrf_token": csrf, "next": "/admin/settings"},
        follow_redirects=False,
    )  # fmt: skip
    assert response.status_code == 303
    assert AdminStore(app_ctx.paths).load()[ADMIN].theme == "light"
    # The account preference wins over a cookie (another browser of the same admin).
    admin_client.cookies.set(theme.COOKIE, "dark")
    page = admin_client.get("/admin/settings")
    assert 'data-theme="light"' in html_tag(page.text)
    admin_client.post("/admin/theme", data={"theme": "system", "csrf_token": csrf})
    assert AdminStore(app_ctx.paths).load()[ADMIN].theme is None
    admin_client.cookies.delete(theme.COOKIE)
    assert "data-theme" not in html_tag(admin_client.get("/admin/settings").text)


def test_admin_store_theme_is_additive_and_kept(app_ctx: AppContext, web_state: WebState) -> None:
    store = AdminStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        store.set_theme(tx, ADMIN, "dark")
        store.set_password(tx, ADMIN, "another long passphrase 42")
    assert store.load()[ADMIN].theme == "dark"
    data = json.loads(admins_file(app_ctx.paths).read_text())
    data["admins"][0]["theme"] = "neon"  # hand-edited file: ignored, not an error
    admins_file(app_ctx.paths).write_text(json.dumps(data))
    assert store.load()[ADMIN].theme is None


def test_switcher_on_full_pages_without_script(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/").text
    assert 'action="/admin/theme"' in page
    assert len(re.findall(r'name="theme" value="(system|light|dark)"', page)) == 3
    assert "data-theme-toggle" not in page
