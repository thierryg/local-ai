"""Admin guide pages: packaged Markdown, admin session, allow-listed sections."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from local_ai_infra.webadmin import guide_view, ui
from local_ai_infra.webadmin.app import NAV, TEMPLATES_DIR, Principal, WebState, create_app
from tests.unit.webadmin.conftest import login


def _standalone_render() -> Any:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters.update(ui.FILTERS)

    def render(request: Request, name: str, p: Principal | None, /, **context: Any) -> Response:
        base = {"user": p.user if p else None, "nav": NAV, "flashes": [],
                "csrf": p.session.csrf if p and p.session else ""}  # fmt: skip
        return templates.TemplateResponse(request, name, {**base, **context})

    return render


def _has_guide(app: FastAPI) -> bool:
    return any(getattr(route, "path", "") == "/admin/guide" for route in app.routes)


@pytest.fixture
def guide_client(web_state: WebState) -> Iterator[TestClient]:
    app = create_app(web_state)
    if not _has_guide(app):  # app.py wiring not present: register the module directly
        guide_view.register(app, web_state, render=_standalone_render())
    with TestClient(app, base_url="https://testserver") as client:
        yield client


def test_login_required(guide_client: TestClient) -> None:
    for path in ("/admin/guide", "/admin/guide/getting-started"):
        response = guide_client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/admin/login")


def test_index_lists_every_section(guide_client: TestClient) -> None:
    assert login(guide_client).status_code == 303
    page = guide_client.get("/admin/guide")
    assert page.status_code == 200
    for name, title in guide_view.SECTIONS:
        assert f'href="/admin/guide/{name}"' in page.text
        assert title in page.text


@pytest.mark.parametrize("name", [name for name, _ in guide_view.SECTIONS])
def test_every_section_renders(guide_client: TestClient, name: str) -> None:
    assert (guide_view.GUIDE_DIR / f"{name}.md").is_file()
    login(guide_client)
    page = guide_client.get(f"/admin/guide/{name}")
    assert page.status_code == 200
    assert "<h1 id=" in page.text
    assert "<script>" not in page.text.split("</head>", 1)[1].replace(
        '<script src="/admin/static/', ""
    )


@pytest.mark.parametrize(
    "path",
    [
        "/admin/guide/unknown",
        "/admin/guide/..%2Fapp.py",
        "/admin/guide/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
        "/admin/guide/getting-started.md",
        "/admin/guide/GETTING-STARTED",
        "/admin/guide/.%2e",
    ],
)
def test_unknown_and_traversal_paths_404(guide_client: TestClient, path: str) -> None:
    login(guide_client)
    assert guide_client.get(path).status_code == 404


def test_section_files_match_the_allow_list() -> None:
    shipped = {p.stem for p in guide_view.GUIDE_DIR.glob("*.md")}
    assert shipped == {name for name, _ in guide_view.SECTIONS}


def test_guide_links_stay_inside_the_console() -> None:
    for name, _ in guide_view.SECTIONS:
        html = guide_view.load_section(name)["html"]
        assert 'href="javascript' not in html
        assert "<script" not in html
