"""Global OS-updates regression banner in the console layout (never breaks a page)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.updates import status as updates_status


def _banner(**values: Any) -> Any:
    return lambda ctx: values


def test_banner_shown_with_link(admin_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        updates_status, "banner",
        _banner(level="CRITICAL", kind="error", message="OS updates failed <b>x</b>",
                href="/admin/updates/history/r1"),
    )  # fmt: skip
    page = admin_client.get("/admin/models").text
    assert 'role="alert"' in page
    assert "OS updates failed &lt;b&gt;x&lt;/b&gt;" in page
    assert 'href="/admin/updates/history/r1"' in page


def test_banner_translated_and_href_kept_local(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        updates_status, "banner",
        _banner(level="CRITICAL", kind="error", message="OS updates", href="https://evil.example/"),
    )  # fmt: skip
    admin_client.cookies.set("lang", "fr")
    page = admin_client.get("/admin/models").text
    assert "Mises à jour" in page.split('role="alert"')[1][:300]
    assert "evil.example" not in page


def test_banner_failure_does_not_break_pages(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(ctx: object) -> None:
        raise RuntimeError("state file unreadable")

    monkeypatch.setattr(updates_status, "banner", broken)
    response = admin_client.get("/admin/models")
    assert response.status_code == 200
    assert "state file unreadable" not in response.text
