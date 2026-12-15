"""Inventory page, cache, diff, refresh job, scheduler, live values, JSON endpoints."""

from __future__ import annotations

import json
import threading

from fastapi.testclient import TestClient

from local_ai_infra.webadmin import inventory
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.demo import DemoSystem, demo_inventory
from local_ai_infra.webadmin.inventory import (
    InventoryCache,
    InventoryRefresher,
    InventoryScheduler,
    diff_inventories,
)
from local_ai_infra.webadmin.jobs import JobManager

from .conftest import Clock, audit_lines, page_csrf


def refresh_now(state: WebState) -> None:
    job = state.refresher.refresh("test")
    done = state.jobs.wait(job.id, 10)
    assert done is not None
    assert done.status == "succeeded", done.to_dict()


def test_page_before_first_collection(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/inventory").text
    assert "Not collected yet" in html
    assert "Refresh now" in html
    assert admin_client.get("/admin/api/inventory").status_code == 404


def test_page_renders_machine_sheet(admin_client: TestClient, web_state: WebState) -> None:
    refresh_now(web_state)
    html = admin_client.get("/admin/inventory").text
    order = [
        "Summary",
        "Platform",
        "Operating system",
        "CPU",
        "Memory",
        "Accelerators",
        "Storage",
        "Network",
        "Software",
        "local-ai configuration",
        "Readiness &amp; recommendations",
    ]
    positions = [html.index(f">{title}</h2>") for title in order]
    assert positions == sorted(positions)
    assert "Demo GPU 48GB" in html
    assert "Usable for inference" in html
    assert "estimates, not guarantees" in html
    assert "PASS" in html
    assert "WARN" in html
    assert "Download inventory (JSON)" in html
    assert "Download report (Markdown)" in html


def test_tolerates_older_inventory_without_new_sections(
    admin_client: TestClient, web_state: WebState
) -> None:
    old = demo_inventory()
    for key in ("platform", "os", "config"):
        old.pop(key)
    web_state.inventory.store({"inventory": old, "readiness": {}})
    html = admin_client.get("/admin/inventory").text
    assert html.count("Not collected yet") >= 3


def test_refresh_job_flow(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/inventory")
    response = admin_client.post(
        "/admin/inventory/refresh", data={"csrf_token": csrf}, follow_redirects=False
    )
    assert response.status_code == 303
    job_id = response.headers["location"].split("job=", 1)[1]
    assert web_state.jobs.wait(job_id, 10).status == "succeeded"  # type: ignore[union-attr]
    poll = admin_client.get(
        f"/admin/partials/inventory-job/{job_id}", headers={"hx-request": "true"}
    )
    assert poll.headers.get("hx-redirect") == "/admin/inventory"
    record = json.loads((web_state.ctx.paths.state / "inventory.json").read_text())
    assert record["collected_at"].endswith("Z") or "+00:00" in record["collected_at"]
    assert any(e["action"] == "inventory.refresh" for e in audit_lines(web_state))


def test_api_inventory_refresh_and_live(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/inventory")
    assert admin_client.post("/admin/api/inventory/refresh").status_code == 403
    started = admin_client.post("/admin/api/inventory/refresh", headers={"x-csrf-token": csrf})
    assert started.status_code == 202
    web_state.jobs.wait(started.json()["job"], 10)
    data = admin_client.get("/admin/api/inventory").json()
    assert data["inventory"]["cpu"]["threads"] == 64
    assert data["age_seconds"] >= 0
    live = admin_client.get("/admin/api/live")
    assert live.status_code == 200
    assert "cpu" in live.json()
    fragment = admin_client.get("/admin/partials/live")
    assert fragment.status_code == 200
    assert "GPUs" in fragment.text
    assert "<html" not in fragment.text


def test_downloads(admin_client: TestClient, web_state: WebState) -> None:
    refresh_now(web_state)
    as_json = admin_client.get("/admin/inventory/download.json")
    assert "attachment" in as_json.headers["content-disposition"]
    assert json.loads(as_json.text)["inventory"]["cpu"]["threads"] == 64
    as_md = admin_client.get("/admin/inventory/download.md")
    assert as_md.text.startswith("#")
    assert "Demo GPU 48GB" in as_md.text


def test_diff_detects_hardware_changes() -> None:
    before = demo_inventory()
    after = demo_inventory(gpu_driver="621.00")
    after["memory"]["total_bytes"] = before["memory"]["total_bytes"] // 2
    changes = diff_inventories(before, after)
    text = " ".join(c["summary"] for c in changes)
    assert "621.00" in text
    assert "620.10" in text
    assert any("RAM" in c["summary"] or "memory" in c["summary"].lower() for c in changes)
    gone = diff_inventories(before, demo_inventory(with_gpu=False))
    assert any(c["severity"] == "critical" and "Demo GPU 48GB" in c["summary"] for c in gone)
    assert diff_inventories(None, before) == []
    assert diff_inventories(before, demo_inventory()) == []


def test_changes_alert_on_dashboard(admin_client: TestClient, web_state: WebState) -> None:
    refresh_now(web_state)
    web_state.services.system.with_gpu = False  # type: ignore[attr-defined]
    refresh_now(web_state)
    html = admin_client.get("/admin/partials/dashboard").text
    assert "Hardware changes" in html
    assert "Demo GPU 48GB" in html
    assert "Changes detected" in admin_client.get("/admin/inventory").text


def test_scheduler_with_injected_clock(tmp_path) -> None:
    clock = Clock()
    system = DemoSystem()
    jobs = JobManager(workers=1, state_file=tmp_path / "jobs.json")
    refresher = InventoryRefresher(system, InventoryCache(tmp_path / "inv.json", clock), jobs)
    scheduler = InventoryScheduler(refresher, 60, clock=clock)
    first = scheduler.tick()  # at service start
    assert first is not None
    jobs.wait(first, 10)
    assert scheduler.tick() is None
    clock.now += 59 * 60
    assert scheduler.tick() is None
    clock.now += 61
    second = scheduler.tick()
    assert second is not None
    jobs.wait(second, 10)
    assert system.calls == 2
    off = InventoryScheduler(refresher, 0, clock=clock)
    assert off.tick() is not None  # start-up refresh still happens
    clock.now += 10 * 86400
    assert off.tick() is None
    jobs.shutdown()


def test_single_flight_refresh(tmp_path) -> None:
    gate = threading.Event()

    class SlowSystem(DemoSystem):
        def collect(self):  # type: ignore[no-untyped-def]
            gate.wait(5)
            return super().collect()

    jobs = JobManager(workers=2, state_file=tmp_path / "jobs.json")
    refresher = InventoryRefresher(SlowSystem(), InventoryCache(tmp_path / "i.json"), jobs)
    a = refresher.refresh("x")
    b = refresher.refresh("y")
    assert a.id == b.id
    gate.set()
    jobs.wait(a.id, 10)
    jobs.shutdown()


def test_summary_and_age_helpers() -> None:
    record = {
        "collected_at": "2026-12-15T10:00:00Z",
        "inventory": demo_inventory(),
        "readiness": {"verdict": "ready"},
    }
    rows = dict(inventory.summary(record))
    assert "Demo CPU" in rows["CPU"]
    assert inventory.age_text(30).endswith("ago") or "s" in inventory.age_text(30)
    assert inventory.summary({}) is not None
