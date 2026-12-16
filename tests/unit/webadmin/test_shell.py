"""Web-OS shell of the console: notification shade, status bar, notifications page."""

from __future__ import annotations

import re
from types import SimpleNamespace

from fastapi.testclient import TestClient

from local_ai_infra.webadmin import shell

NOW = 1_800_000_000.0
ALERTS = [
    {"severity": "warning", "summary": "Disk 91% full"},
    {"severity": "critical", "summary": "GPU 0 at 95 C"},
    {"severity": "warning", "summary": "Disk 91% full"},
]
GPUS = [{"util": 50, "mem_used": 2, "mem_total": 8}, {"util": 100, "mem_used": 6, "mem_total": 8}]


def test_notices_are_ordered_most_urgent_first_and_deduplicated() -> None:
    notices = shell.admin_notices(
        snapshot={
            "alerts": [
                {"severity": "warning", "summary": "Disk 91% full"},
                {"severity": "critical", "summary": "GPU 0 at 95 C"},
                {"severity": "warning", "summary": "Disk 91% full"},
            ]
        },
        security={"alert_texts": ["2 known exploited vulnerabilities"]},
        banners=[None, {"kind": "error", "message": "Certificate expired", "href": "/x"}],
        pending={"total": 3, "security": 1},
        jobs=[
            {"id": "a", "title": "Pull model", "status": "succeeded", "finished": NOW - 60},
            {"id": "b", "title": "Upgrade", "status": "failed", "finished": NOW - 30},
            {"id": "c", "title": "Old", "status": "failed", "finished": NOW - 3 * 86400},
            {"id": "d", "title": "Running", "status": "running", "finished": None},
        ],
        now=NOW,
    )
    levels = [n.level for n in notices]
    assert levels == sorted(levels, key=shell.LEVELS.index)
    texts = [n.text for n in notices]
    assert texts.count("Disk 91% full") == 1
    assert "Job failed: Upgrade" in texts
    assert "Job finished: Pull model" in texts
    assert not any("Old" in t or "Running" in t for t in texts)  # outside the window / running
    assert "3 package updates are pending. 1 of them is a security update." in texts
    assert {n.href for n in notices} >= {"/admin/", "/admin/security", "/admin/jobs/b", "/x"}
    assert len({n.id for n in notices}) == len(notices)
    assert all(re.fullmatch(r"[0-9a-f]{16}", n.id) for n in notices)


def test_notice_ids_are_stable() -> None:
    first = shell.admin_notices(pending={"total": 1, "security": 0}, now=NOW)
    again = shell.admin_notices(pending={"total": 1, "security": 0}, now=NOW + 99)
    assert [n.id for n in first] == [n.id for n in again]
    assert first[0].level == "info"
    assert shell.admin_notices(now=NOW) == []


def test_runtime_dot_and_gpu_summary() -> None:
    def runtime(**kw: object) -> SimpleNamespace:
        return SimpleNamespace(**{"available": True, "state": "inactive", "healthy": None, **kw})

    assert shell.runtime_dot(runtime(state="active", healthy=True)) == "ok"
    assert shell.runtime_dot(runtime(state="active", healthy=False)) == "warn"
    assert shell.runtime_dot(runtime(state="failed")) == "crit"
    assert shell.runtime_dot(runtime(state="activating")) == "run"
    assert shell.runtime_dot(runtime()) == "off"
    assert shell.runtime_dot(runtime(available=False)) == "unknown"
    assert shell.gpu_summary({"gpus": []}) is None
    row = {"name": "llama.cpp", "available": True, "state": "active", "healthy": True,
           "served_model": "qwen3-8b"}  # fmt: skip
    assert shell.runtime_dot(row) == "ok"  # runtime rows may be dicts
    assert shell.served_model([runtime(), row]) == "qwen3-8b"
    assert shell.served_model([runtime(served_model="x")]) is None  # not active
    summary = shell.gpu_summary(
        {
            "gpus": [
                {"util": 50, "mem_used": 2, "mem_total": 8},
                {"util": 100, "mem_used": 6, "mem_total": 8},
            ]
        }
    )
    assert summary == {"count": 2, "util": 75.0, "vram_percent": 50.0}


def test_shell_endpoints_require_a_session(client: TestClient) -> None:
    for path in ("/admin/partials/shell", "/admin/notifications"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code in (302, 303, 401), path
        assert "lai-live-status" not in response.text


def test_shell_fragment(admin_client: TestClient) -> None:
    response = admin_client.get("/admin/partials/shell")
    assert response.status_code == 200
    text = response.text
    for element in ("lai-live-count", "lai-live-status", "lai-live-notices"):
        assert f'id="{element}"' in text
    assert "<script" not in text
    assert "<html" not in text  # a fragment, not a page


def test_full_page_has_shade_status_bar_and_toasts(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/").text
    assert 'class="lai-shell"' in page
    assert 'data-shell-url="/admin/partials/shell"' in page
    assert 'src="/admin/static/js/lai-shell.js"' in page
    # Bell: a real link (no-script fallback) that also toggles the shade.
    bell = r'<a class="lai-iconbtn lai-bell" href="/admin/notifications" data-shade-toggle'
    assert re.search(bell + r' aria-controls="lai-shade" aria-expanded="false">', page)
    assert 'id="lai-shade" class="lai-shade" role="dialog"' in page
    assert 'id="lai-toasts" class="lai-toasts" role="status" aria-live="polite"' in page
    assert '<footer class="lai-statusbar"' in page
    assert 'data-drawer-toggle aria-controls="sidenav"' in page
    assert 'id="sidenav" data-drawer' in page
    # Quick settings live in the shade: theme and language forms keep working without script.
    assert 'action="/admin/theme"' in page
    assert 'id="lang-select-shade"' in page
    assert " style=" not in page


def test_notifications_page(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/notifications")
    assert page.status_code == 200
    assert "lai-notices-page" in page.text
    assert 'id="lang-select-page"' in page.text


def test_login_page_status_bar_shows_only_clock_and_connection(client: TestClient) -> None:
    page = client.get("/admin/login").text
    footer = page[page.index('<footer class="lai-statusbar"') :]
    footer = footer[: footer.index("</footer>")]
    assert "data-clock" in footer
    assert "data-connection" in footer
    assert "lai-live-status" not in footer
    assert "data-shell-url" not in page
    assert "lai-shade" not in page
