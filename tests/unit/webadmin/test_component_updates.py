"""Console page "Models & components" and /admin/api/components: auth, CSRF, review,
license checkbox enforcement, fingerprint check, jobs and audit."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.components import updates
from local_ai_infra.components.model import Status, UpdatePlan
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.jobs import JobHandle
from tests.unit.components.conftest import (
    FakeComponent,
    fake_candidate,
    fake_component,
    fake_registry,
    offline,
)
from tests.unit.webadmin.conftest import audit_lines, csrf_of, page_csrf


class FakePort:
    """Real reads and plans (cache + fake registry), recorded updates (no root bridge)."""

    def __init__(self, state: WebState) -> None:
        self.ctx = state.ctx
        self.updates: list[dict[str, Any]] = []
        self.rollbacks: list[str] = []

    def statuses(self) -> list[Status]:
        return updates.statuses(self.ctx)

    def summary(self) -> dict[str, Any]:
        return updates.component_updates_summary(self.ctx)

    def check(self, job: JobHandle) -> None:
        updates.check(self.ctx, force=True, log=job.log)

    def plan(self, component_id: str, version: str | None) -> UpdatePlan:
        return updates.plan_update(self.ctx, component_id, version)

    def rollback_plan(self, component_id: str) -> UpdatePlan:
        return updates.plan_rollback(self.ctx, component_id)

    def update(self, job: JobHandle, actor: str, component_id: str, **kw: Any) -> None:
        self.updates.append({"actor": actor, "component": component_id, **kw})
        job.log("applied")

    def rollback(self, job: JobHandle, actor: str, component_id: str, reason: str) -> None:
        self.rollbacks.append(component_id)


@pytest.fixture
def port(client: TestClient, web_state: WebState, fake_registry: FakeComponent) -> FakePort:
    fake = FakePort(web_state)
    client.app.state.components_port = fake  # type: ignore[attr-defined]
    cand = fake_candidate("2.0.1", security=True)
    cand.changelog = "## Fixes\n* [advisory](https://example.org/a) <script>alert(1)</script>"
    fake_registry.candidates = [cand]
    updates.check(web_state.ctx)
    return fake


def test_requires_login(client: TestClient) -> None:
    response = client.get("/admin/components", follow_redirects=False)
    assert response.status_code == 303
    assert "/admin/login" in response.headers["location"]
    assert client.get("/admin/api/components").status_code == 401


def test_page_tabs_badges_and_escaped_changelog(admin_client: TestClient, port: FakePort) -> None:
    page = admin_client.get("/admin/components?tab=monitoring")
    assert page.status_code == 200, page.text[:2000]
    for text in (
        "Models &amp; components",
        "Runtimes",
        "Chat front ends",
        "Monitoring &amp; TLS",
        "local-ai tool",
        "Check now",
        "tls:fake",
        "2.0.1",
        "Security",
        "CVE-2026-1234",
        'href="https://example.org/a"',
        "fake_linux_amd64.tar.gz",
    ):
        assert text in page.text, text
    assert "<script>alert(1)" not in page.text
    assert "&lt;script&gt;" in page.text
    assert 'href="/admin/components"' in admin_client.get("/admin/").text  # navigation


def test_api_lists_and_plans(admin_client: TestClient, port: FakePort) -> None:
    data = admin_client.get("/admin/api/components").json()
    assert data["summary"]["security"] == 1
    (item,) = data["components"]
    assert item["update_available"]
    one = admin_client.get("/admin/api/components/tls:fake").json()
    assert one["plan"]["allowed"]
    assert one["plan"]["restarts"] == ["fake.service"]
    assert admin_client.get("/admin/api/components/tls:nope").status_code == 404
    assert admin_client.get("/admin/api/components/..%2Fx").status_code in (400, 404)


def test_review_confirm_update_job_and_audit(
    admin_client: TestClient, web_state: WebState, port: FakePort
) -> None:
    review = admin_client.get("/admin/components/review?id=tls:fake")
    assert review.status_code == 200
    for text in ("Pin change", "fake.service", "Rollback:", 'name="reason"', 'name="fingerprint"'):
        assert text in review.text, text
    assert 'name="accept_license"' not in review.text
    csrf = csrf_of(review.text)
    fingerprint = fake_candidate("2.0.1", security=True).fingerprint
    form = {"id": "tls:fake", "version": "2.0.1", "fingerprint": fingerprint, "reason": "patch"}
    assert admin_client.post("/admin/components/update", data=form).status_code == 403  # no CSRF
    done = admin_client.post(
        "/admin/components/update", data={**form, "csrf_token": csrf}, follow_redirects=False
    )
    assert done.status_code == 303
    assert done.headers["location"].startswith("/admin/jobs/")
    job = web_state.jobs.wait(done.headers["location"].rsplit("/", 1)[1])
    assert job is not None
    assert job.status == "succeeded"
    assert port.updates == [
        {
            "actor": "admin",
            "component": "tls:fake",
            "version": "2.0.1",
            "fingerprint": fingerprint,
            "reason": "patch",
            "accept_license": False,
        }
    ]
    actions = [a["action"] for a in audit_lines(web_state)]
    assert any(a.startswith("job.components-update") for a in actions), actions


def test_stale_fingerprint_is_rejected_and_audited(
    admin_client: TestClient, web_state: WebState, port: FakePort
) -> None:
    csrf = page_csrf(admin_client, "/admin/components")
    response = admin_client.post(
        "/admin/components/update",
        data={"id": "tls:fake", "version": "2.0.1", "fingerprint": "0" * 64, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "/admin/components/review" in response.headers["location"]
    assert port.updates == []
    rejected = [a for a in audit_lines(web_state) if a["action"] == "components.update"]
    assert rejected
    assert rejected[-1]["result"] == "rejected"


def test_license_checkbox_is_enforced(
    admin_client: TestClient, web_state: WebState, port: FakePort, fake_registry: FakeComponent
) -> None:
    cand = fake_candidate("2.0.1")
    cand.license_old, cand.license_new = "apache-2.0", "llama4"
    fake_registry.candidates = [cand]

    def plan_details(ctx: Any, plan: UpdatePlan) -> None:
        plan.needs_license_acceptance = plan.candidate.license_changed

    fake_registry.plan_details = plan_details  # type: ignore[method-assign]
    updates.check(web_state.ctx, force=True)
    review = admin_client.get("/admin/components/review?id=tls:fake")
    assert 'name="accept_license"' in review.text
    assert "License changed" in admin_client.get("/admin/components?tab=monitoring").text
    csrf = csrf_of(review.text)
    form = {
        "id": "tls:fake",
        "version": "2.0.1",
        "fingerprint": cand.fingerprint,
        "csrf_token": csrf,
    }
    admin_client.post("/admin/components/update", data=form, follow_redirects=False)
    assert port.updates == []
    api = admin_client.post(
        "/admin/api/components/tls:fake/update",
        json={"version": "2.0.1", "fingerprint": cand.fingerprint},
        headers={"X-CSRF-Token": csrf},
    )
    assert api.status_code == 400
    ok = admin_client.post(
        "/admin/api/components/tls:fake/update",
        json={"version": "2.0.1", "fingerprint": cand.fingerprint, "accept_license": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert ok.status_code == 200, ok.text
    web_state.jobs.wait(ok.json()["job"])
    assert port.updates[-1]["accept_license"] is True


def test_check_now_runs_a_job(
    admin_client: TestClient, web_state: WebState, port: FakePort, fake_registry: FakeComponent
) -> None:
    before = fake_registry.checks
    csrf = page_csrf(admin_client, "/admin/components")
    response = admin_client.post(
        "/admin/components/check", data={"csrf_token": csrf}, follow_redirects=False
    )
    assert response.status_code == 303
    job = web_state.jobs.wait(response.headers["location"].rsplit("/", 1)[1])
    assert job is not None
    assert job.status == "succeeded"
    assert fake_registry.checks == before + 1


def test_unreachable_source_shows_unknown(
    admin_client: TestClient, web_state: WebState, port: FakePort, fake_registry: FakeComponent
) -> None:

    fake_registry.error = offline()
    updates.check(web_state.ctx, force=True)
    page = admin_client.get("/admin/components?tab=monitoring")
    assert page.status_code == 200
    assert "last check failed" in page.text
    assert "connection refused" in page.text


__all__ = ["fake_component", "fake_registry"]  # fixtures re-exported for pytest
