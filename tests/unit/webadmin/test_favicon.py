"""Favicon of the console: /favicon.ico (asked by browsers whatever the page declares)."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_favicon_without_login(client: TestClient) -> None:
    response = client.get("/favicon.ico", follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/x-icon"
    assert response.content[:4] == b"\x00\x00\x01\x00"  # ICO header
    for path in ("/admin/static/img/favicon-32.png", "/admin/static/img/apple-touch-icon.png"):
        assert client.get(path).status_code == 200


def test_pages_declare_the_icons(client: TestClient) -> None:
    page = client.get("/admin/login").text
    assert 'href="/admin/static/img/logo-icon.svg"' in page
    assert 'href="/favicon.ico"' in page
    assert 'rel="apple-touch-icon"' in page
