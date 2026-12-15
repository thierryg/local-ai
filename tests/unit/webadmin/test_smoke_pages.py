"""Every page renders (with demo/fake services) for an authenticated admin."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

PAGES = [
    "/admin/",
    "/admin/partials/dashboard",
    "/admin/inventory",
    "/admin/partials/live",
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
    "/admin/jobs",
    "/admin/system",
    "/admin/system/logs/install-20261215T090000Z.log",
    "/admin/settings",
]


@pytest.mark.parametrize("path", PAGES)
def test_page_renders(admin_client: TestClient, path: str) -> None:
    response = admin_client.get(path)
    assert response.status_code == 200, response.text[:2000]
    assert "text/html" in response.headers["content-type"]
