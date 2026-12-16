"""Console page and JSON API of the OS updates: auth, CSRF, bridge requests, audit."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.updates import bridge, store
from local_ai_infra.webadmin.app import WebState
from tests.unit.webadmin.conftest import audit_lines, page_csrf

OS_RELEASE = (
    'ID=debian\nVERSION_ID="13"\nVERSION_CODENAME=trixie\nPRETTY_NAME="Debian GNU/Linux 13"\n'
)
PENDING = {
    "refreshed": "2026-12-15T02:00:00Z",
    "total": 2,
    "security": 2,
    "held": 1,
    "security_held": 1,
    "packages": [
        {
            "name": "libc6",
            "installed": "2.41-12+deb13u5",
            "candidate": "2.41-12+deb13u6",
            "arch": "amd64",
            "repository": "stable-security",
            "security": True,
            "advisories": ["DSA-6000-1"],
            "held": False,
            "hold_reason": "",
            "reboot_hint": "glibc",
            "advisory_links": [
                {
                    "id": "DSA-6000-1",
                    "url": "https://security-tracker.debian.org/tracker/DSA-6000-1",
                }
            ],
        },
        {
            "name": "nvidia-driver",
            "installed": "580.1",
            "candidate": "580.2",
            "arch": "amd64",
            "repository": "stable-security",
            "security": True,
            "advisories": [],
            "held": True,
            "hold_reason": "GPU stack <b>",
            "reboot_hint": "GPU driver",
            "advisory_links": [],
        },
    ],
}


@pytest.fixture
def updates_client(
    admin_client: TestClient, web_state: WebState, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    ctx = web_state.ctx
    etc = ctx.paths.host("/etc")
    etc.mkdir(parents=True, exist_ok=True)
    (etc / "os-release").write_text(OS_RELEASE)
    store.write_json(store.pending_file(ctx.paths), PENDING)
    started: list[str] = []

    def start(self: bridge.UpdateRequests, unit: str) -> None:
        """Stands for the root unit: process the request in-process."""
        started.append(unit)
        if unit == bridge.CONFIG_UNIT:
            bridge.apply_request(self.ctx)
        else:
            options = bridge.consume_run_request(self.ctx)
            assert options is not None
            bridge._result(self.ctx, options.request_id or "", {"ok": True, "scope": options.scope})

    monkeypatch.setattr(bridge.UpdateRequests, "start", start)
    admin_client.started = started  # type: ignore[attr-defined]
    return admin_client


def test_requires_login(client: TestClient) -> None:
    assert client.get("/admin/updates", follow_redirects=False).status_code in (303, 401)
    assert client.get("/admin/api/updates").status_code == 401
    assert client.post("/admin/api/updates/refresh", json={"confirm": True}).status_code in (
        401,
        403,
    )


def test_page_lists_pending_escaped(updates_client: TestClient) -> None:
    page = updates_client.get("/admin/updates")
    assert page.status_code == 200
    html = page.text
    assert "libc6" in html
    assert "2.41-12+deb13u6" in html
    assert "https://security-tracker.debian.org/tracker/DSA-6000-1" in html
    assert "GPU stack &lt;b&gt;" in html
    assert "GPU stack <b>" not in html
    assert 'href="/admin/updates"' in html  # navigation entry


def test_csrf_required(updates_client: TestClient) -> None:
    response = updates_client.post(
        "/admin/updates/run", data={"action": "all", "confirmed": "1"}, follow_redirects=False
    )
    assert response.status_code == 403
    api = updates_client.post("/admin/api/updates/run", json={"confirm": True, "scope": "all"})
    assert api.status_code == 403


def test_update_selected(updates_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(updates_client, "/admin/updates")
    confirm = updates_client.post(
        "/admin/updates/run", data={"csrf_token": csrf, "action": "selected", "package": "libc6"}
    )
    assert confirm.status_code == 200
    assert "libc6" in confirm.text
    response = updates_client.post(
        "/admin/updates/run",
        follow_redirects=False,
        data={"csrf_token": csrf, "action": "selected", "packages": "libc6", "confirmed": "1"},
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/jobs/")
    assert updates_client.started == [bridge.UPDATE_UNIT]  # type: ignore[attr-defined]
    entry = next(e for e in audit_lines(web_state) if e["action"] == "updates.run")
    assert entry["result"] == "submitted"
    assert entry["details"]["packages"] == ["libc6"]


def test_package_not_in_list_refused(updates_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(updates_client, "/admin/updates")
    response = updates_client.post(
        "/admin/updates/run",
        follow_redirects=False,
        data={
            "csrf_token": csrf,
            "action": "selected",
            "packages": "openssh-server",
            "confirmed": "1",
        },
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/updates"
    assert updates_client.started == []  # type: ignore[attr-defined]
    assert any(
        e["action"] == "updates.run" and e["result"] == "failed" for e in audit_lines(web_state)
    )
    api = updates_client.post(
        "/admin/api/updates/run",
        headers={"X-CSRF-Token": csrf},
        json={"confirm": True, "scope": "packages", "packages": ["openssh-server"]},
    )
    assert api.status_code == 400
    assert "not in the pending" in api.json()["error"]


def test_held_needs_checkbox(updates_client: TestClient) -> None:
    csrf = page_csrf(updates_client, "/admin/updates")
    base = {"csrf_token": csrf, "packages": "nvidia-driver", "confirmed": "1"}
    plain = updates_client.post(
        "/admin/updates/run", data={**base, "action": "selected"}, follow_redirects=False
    )
    assert plain.headers["location"] == "/admin/updates"  # refused: held, no allow_held
    unchecked = updates_client.post(
        "/admin/updates/run", data={**base, "action": "held"}, follow_redirects=False
    )
    assert unchecked.headers["location"] == "/admin/updates"
    assert updates_client.started == []  # type: ignore[attr-defined]
    ok = updates_client.post(
        "/admin/updates/run",
        data={**base, "action": "held", "confirm_held": "1"},
        follow_redirects=False,
    )
    assert ok.headers["location"].startswith("/admin/jobs/")
    assert updates_client.started == [bridge.UPDATE_UNIT]  # type: ignore[attr-defined]


def test_api_security_and_held(updates_client: TestClient) -> None:
    csrf = page_csrf(updates_client, "/admin/updates")
    headers = {"X-CSRF-Token": csrf}
    assert (
        updates_client.post(
            "/admin/api/updates/run", headers=headers, json={"scope": "all"}
        ).status_code
        == 400
    )
    held = updates_client.post(
        "/admin/api/updates/run",
        headers=headers,
        json={"confirm": True, "scope": "packages", "packages": ["nvidia-driver"]},
    )
    assert held.status_code == 400
    assert "confirmation" in held.json()["error"]
    ok = updates_client.post(
        "/admin/api/updates/run", headers=headers, json={"confirm": True, "scope": "security"}
    )
    assert ok.status_code == 200
    assert ok.json()["job"]


def test_settings_via_bridge(
    updates_client: TestClient, web_state: WebState, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[dict[str, object]] = []
    monkeypatch.setattr(
        bridge,
        "configure",
        lambda _ctx, settings, log: received.append(settings.model_dump()) or {"ok": True},
    )
    csrf = page_csrf(updates_client, "/admin/updates")
    response = updates_client.post(
        "/admin/updates/settings",
        follow_redirects=False,
        data={
            "csrf_token": csrf,
            "mode": "all",
            "schedule": "04:15",
            "hold": "pg*\nredis*",
            "reboot": "never",
            "notify": "always",
            "hold_gpu_stack": "1",
        },
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/admin/jobs/")
    assert received
    assert received[0]["mode"] == "all"
    assert received[0]["hold"] == ("pg*", "redis*")
    assert received[0]["hold_kernel"] is False
    assert received[0]["notify"] == "always"
    assert any(e["action"] == "updates.configure" for e in audit_lines(web_state))
    bad = updates_client.post(
        "/admin/updates/settings", follow_redirects=False, data={"csrf_token": csrf, "mode": "yolo"}
    )
    assert bad.headers["location"] == "/admin/updates"


def test_refresh_and_changelog(
    updates_client: TestClient, web_state: WebState, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        bridge, "refresh", lambda _ctx, log: calls.append("refresh") or {"ok": True}
    )

    def fake_changelog(ctx: object, name: str, log: object) -> dict[str, object]:
        calls.append(name)
        store.write_json(
            bridge.changelog_file(web_state.ctx, name),
            {
                "package": name,
                "text": "<script>alert(1)</script>",
                "fetched": "now",
                "cves": ["CVE-2026-1"],
            },
        )
        return {"ok": True}

    monkeypatch.setattr(bridge, "changelog", fake_changelog)
    csrf = page_csrf(updates_client, "/admin/updates")
    updates_client.post("/admin/updates/refresh", data={"csrf_token": csrf})
    updates_client.post("/admin/updates/changelog", data={"csrf_token": csrf, "package": "libc6"})
    assert calls == ["refresh", "libc6"]
    page = updates_client.get("/admin/updates/changelog", params={"package": "libc6"})
    assert page.status_code == 200
    assert "&lt;script&gt;" in page.text
    assert "<script>alert" not in page.text
    assert (
        updates_client.get("/admin/updates/changelog", params={"package": "bash"}).status_code
        == 404
    )
    api = updates_client.get("/admin/api/updates/changelog/libc6")
    assert api.json()["cves"] == ["CVE-2026-1"]
    assert updates_client.get("/admin/api/updates/changelog/bash").status_code == 404


def test_reboot_confirmation(updates_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    forced: list[bool] = []
    monkeypatch.setattr(
        bridge, "reboot", lambda _ctx, actor, force, log: forced.append(force) or {"ok": True}
    )
    csrf = page_csrf(updates_client, "/admin/updates")
    confirm = updates_client.post("/admin/updates/reboot", data={"csrf_token": csrf})
    assert confirm.status_code == 200
    assert forced == []
    updates_client.post(
        "/admin/updates/reboot", data={"csrf_token": csrf, "confirmed": "1", "force": "1"}
    )
    assert forced == [True]


def test_api_reads(updates_client: TestClient, web_state: WebState) -> None:
    data = updates_client.get("/admin/api/updates").json()
    assert data["pending"]["total"] == 2
    assert data["info"]["mechanism"] == "unattended-upgrades"
    assert updates_client.get("/admin/api/updates/pending").json()["packages"][0]["name"] == "libc6"
    report = {
        "id": "20261215T030000Z-abcdef",
        "result": "failed",
        "started": "x",
        "packages": {},
        "errors": ["post-check regression: api"],
        "reboot": {},
        "native": [],
    }
    store.save_report(web_state.ctx.paths, report)
    store.save_state(
        web_state.ctx.paths, {"alert": {"id": report["id"], "at": "x", "message": "boom"}}
    )
    assert updates_client.get("/admin/api/updates/history").json()["runs"][0]["id"] == report["id"]
    assert (
        updates_client.get(f"/admin/api/updates/history/{report['id']}").json()["result"]
        == "failed"
    )
    assert updates_client.get("/admin/api/updates/history/../../etc").status_code == 404
    page = updates_client.get(f"/admin/updates/history/{report['id']}")
    assert page.status_code == 200
    assert "post-check regression" in page.text
    assert "boom" in updates_client.get("/admin/updates").text  # red banner
    assert updates_client.get("/admin/api/updates").json()["updates_banner"]["level"] == "CRITICAL"
    assert json.dumps(data)
