"""AI console pages (webadmin/ai): render, validate, safe-apply, history, playground, bench."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from local_ai_infra.webadmin.ai.context import AiConsole
from local_ai_infra.webadmin.app import WebState
from tests.unit.webadmin.conftest import audit_lines, page_csrf

AI_PAGES = [
    "/admin/ai/overview",
    "/admin/ai/partials/overview",
    "/admin/ai/runtimes",
    "/admin/ai/runtimes/llama.cpp",
    "/admin/ai/runtimes/vllm",
    "/admin/ai/runtimes/ollama",
    "/admin/ai/presets",
    "/admin/ai/presets?model=qwen3-8b-gguf",
    "/admin/ai/adapters",
    "/admin/ai/routing",
    "/admin/ai/playground",
    "/admin/ai/benchmarks",
    "/admin/ai/planner",
    "/admin/ai/planner?run=1&params_b=8&context=8192&parallel=2",
    "/admin/ai/hardware",
    "/admin/ai/partials/gpus",
    "/admin/ai/history",
]


def ai_of(client: TestClient) -> AiConsole:
    console = client.app.state.ai  # type: ignore[attr-defined]
    assert isinstance(console, AiConsole)
    return console


def wait_job(state: WebState, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = state.jobs.get(job_id)
        if job.status in ("succeeded", "failed", "cancelled", "interrupted"):
            return job.to_dict(with_lines=True)
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def job_id_of(response: Any) -> str:
    assert response.status_code == 303, response.text[:500]
    location = response.headers["location"]
    assert location.startswith("/admin/jobs/"), location
    return location.rsplit("/", 1)[1]


def change_id_of(html: str) -> str:
    marker = "/admin/ai/changes/"
    start = html.index(marker) + len(marker)
    return html[start : html.index("/apply", start)]


def config_text(state: WebState) -> str:
    path = state.ctx.paths.etc / "config.yaml"
    return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def fast_ai(admin_client: TestClient) -> AiConsole:
    console = ai_of(admin_client)
    console.sleep = lambda _s: None
    return console


@pytest.mark.parametrize("path", AI_PAGES)
def test_ai_page_renders(admin_client: TestClient, path: str) -> None:
    response = admin_client.get(path)
    assert response.status_code == 200, response.text[:3000]
    assert "text/html" in response.headers["content-type"]


def test_nav_lists_ai_pages(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/ai/overview").text
    for href in ("/admin/ai/runtimes", "/admin/ai/playground", "/admin/ai/history"):
        assert f'href="{href}"' in html
    assert 'data-nav-group="inference"' in html
    assert 'aria-current="page"' in html


def test_pages_require_login(client: TestClient) -> None:
    response = client.get("/admin/ai/runtimes", follow_redirects=False)
    assert response.status_code in (303, 401)
    assert client.get("/admin/api/ai/history").status_code == 401


def test_params_invalid_values_rerender_with_errors(
    admin_client: TestClient, web_state: WebState
) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/runtimes/llama.cpp")
    before = config_text(web_state)
    response = admin_client.post(
        "/admin/ai/runtimes/llama.cpp",
        data={
            "csrf_token": csrf,
            "p_ctx_size": "-5",
            "p_batch_size": "256",
            "p_ubatch_size": "512",
        },
    )
    assert response.status_code == 400
    assert "ctx_size" in response.text
    assert config_text(web_state) == before
    assert any(a["action"] == "ai.params.invalid" for a in audit_lines(web_state))


def test_params_preview_apply_records_history(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/runtimes/llama.cpp")
    preview = admin_client.post(
        "/admin/ai/runtimes/llama.cpp",
        data={
            "csrf_token": csrf,
            "p_ctx_size": "16384",
            "p_parallel": "2",
            "reason": "longer context",
            "impact_model": "qwen3-8b",
        },
    )
    assert preview.status_code == 200, preview.text[:2000]
    assert "--ctx-size" in preview.text
    assert "Memory impact" in preview.text
    change = change_id_of(preview.text)
    response = admin_client.post(
        f"/admin/ai/changes/{change}/apply", data={"csrf_token": csrf}, follow_redirects=False
    )
    job = wait_job(web_state, job_id_of(response))
    assert job["status"] == "succeeded", job
    assert "--ctx-size" in config_text(web_state)
    versions = fast_ai.history.list()
    assert versions[0]["status"] == "applied"
    assert versions[0]["reason"] == "longer context"
    assert versions[0]["source"] == "console"
    assert versions[-1]["kind"] == "baseline"


def test_failed_health_rolls_back(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    before = config_text(web_state)
    runtimes = web_state.services.runtimes
    runtimes.unhealthy_models.add("qwen3-8b-q4")  # type: ignore[attr-defined]
    csrf = page_csrf(admin_client, "/admin/ai/runtimes/llama.cpp")
    preview = admin_client.post(
        "/admin/ai/runtimes/llama.cpp", data={"csrf_token": csrf, "p_ctx_size": "32768"}
    )
    change = change_id_of(preview.text)
    response = admin_client.post(
        f"/admin/ai/changes/{change}/apply", data={"csrf_token": csrf}, follow_redirects=False
    )
    job = wait_job(web_state, job_id_of(response))
    assert job["status"] == "failed"
    assert config_text(web_state) == before
    assert fast_ai.history.list()[0]["status"] == "rolled-back"


def test_api_params_dry_run_and_validation(admin_client: TestClient) -> None:
    csrf = page_csrf(admin_client)
    headers = {"X-CSRF-Token": csrf}
    catalog = admin_client.get("/admin/api/ai/runtimes/vllm/params").json()
    assert any(
        p["key"] == "max_model_len" for g in catalog["catalog"]["groups"] for p in g["params"]
    )
    bad = admin_client.post(
        "/admin/api/ai/runtimes/vllm/params",
        headers=headers,
        json={"values": {"gpu_memory_utilization": 3}, "dry_run": True},
    )
    assert bad.status_code == 422
    unconfirmed = admin_client.post(
        "/admin/api/ai/runtimes/vllm/params",
        headers=headers,
        json={"values": {"max_model_len": 8192}},
    )
    assert unconfirmed.status_code == 400
    ok = admin_client.post(
        "/admin/api/ai/runtimes/vllm/params",
        headers=headers,
        json={"values": {"max_model_len": 8192}, "dry_run": True},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["dry_run"] is True
    assert "--max-model-len" in body["change"]["diff"]


def test_presets_and_routing_hot_reload_no_restart(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/presets")
    preview = admin_client.post(
        "/admin/ai/presets",
        data={
            "csrf_token": csrf,
            "model": "qwen3-*",
            "g_temperature": "0.3",
            "enforce": "temperature",
            "g_system_prompt": "Be concise.",
        },
    )
    assert preview.status_code == 200, preview.text[:2000]
    assert "none (hot reload)" in preview.text
    change = change_id_of(preview.text)
    job = wait_job(
        web_state,
        job_id_of(
            admin_client.post(
                f"/admin/ai/changes/{change}/apply",
                data={"csrf_token": csrf},
                follow_redirects=False,
            )
        ),
    )
    assert job["status"] == "succeeded", job
    policy = yaml.safe_load((web_state.ctx.paths.etc / "ai-policy.yaml").read_text())
    assert policy["presets"]["qwen3-*"]["temperature"] == 0.3
    assert policy["presets"]["qwen3-*"]["enforce"] == ["temperature"]

    bad = admin_client.post(
        "/admin/ai/presets",
        data={"csrf_token": csrf, "model": "x", "g_temperature": "9"},
        follow_redirects=False,
    )
    assert bad.status_code == 303

    preview = admin_client.post(
        "/admin/ai/routing",
        data={
            "csrf_token": csrf,
            "served": ["qwen3-8b-q4", "other"],
            "enabled": ["qwen3-8b-q4"],
            "aliases": "gpt-4o = qwen3-8b-q4",
            "tok_rpm": "60",
            "tok_tpm": "0",
            "tok_concurrent": "2",
            "groups": "students rpm=10 tpm=5000",
            "models": "qwen3-8b-q4 concurrent=2 queue=8 timeout=20",
        },
    )
    assert preview.status_code == 200, preview.text[:2000]
    assert "api-front" in preview.text  # aliases restart the API front
    data = fast_ai.history  # noqa: F841 - history exists
    response = admin_client.get("/admin/api/ai/routing")
    assert response.status_code == 200


def test_routing_rejects_bad_rule_line(admin_client: TestClient, web_state: WebState) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/routing")
    response = admin_client.post(
        "/admin/ai/routing",
        data={"csrf_token": csrf, "groups": "students bogus=1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "unknown setting" in admin_client.get("/admin/ai/routing").text


def test_history_rollback_export_import(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    csrf = page_csrf(admin_client)
    headers = {"X-CSRF-Token": csrf}
    first = admin_client.post(
        "/admin/api/ai/runtimes/llama.cpp/params",
        headers=headers,
        json={"values": {"ctx_size": 4096}, "confirm": True},
    )
    assert first.status_code == 200, first.text
    assert wait_job(web_state, first.json()["job"])["status"] == "succeeded"
    second = admin_client.post(
        "/admin/api/ai/runtimes/llama.cpp/params",
        headers=headers,
        json={"values": {"ctx_size": 8192}, "confirm": True},
    )
    assert wait_job(web_state, second.json()["job"])["status"] == "succeeded"
    assert "8192" in config_text(web_state)
    versions = admin_client.get("/admin/api/ai/history").json()["versions"]
    target = next(v for v in reversed(versions) if "4096" in v["diff"] and v["status"] == "applied")
    assert admin_client.get(f"/admin/ai/history/{target['version']}").status_code == 200
    rollback = admin_client.post(
        f"/admin/api/ai/history/{target['version']}/rollback",
        headers=headers,
        json={"confirm": True},
    )
    assert wait_job(web_state, rollback.json()["job"])["status"] == "succeeded"
    assert "4096" in config_text(web_state)
    assert "8192" not in config_text(web_state)

    exported = admin_client.get("/admin/ai/config/export")
    assert exported.status_code == 200
    bundle = yaml.safe_load(exported.text)
    assert bundle["local_ai_config_export"] == 1
    # dry-run import of a modified bundle: shows a diff, writes nothing
    bundle["files"]["config.yaml"]["runtimes"]["llama_cpp"]["extra_args"] = ["--ctx-size", "2048"]
    before = config_text(web_state)
    dry = admin_client.post(
        "/admin/api/ai/config/import", headers=headers, json={"bundle": bundle, "dry_run": True}
    )
    assert dry.status_code == 200, dry.text
    assert dry.json()["dry_run"] is True
    assert "2048" in dry.json()["change"]["diff"]
    assert config_text(web_state) == before
    invalid = admin_client.post(
        "/admin/api/ai/config/import",
        headers=headers,
        json={
            "bundle": {
                "local_ai_config_export": 1,
                "files": {"config.yaml": {"runtimes": {"bogus": 1}}},
            },
            "dry_run": True,
        },
    )
    assert invalid.status_code == 400
    assert config_text(web_state) == before


def test_iac_managed_keys_need_override(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    (web_state.ctx.paths.etc / "iac.yaml").write_text(
        "managed_by: ansible\nmanage:\n  - config.yaml:runtimes.llama_cpp.*\n"
    )
    csrf = page_csrf(admin_client)
    headers = {"X-CSRF-Token": csrf}
    refused = admin_client.post(
        "/admin/api/ai/runtimes/llama.cpp/params",
        headers=headers,
        json={"values": {"ctx_size": 4096}, "confirm": True},
    )
    assert refused.status_code == 409
    preview = admin_client.post(
        "/admin/ai/runtimes/llama.cpp", data={"csrf_token": csrf, "p_ctx_size": "4096"}
    )
    assert "Managed by ansible" in preview.text
    forced = admin_client.post(
        "/admin/api/ai/runtimes/llama.cpp/params",
        headers=headers,
        json={"values": {"ctx_size": 4096}, "confirm": True, "override_iac": True},
    )
    assert forced.status_code == 200, forced.text


def test_drift_detected_and_recorded(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    csrf = page_csrf(admin_client)
    headers = {"X-CSRF-Token": csrf}
    done = admin_client.post(
        "/admin/api/ai/runtimes/llama.cpp/params",
        headers=headers,
        json={"values": {"ctx_size": 4096}, "confirm": True},
    )
    assert wait_job(web_state, done.json()["job"])["status"] == "succeeded"
    path = web_state.ctx.paths.etc / "config.yaml"
    path.write_text(path.read_text().replace("4096", "6144"))
    assert admin_client.get("/admin/api/ai/history").json()["drifted"] == ["config.yaml"]
    assert "Drift" in admin_client.get("/admin/ai/history").text
    admin_client.post("/admin/ai/history/record", data={"csrf_token": csrf})
    history = admin_client.get("/admin/api/ai/history").json()
    assert history["drifted"] == []
    assert history["versions"][0]["kind"] == "external"


def _fake_front(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/v1/models":
        return httpx.Response(200, json={"data": [{"id": "m-a"}, {"id": "m-b"}]})
    body = json.loads(request.content)
    assert request.headers["authorization"].startswith("Bearer ")
    if body.get("stream"):
        chunks = [
            {"choices": [{"delta": {"content": "Hel"}}]},
            {"choices": [{"delta": {"content": "lo"}}]},
            {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}},
        ]
        text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": "Hello"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1},
        },
    )


def test_playground_stream_and_compare(admin_client: TestClient, web_state: WebState) -> None:
    ai_of(admin_client).inference_transport = httpx.MockTransport(_fake_front)
    page = admin_client.get("/admin/ai/playground")
    assert "m-a" in page.text
    assert "m-b" in page.text
    csrf = page_csrf(admin_client, "/admin/ai/playground")
    stream = admin_client.post(
        "/admin/ai/playground/stream",
        data={"csrf_token": csrf, "models": "m-a", "prompt": "hi", "temperature": "0.2"},
    )
    assert stream.status_code == 200
    events = [json.loads(line) for line in stream.text.splitlines() if line.strip()]
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "Hello"
    done = events[-1]
    assert done["type"] == "done"
    assert done["metrics"]["completion_tokens"] == 2
    compare = admin_client.post(
        "/admin/ai/playground/run",
        data={"csrf_token": csrf, "models": ["m-a", "m-b"], "prompt": "hi"},
    )
    assert compare.status_code == 200
    assert compare.text.count("tok/s") >= 2 or compare.text.count("TTFT") >= 2
    bad = admin_client.post(
        "/admin/ai/playground/stream",
        data={"csrf_token": csrf, "models": "m-a", "prompt": "hi", "temperature": "7"},
    )
    assert bad.status_code == 400
    assert any(a["action"] == "ai.playground.stream" for a in audit_lines(web_state))
    assert "Bearer" not in page.text


def test_benchmark_job_and_detail(admin_client: TestClient, web_state: WebState) -> None:
    ai_of(admin_client).inference_transport = httpx.MockTransport(_fake_front)
    csrf = page_csrf(admin_client, "/admin/ai/benchmarks")
    headers = {"X-CSRF-Token": csrf}
    started = admin_client.post(
        "/admin/api/ai/benchmarks",
        headers=headers,
        json={
            "model": "m-a",
            "concurrency": 2,
            "duration_s": 3,
            "max_requests": 6,
            "output_tokens": 8,
            "prompt_tokens": 16,
            "confirm": True,
        },
    )
    assert started.status_code == 202, started.text
    job = wait_job(web_state, started.json()["job"])
    assert job["status"] == "succeeded", job
    runs = admin_client.get("/admin/api/ai/benchmarks").json()["runs"]
    assert runs
    assert runs[0]["summary"]["succeeded"] >= 1
    detail = admin_client.get(f"/admin/ai/benchmarks/{runs[0]['id']}")
    assert detail.status_code == 200
    assert "<svg" in detail.text
    assert admin_client.get(f"/admin/ai/benchmarks?compare={runs[0]['id']}").status_code == 200
    bad = admin_client.post(
        "/admin/api/ai/benchmarks",
        headers=headers,
        json={"model": "m-a", "concurrency": 999, "confirm": True},
    )
    assert bad.status_code == 400


def test_planner_api(admin_client: TestClient) -> None:
    response = admin_client.get("/admin/api/ai/planner?params_b=8&context=4096&runtime=vllm")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["plan"]["is_estimate"] is True
    assert body["suggested_params"]["max_model_len"] == "4096"
    assert admin_client.get("/admin/api/ai/planner?runtime=bogus").status_code == 400


def test_overview_with_and_without_prometheus(admin_client: TestClient) -> None:
    console = ai_of(admin_client)

    def prom(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"status": "success", "data": {"result": [{"value": [0, "1.5"]}]}}
        )

    console.prometheus_transport = httpx.MockTransport(prom)
    data = admin_client.get("/admin/api/ai/overview").json()
    assert data["kpis"]["values"]["requests_per_s"] == 1.5

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    console.prometheus_transport = httpx.MockTransport(down)
    data = admin_client.get("/admin/api/ai/overview").json()
    assert data["kpis"]["error"]
    assert admin_client.get("/admin/ai/overview").status_code == 200


def test_tuning_apply_in_demo_mode_is_simulated(
    admin_client: TestClient, web_state: WebState
) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/hardware")
    response = admin_client.post(
        "/admin/ai/hardware/tuning/apply",
        data={"csrf_token": csrf, "ids": "cpu-governor"},
        follow_redirects=False,
    )
    job = wait_job(web_state, job_id_of(response))
    assert job["status"] == "succeeded"
    assert job["result"]["demo"] is True
