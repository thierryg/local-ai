"""Models page: full sortable catalog with publisher flags, model updates with changelog."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.components.model import Candidate, Current, Status
from local_ai_infra.webadmin.app import WebState

from .conftest import page_csrf


class _Port:
    def __init__(self, statuses: list[Status]) -> None:
        self._statuses = statuses

    def statuses(self) -> list[Status]:
        return self._statuses


def _installed_id(client: TestClient) -> str:
    app: Any = client.app
    return str(app.state.web.services.models.installed()[0]["id"])


def test_catalog_is_sortable_with_flags(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/models").text
    assert 'id="catalog-table" data-sortable' in page
    assert 'data-sort="num"' in page
    assert 'class="flag"' in page
    assert "Publisher" in page
    partial = admin_client.get("/admin/partials/catalog", params={"q": "zzz-none"}).text
    assert "data-sortable" in partial
    assert "No catalog entry matches." in partial


def test_model_update_banner_and_changelog(admin_client: TestClient) -> None:
    model = _installed_id(admin_client)
    cand = Candidate(
        component=f"models:{model}",
        version="a" * 40,
        published="2026-12-01",
        changelog="* Faster tokenizer\n* Fixed <script>alert(1)</script>",
        changelog_url="https://huggingface.co/org/model/commits/main",
        files_changed=["model.gguf"],
    )
    status = Status(f"models:{model}", model, "models", "managed",
                    Current(f"models:{model}", "b" * 40), [cand])  # fmt: skip
    app: Any = admin_client.app
    previous = getattr(app.state, "components_port", None)
    app.state.components_port = _Port([status])
    try:
        page = admin_client.get("/admin/models").text
    finally:
        app.state.components_port = previous
    assert "1 model update available" in page
    assert "Update available" in page
    assert '<details class="model-update">' in page
    assert "Faster tokenizer" in page
    assert "<script>alert(1)</script>" not in page  # changelog rendered escaped
    assert "https://huggingface.co/org/model/commits/main" in page
    assert "aaaaaaaaaaaa" in page  # short revision


def test_no_update_hint(admin_client: TestClient) -> None:
    app: Any = admin_client.app
    previous = getattr(app.state, "components_port", None)
    app.state.components_port = _Port([])
    try:
        page = admin_client.get("/admin/models").text
    finally:
        app.state.components_port = previous
    assert "No model update known." in page


def test_refresh_also_checks_the_installed_models(
    admin_client: TestClient, web_state: WebState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Refresh catalog" = catalog facts, then the update check of the installed models."""
    from local_ai_infra.components import updates  # noqa: PLC0415

    model = _installed_id(admin_client)
    status = Status(f"models:{model}", model, "models", "managed", Current(f"models:{model}", "b"))
    calls: list[list[str]] = []

    def fake_check(ctx: Any, *, force: bool = False, ids: Any = None, **_: Any) -> dict:
        calls.append(list(ids or []))
        return {f"models:{model}": status}

    monkeypatch.setattr(updates, "check", fake_check)
    app: Any = admin_client.app
    previous = getattr(app.state, "components_port", None)
    app.state.components_port = _Port([status])
    try:
        csrf = page_csrf(admin_client, "/admin/models")
        response = admin_client.post(
            "/admin/models/refresh",
            data={"csrf_token": csrf, "confirmed": "1"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        job_id = response.headers["location"].rsplit("/", 1)[-1]
        job = web_state.jobs.wait(job_id, timeout=10)
        assert job is not None
        assert job.to_dict()["status"] == "succeeded"
    finally:
        app.state.components_port = previous
    assert calls == [[f"models:{model}"]]
