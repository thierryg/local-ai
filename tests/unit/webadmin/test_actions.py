"""Mutating actions: confirmation, CSRF, audit, jobs, tokens and model switch rollback."""

from __future__ import annotations

import json
import threading

from fastapi.testclient import TestClient

from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.jobs import JobCancelled, JobHandle, JobManager
from local_ai_infra.webadmin.security import token_digest

from .conftest import audit_lines, page_csrf


def wait_job(state: WebState, location: str) -> dict:
    job_id = location.rsplit("/", 1)[-1]
    job = state.jobs.wait(job_id, timeout=10)
    assert job is not None
    return job.to_dict()


def test_action_requires_confirmation(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/models")
    first = admin_client.post(
        "/admin/models/remove", data={"csrf_token": csrf, "model_id": "qwen3-8b-q4"}
    )
    assert first.status_code == 200
    assert "Remove model" in first.text
    assert 'name="confirmed" value="1"' in first.text
    assert not [e for e in audit_lines(web_state) if e["action"].startswith("job.")]


def test_model_install_job_is_audited(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/models")
    response = admin_client.post(
        "/admin/models/install",
        data={"csrf_token": csrf, "model_id": "qwen3-32b-q4", "confirmed": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    job = wait_job(web_state, response.headers["location"])
    assert job["status"] == "succeeded"
    results = [e["result"] for e in audit_lines(web_state) if e["action"] == "job.model-install"]
    assert results == ["submitted", "succeeded"]
    assert admin_client.get(response.headers["location"]).status_code == 200


def test_runtime_action_and_api_need_confirm(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/runtimes")
    response = admin_client.post(
        "/admin/runtimes/llama.cpp/action",
        data={"csrf_token": csrf, "action": "restart", "confirmed": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert ("llama.cpp", "restart") in web_state.services.runtimes.actions  # type: ignore[attr-defined]
    assert any(e["action"].startswith("runtime.") for e in audit_lines(web_state))
    headers = {"x-csrf-token": csrf}
    assert (
        admin_client.post(
            "/admin/api/runtimes/llama.cpp/stop", json={}, headers=headers
        ).status_code
        == 400
    )
    assert (
        admin_client.post(
            "/admin/api/runtimes/llama.cpp/stop", json={"confirm": True}, headers={}
        ).status_code
        == 403
    )


def test_model_switch_success(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/runtimes")
    response = admin_client.post(
        "/admin/runtimes/llama.cpp/switch",
        data={"csrf_token": csrf, "model_id": "mistral-small-q4", "confirmed": "1"},
        follow_redirects=False,
    )
    job = wait_job(web_state, response.headers["location"])
    assert job["status"] == "succeeded", job
    assert web_state.services.runtimes.served_model("llama.cpp") == "mistral-small-q4"


def test_model_switch_rolls_back_on_failed_health(
    admin_client: TestClient, web_state: WebState
) -> None:
    runtimes = web_state.services.runtimes
    runtimes.unhealthy_models.add("mistral-small-q4")  # type: ignore[attr-defined]
    csrf = page_csrf(admin_client, "/admin/runtimes")
    response = admin_client.post(
        "/admin/runtimes/llama.cpp/switch",
        data={"csrf_token": csrf, "model_id": "mistral-small-q4", "confirmed": "1"},
        follow_redirects=False,
    )
    job = wait_job(web_state, response.headers["location"])
    assert job["status"] == "failed"
    assert runtimes.served_model("llama.cpp") == "qwen3-8b-q4"
    assert runtimes.health("llama.cpp")
    restarts = [a for a in runtimes.actions if a == ("llama.cpp", "restart")]  # type: ignore[attr-defined]
    assert len(restarts) == 2  # switch, then restart on the previous model
    assert any(
        e["action"] == "job.model-switch" and e["result"] == "failed"
        for e in audit_lines(web_state)
    )


def test_token_shown_once_and_stored_hashed(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/clients")
    response = admin_client.post(
        "/admin/clients/tokens", data={"csrf_token": csrf, "client": "ci-pipeline"}
    )
    assert response.status_code == 200
    secret = response.text.split('id="secret">', 1)[1].split("<", 1)[0]
    assert secret.startswith("lai_")
    stored = web_state.tokens.path.read_text()
    assert secret not in stored
    assert token_digest(secret) in stored
    assert oct(web_state.tokens.path.stat().st_mode & 0o777) == "0o640"
    assert secret not in admin_client.get("/admin/clients").text
    assert secret not in web_state.audit.path.read_text()
    record = web_state.tokens.match(secret, "inference")
    assert record is not None
    revoke = admin_client.post(
        f"/admin/clients/tokens/{record.id}/revoke",
        data={"csrf_token": csrf, "confirmed": "1"},
        follow_redirects=False,
    )
    assert revoke.status_code == 303
    assert web_state.tokens.match(secret, "inference") is None


def test_audit_lines_are_json_without_secrets(
    admin_client: TestClient, web_state: WebState
) -> None:
    for line in web_state.audit.path.read_text().splitlines():
        entry = json.loads(line)
        assert {"time", "actor", "action", "result"} <= entry.keys()
        assert "password" not in line.lower() or "admin.password" in line


def test_job_manager_cancel_and_bounds(tmp_path) -> None:
    jobs = JobManager(workers=1, max_jobs=3, state_file=tmp_path / "jobs.json")
    started = threading.Event()

    def slow(job: JobHandle) -> None:
        started.set()
        for _ in range(200):
            job.check()
            threading.Event().wait(0.01)

    def boom(job: JobHandle) -> None:
        raise RuntimeError("expected failure")

    first = jobs.submit("slow", "slow", "t", slow)
    started.wait(5)
    assert jobs.cancel(first.id)
    assert jobs.wait(first.id, 5).status == "cancelled"  # type: ignore[union-attr]
    failed = jobs.submit("boom", "boom", "t", boom)
    assert jobs.wait(failed.id, 5).status == "failed"  # type: ignore[union-attr]
    for _ in range(4):
        done = jobs.submit("ok", "ok", "t", lambda job: job.set_result(done=True))
        assert jobs.wait(done.id, 5).status == "succeeded"  # type: ignore[union-attr]
    jobs.shutdown()
    assert len(jobs.list()) <= 3
    persisted = json.loads((tmp_path / "jobs.json").read_text())
    assert len(persisted["jobs"]) <= 3
    assert issubclass(JobCancelled, Exception)
