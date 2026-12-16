"""Every page renders (with demo/fake services) for an authenticated admin, in every UI
language: ``<html lang>`` is set, and no message is missing from the language's catalog."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.i18n import AVAILABLE_LANGUAGES, catalog
from local_ai_infra.webadmin.guide_view import SECTIONS
from local_ai_infra.webchat.users import ChatUserStore

PAGES = [
    "/admin/",
    "/admin/partials/dashboard",
    "/admin/inventory",
    "/admin/partials/live",
    "/admin/partials/shell",
    "/admin/notifications",
    "/admin/models",
    "/admin/partials/catalog?q=qwen",
    "/admin/runtimes",
    "/admin/runtimes/llama.cpp/logs",
    "/admin/runtimes/llama.cpp/config",
    "/admin/gpu",
    "/admin/usage",
    "/admin/clients",
    "/admin/clients/claude-code",
    "/admin/clients/chatgpt",
    "/admin/security",
    "/admin/jobs",
    "/admin/system",
    "/admin/system/logs/install-20261215T090000Z.log",
    "/admin/certificates",
    "/admin/settings",
    "/admin/sso",
    "/admin/chat-users",
    "/admin/chat-users/alice",
    "/admin/chat-groups",
    "/admin/credentials",
    "/admin/smtp",
    "/admin/updates",
    "/admin/components",
    "/admin/guide",
    *[f"/admin/guide/{name}" for name, _ in SECTIONS],
    # AI console (webadmin/ai; detailed tests in test_ai_pages.py)
    "/admin/ai/overview",
    "/admin/ai/partials/overview",
    "/admin/ai/runtimes",
    "/admin/ai/runtimes/llama.cpp",
    "/admin/ai/presets",
    "/admin/ai/presets?model=qwen3-8b-gguf",
    "/admin/ai/adapters",
    "/admin/ai/routing",
    "/admin/ai/playground",
    "/admin/ai/benchmarks",
    "/admin/ai/planner",
    "/admin/ai/hardware",
    "/admin/ai/partials/gpus",
    "/admin/ai/history",
]
ANONYMOUS = ["/admin/login"]
NOT_PAGES = re.compile(
    r"^/admin/(api/|healthz|static|inventory/download|security/sbom/|clients/\{name\}/files/"
    r"|ai/config/export|time)"
)
"""GET routes that are not HTML pages (downloads, JSON), or covered by other tests (pages
that need a running job or a stored entity: jobs/{id}, ai/history/{v}, ai/benchmarks/{id},
partials/inventory-job/{id}, login/mfa, updates/history/{id},
updates/changelog: needs a pending package; components/review: needs a
candidate; see test_updates_view.py and test_component_updates.py)."""
COVERED_ELSEWHERE = {
    "/", "/admin", "/admin/jobs/{job_id}", "/admin/ai/history/{version}",
    "/admin/ai/benchmarks/{run_id}", "/admin/partials/inventory-job/{job_id}",
    "/admin/login/mfa", "/admin/updates/history/{run_id}",
    "/admin/updates/changelog", "/admin/components/review",
}  # fmt: skip
HTML_LANG = re.compile(r'<html lang="([^"]+)"')


@pytest.fixture
def chat_user(app_ctx: AppContext) -> None:
    with app_ctx.transaction("test-chat-user") as tx:
        ChatUserStore(app_ctx.paths).create(
            tx, "alice", None, email="alice@example.org", first_name="Alice",
            last_name="Liddell", actor="admin",
        )  # fmt: skip


@pytest.fixture
def misses() -> Iterator[set[str]]:
    catalog.MISSES = set()
    try:
        yield catalog.MISSES
    finally:
        catalog.MISSES = None


@pytest.mark.usefixtures("chat_user")
@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
def test_every_page_renders_in_every_language(
    admin_client: TestClient, lang: str, misses: set[str]
) -> None:
    admin_client.cookies.set("lang", lang)
    for path in PAGES:
        response = admin_client.get(path)
        assert response.status_code == 200, (path, response.text[:2000])
        assert "text/html" in response.headers["content-type"]
        assert response.headers["content-language"] == lang
        found = HTML_LANG.search(response.text)
        if found:  # full pages (htmx partials have no <html>)
            assert found.group(1) == lang, path
    assert not misses, f"{lang}: not in the catalog: {sorted(misses)[:30]}"


@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
def test_anonymous_pages_in_every_language(client: TestClient, lang: str, misses: set[str]) -> None:
    client.cookies.set("lang", lang)
    for path in ANONYMOUS:
        response = client.get(path)
        assert response.status_code == 200
        assert f'<html lang="{lang}">' in response.text
    assert not misses, f"{lang}: not in the catalog: {sorted(misses)[:30]}"


def test_every_get_page_is_listed(admin_client: TestClient) -> None:
    """A new console page must be added to PAGES (rendered in every language)."""
    listed = {p.split("?")[0] for p in [*PAGES, *ANONYMOUS]}
    app = admin_client.app
    missing = []
    for route in app.routes:  # type: ignore[attr-defined]
        path = getattr(route, "path", "")
        if "GET" not in (getattr(route, "methods", None) or set()):
            continue
        if NOT_PAGES.match(path) or path in COVERED_ELSEWHERE or path in listed:
            continue
        if "{" in path and any(re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", path), p)
                               for p in listed):  # fmt: skip
            continue
        missing.append(path)
    assert not missing, missing
