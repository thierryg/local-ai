"""AI console: preset editor (groups, ranges, profiles, model card values, payload
preview) and the Adapters (fine-tuning) page, through the change workflow."""

from __future__ import annotations

import pytest
import yaml
from fastapi.testclient import TestClient

from local_ai_infra import configstore as cs
from local_ai_infra.models.adapters import hash_files
from local_ai_infra.webadmin.ai import model_config as mc
from local_ai_infra.webadmin.ai.context import AiConsole
from local_ai_infra.webadmin.app import WebState
from tests.unit.models.test_models_adapters import make_gguf
from tests.unit.webadmin.conftest import audit_lines, page_csrf
from tests.unit.webadmin.test_ai_pages import (
    ai_of,
    change_id_of,
    config_text,
    job_id_of,
    wait_job,
)


@pytest.fixture
def fast_ai(admin_client: TestClient) -> AiConsole:
    console = ai_of(admin_client)
    console.sleep = lambda _s: None
    return console


BASE_CONFIG = "models:\n  selected:\n  - id: qwen3-8b-gguf\n    alias: qwen3-8b-q4\n"


def _apply(client: TestClient, state: WebState, html: str, csrf: str) -> dict[str, object]:
    change = change_id_of(html)
    response = client.post(
        f"/admin/ai/changes/{change}/apply", data={"csrf_token": csrf}, follow_redirects=False
    )
    return wait_job(state, job_id_of(response))


def _write_config(state: WebState, text: str) -> None:
    path = state.ctx.paths.etc / "config.yaml"
    with state.ctx.transaction("test-config") as tx:  # recorded as created by local-ai
        tx.write_file(path, cs.dump_config(yaml.safe_load(text)).encode(), mode=0o644)


def _policy(state: WebState) -> dict[str, object]:
    data = yaml.safe_load((state.ctx.paths.etc / "ai-policy.yaml").read_text())
    assert isinstance(data, dict)
    return data


# -- helpers ----------------------------------------------------------------------------
def test_form_parsing_kinds_and_ranges() -> None:
    preset = mc.preset_from_form(
        {
            "g_temperature": "0.5",
            "g_mirostat": "2",
            "g_logprobs_allowed": "off",
            "g_bad_words": "foo\n\nbar",
            "g_logit_bias": '{"15043": -100}',
            "g_samplers": "penalties\ntop_k\ntemperature",
            "r_temperature_min": "0.1",
            "r_temperature_max": "1.0",
            "profile_id": "chat",
        },
        ["temperature", "bogus"],
    )
    assert preset.mirostat == 2
    assert preset.logprobs_allowed is False
    assert preset.bad_words == ("foo", "bar")
    assert preset.logit_bias == {"15043": -100}
    assert preset.ranges["temperature"].max == 1.0
    assert preset.enforce == ("temperature",)
    assert preset.profile == "chat"


def test_card_defaults_from_seed_and_diff() -> None:
    card = mc.card_defaults("qwen3-8b-gguf")
    assert {c["mode"] for c in card} == {"thinking", "non-thinking"}
    assert all("/blob/" in c["source"] for c in card)
    preset = mc.card_preset("qwen3-8b-gguf", "thinking", None)
    assert preset.temperature == 0.6
    assert preset.top_k == 20
    rows = mc.diff_rows(preset, card)
    assert {"key": "temperature", "value": "0.6", "enforced": False, "profile": "",
            "card": "0.6"} in rows  # fmt: skip
    assert mc.card_defaults("unknown") == []


def test_preview_per_runtime() -> None:
    form = {"g_dry_multiplier": "0.8", "g_temperature": "0.7", "r_temperature_max": "1.0",
            "preview_runtime": "vllm", "preview_sample": '{"temperature": 1.9}'}  # fmt: skip
    result = mc.preview_from_form(form, [])
    assert result["payload"]["temperature"] == 1.0
    assert "temperature" in result["clamped"]
    assert "dry_multiplier" in result["unsupported"]
    llama = mc.preview_from_form({**form, "preview_runtime": "llama.cpp"}, [])
    assert llama["payload"]["dry_multiplier"] == 0.8


# -- pages --------------------------------------------------------------------------------
def test_presets_page_lists_groups_profiles_and_card(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/ai/presets?model=qwen3-8b-gguf").text
    for text in ("Repetition control", "Allowed ranges", "Use-case profiles", "dry_multiplier",
                 "From the model card", "7c41481f57cb95916b40956ab2f0b139b296d974"):  # fmt: skip
        assert text in html, text


def test_profile_and_card_apply_through_workflow(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/presets")
    preview = admin_client.post(
        "/admin/ai/presets/profile",
        data={"csrf_token": csrf, "model": "qwen3-*", "profile": "extraction"},
    )
    assert preview.status_code == 200, preview.text[:2000]
    assert _apply(admin_client, web_state, preview.text, csrf)["status"] == "succeeded"
    preset = _policy(web_state)["presets"]["qwen3-*"]  # type: ignore[index]
    assert preset["response_format"] == "json_object"
    assert preset["profile"] == "extraction"
    assert any(a["action"] == "ai.presets.profile" for a in audit_lines(web_state))

    preview = admin_client.post(
        "/admin/ai/presets/card",
        data={
            "csrf_token": csrf,
            "model": "qwen3-*",
            "catalog_id": "qwen3-8b-gguf",
            "mode": "non-thinking",
        },
    )
    assert _apply(admin_client, web_state, preview.text, csrf)["status"] == "succeeded"
    preset = _policy(web_state)["presets"]["qwen3-*"]  # type: ignore[index]
    assert preset["top_p"] == 0.8
    assert preset["response_format"] == "json_object"  # other keys kept

    unknown = admin_client.post(
        "/admin/ai/presets/profile",
        data={"csrf_token": csrf, "model": "x", "profile": "nope"},
        follow_redirects=False,
    )
    assert unknown.status_code == 303


def test_preset_form_with_new_keys_and_ranges(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/presets")
    preview = admin_client.post(
        "/admin/ai/presets",
        data={"csrf_token": csrf, "model": "m", "g_xtc_probability": "0.5",
              "g_xtc_threshold": "0.1", "r_temperature_max": "1.2", "g_temperature": "0.7"},
    )  # fmt: skip
    assert preview.status_code == 200, preview.text[:2000]
    assert _apply(admin_client, web_state, preview.text, csrf)["status"] == "succeeded"
    preset = _policy(web_state)["presets"]["m"]  # type: ignore[index]
    assert preset["xtc_probability"] == 0.5
    assert preset["ranges"]["temperature"]["max"] == 1.2
    bad = admin_client.post(
        "/admin/ai/presets",
        data={"csrf_token": csrf, "model": "m", "g_temperature": "1.5",
              "r_temperature_max": "1.0"},
        follow_redirects=False,
    )  # fmt: skip
    assert bad.status_code == 303
    assert any(a["action"] == "ai.presets.invalid" for a in audit_lines(web_state))


def test_preview_partial_and_api(admin_client: TestClient) -> None:
    csrf = page_csrf(admin_client, "/admin/ai/presets")
    html = admin_client.post(
        "/admin/ai/partials/preset-preview",
        data={"csrf_token": csrf, "g_top_k": "20", "preview_runtime": "ollama",
              "preview_sample": "{}"},
    ).text  # fmt: skip
    assert "top_k" in html  # listed as unsupported by Ollama's /v1 endpoint
    catalog = admin_client.get("/admin/api/ai/presets/catalog").json()
    assert any(f["key"] == "mirostat" for f in catalog["fields"])
    assert {p["id"] for p in catalog["profiles"]} >= {"code", "creative", "reasoning"}
    resp = admin_client.post(
        "/admin/api/ai/presets/preview",
        headers={"X-CSRF-Token": csrf},
        json={"runtime": "vllm", "preset": {"repeat_penalty": 1.1}, "sample": {}},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["payload"]["repetition_penalty"] == 1.1
    no_csrf = admin_client.post("/admin/api/ai/presets/preview", json={})
    assert no_csrf.status_code == 403


# -- adapters ----------------------------------------------------------------------------
def test_adapter_register_attach_detach_remove(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    paths = web_state.ctx.paths
    _write_config(web_state, BASE_CONFIG)
    gguf = make_gguf(paths.models / "adapters" / "sql.gguf")
    csrf = page_csrf(admin_client, "/admin/ai/adapters")
    preview = admin_client.post(
        "/admin/ai/adapters",
        data={"csrf_token": csrf, "action": "register", "name": "sql", "base": "qwen3-8b-q4",
              "format": "gguf", "path": str(gguf), "license": "apache-2.0", "scale": "0.5"},
    )  # fmt: skip
    assert preview.status_code == 200, preview.text[:2000]
    job = _apply(admin_client, web_state, preview.text, csrf)
    assert job["status"] == "succeeded", job["lines"][-6:]
    assert "name: sql" in config_text(web_state)
    page = admin_client.get("/admin/ai/adapters").text
    assert "qwen3-8b-q4+sql" in page

    preview = admin_client.post(
        "/admin/ai/adapters", data={"csrf_token": csrf, "action": "attach", "name": "sql"}
    )
    assert "llama.cpp" in preview.text  # restart of the base model's runtime
    job = _apply(admin_client, web_state, preview.text, csrf)
    assert job["status"] == "succeeded", job["lines"][-6:]
    api = admin_client.get("/admin/api/ai/adapters").json()
    assert api["adapters"][0]["attached"] is True

    resp = admin_client.post(
        "/admin/api/ai/adapters",
        headers={"X-CSRF-Token": csrf},
        json={"action": "detach", "name": "sql", "dry_run": True},
    )
    assert resp.status_code == 200, resp.text
    preview = admin_client.post(
        "/admin/ai/adapters", data={"csrf_token": csrf, "action": "remove", "name": "sql"}
    )
    assert _apply(admin_client, web_state, preview.text, csrf)["status"] == "succeeded"
    assert "adapters" not in config_text(web_state)
    actions = {a["action"] for a in audit_lines(web_state)}
    assert {"ai.adapters.register", "ai.adapters.attach", "ai.adapters.remove"} <= actions


def test_adapter_register_refusals(admin_client: TestClient, web_state: WebState) -> None:
    paths = web_state.ctx.paths
    _write_config(web_state, BASE_CONFIG)
    outside = make_gguf(paths.state / "tmp" / "x.gguf")
    csrf = page_csrf(admin_client, "/admin/ai/adapters")
    for data in (
        {"path": str(outside), "license": "mit"},
        {"path": "hf:org/repo@" + "a" * 40, "license": "mit"},
        {"path": str(outside)},
    ):
        resp = admin_client.post(
            "/admin/ai/adapters",
            data={"csrf_token": csrf, "action": "register", "name": "x", "base": "qwen3-8b-q4",
                  "format": "gguf", **data},
            follow_redirects=False,
        )  # fmt: skip
        assert resp.status_code == 303
    assert "adapters" not in config_text(web_state)
    assert any(a["action"] == "ai.adapters.invalid" for a in audit_lines(web_state))
    no_csrf = admin_client.post("/admin/ai/adapters", data={"action": "remove", "name": "x"})
    assert no_csrf.status_code == 403


def test_adapter_failed_restart_rolls_back(
    admin_client: TestClient, web_state: WebState, fast_ai: AiConsole
) -> None:
    paths = web_state.ctx.paths
    gguf = make_gguf(paths.models / "adapters" / "sql.gguf")
    files = hash_files(gguf, "gguf")
    digest = files["sql.gguf"]
    _write_config(
        web_state,
        BASE_CONFIG + f"  adapters:\n  - name: sql\n    base: qwen3-8b-q4\n    format: gguf\n"
        f"    path: {gguf}\n    files:\n      sql.gguf: {digest}\n",
    )
    before = config_text(web_state)
    web_state.services.runtimes.unhealthy_models.add("qwen3-8b-q4")  # type: ignore[attr-defined]
    csrf = page_csrf(admin_client, "/admin/ai/adapters")
    preview = admin_client.post(
        "/admin/ai/adapters", data={"csrf_token": csrf, "action": "attach", "name": "sql"}
    )
    assert preview.status_code == 200, preview.text[:2000]
    job = _apply(admin_client, web_state, preview.text, csrf)
    assert job["status"] == "failed"
    assert config_text(web_state) == before
    assert fast_ai.history.list()[0]["status"] == "rolled-back"
