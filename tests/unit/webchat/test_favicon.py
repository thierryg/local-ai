"""Favicon of the chat site: /favicon.ico (asked by browsers whatever the page declares)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from tests.unit.webchat.chatkit import add_user, client_for, make_state


@pytest.fixture
def anonymous(app_ctx: AppContext) -> Iterator[TestClient]:
    add_user(app_ctx)
    with client_for(make_state(app_ctx)) as test_client:
        yield test_client


def test_favicon_without_login(anonymous: TestClient) -> None:
    response = anonymous.get("/favicon.ico", follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/x-icon"
    assert response.content[:4] == b"\x00\x00\x01\x00"  # ICO header
    for path in ("/_auth/static/favicon-32.png", "/_auth/static/apple-touch-icon.png"):
        assert anonymous.get(path).status_code == 200


def test_login_page_declares_the_icons(anonymous: TestClient) -> None:
    page = anonymous.get("/_auth/login").text
    assert 'href="/_auth/static/logo-icon.svg"' in page
    assert 'href="/favicon.ico"' in page
    assert 'rel="apple-touch-icon"' in page
