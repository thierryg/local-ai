"""Console language: selector (signed in with CSRF, anonymous cookie), resolution, storage."""

from __future__ import annotations

import json
import re

from fastapi.testclient import TestClient

from local_ai_infra.components.model import KIND_LABELS
from local_ai_infra.core.context import AppContext
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.component_updates_view import KIND_LABEL_MESSAGES
from local_ai_infra.webadmin.stores import AdminStore, admins_file
from tests.unit.webadmin.conftest import ADMIN, csrf_of, page_csrf


def test_anonymous_login_page_follows_cookie_and_accept_language(client: TestClient) -> None:
    page = client.get("/admin/login", headers={"Accept-Language": "de-CH, en;q=0.4"})
    assert '<html lang="de">' in page.text
    client.cookies.set("lang", "fr")
    page = client.get("/admin/login", headers={"Accept-Language": "de"})
    assert '<html lang="fr">' in page.text
    client.cookies.set("lang", "bogus")
    assert '<html lang="en">' in client.get("/admin/login").text


def test_default_language_setting(client: TestClient, web_state: WebState) -> None:
    web_state.settings = web_state.settings.model_copy(update={"default_language": "ja"})
    page = client.get("/admin/login", headers={"Accept-Language": "zh-CN"})
    assert '<html lang="ja">' in page.text


def test_anonymous_selector_sets_cookie_and_returns(client: TestClient) -> None:
    response = client.post(
        "/admin/language",
        data={"language": "es", "next": "/admin/login?next=/admin/models"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login?next=/admin/models"
    cookie = response.headers["set-cookie"].lower()
    assert "lang=es" in cookie
    assert "path=/" in cookie
    assert "samesite=lax" in cookie
    assert "secure" in cookie
    assert "httponly" not in cookie


def test_selector_refuses_open_redirect_unknown_language_and_cross_site(
    client: TestClient,
) -> None:
    for target in ("https://evil.example/admin/", "//evil.example/admin", "/other"):
        response = client.post("/admin/language", data={"language": "it", "next": target},
                               follow_redirects=False)  # fmt: skip
        assert response.headers["location"] == "/admin/"
    bad = client.post("/admin/language", data={"language": "xx"}, follow_redirects=False)
    assert bad.status_code == 400
    cross = client.post(
        "/admin/language", data={"language": "it"},
        headers={"Sec-Fetch-Site": "cross-site"}, follow_redirects=False,
    )  # fmt: skip
    assert cross.status_code == 403


def test_signed_in_selector_needs_csrf_and_saves_preference(
    admin_client: TestClient, app_ctx: AppContext
) -> None:
    refused = admin_client.post("/admin/language", data={"language": "nl"},
                                follow_redirects=False)  # fmt: skip
    assert refused.status_code == 403
    csrf = page_csrf(admin_client)
    response = admin_client.post(
        "/admin/language",
        data={"language": "nl", "csrf_token": csrf, "next": "/admin/models?q=qwen"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/models?q=qwen"
    assert AdminStore(app_ctx.paths).load()[ADMIN].language == "nl"
    admin_client.cookies.set("lang", "fr")  # the preference wins over the cookie
    page = admin_client.get("/admin/settings", headers={"Accept-Language": "de"})
    assert '<html lang="nl">' in page.text
    assert re.search(r'<option value="nl" lang="nl" selected>', page.text)
    csrf = csrf_of(page.text)
    admin_client.post("/admin/language", data={"language": "", "csrf_token": csrf})
    assert AdminStore(app_ctx.paths).load()[ADMIN].language is None


def test_admin_store_language_is_additive(app_ctx: AppContext, web_state: WebState) -> None:
    """Old admins.json files (no ``language``) load; unknown codes are ignored."""
    del web_state  # creates the admin account
    path = admins_file(app_ctx.paths)
    data = json.loads(path.read_text())
    assert all("language" not in a or a["language"] is None for a in data["admins"])
    data["admins"][0]["language"] = "klingon"
    path.write_text(json.dumps(data))
    assert AdminStore(app_ctx.paths).load()[ADMIN].language is None


def test_selector_next_drops_sensitive_query(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/models?q=qwen&token=secret")
    field = re.search(r'name="next" value="([^"]*)"', page.text)
    assert field is not None
    assert field.group(1) == "/admin/models?q=qwen"


def test_html_lang_and_switcher_on_every_full_page(admin_client: TestClient) -> None:
    admin_client.cookies.set("lang", "ko")
    page = admin_client.get("/admin/").text
    assert '<html lang="ko">' in page
    assert 'action="/admin/language"' in page
    assert 'id="lai-i18n"' in page


def test_component_kind_labels_are_marked() -> None:
    """``components.model.KIND_LABELS`` is translated through the N_ copies in the view."""
    assert set(KIND_LABELS.values()) == set(KIND_LABEL_MESSAGES)
