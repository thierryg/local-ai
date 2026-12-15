"""Catalog refresh against mocked Hugging Face / Ollama APIs (no network)."""

from __future__ import annotations

import io
from typing import Any

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, NetworkError
from local_ai_infra.models import refresh_catalog
from local_ai_infra.models.catalog import Catalog, catalog_path, load_seed
from local_ai_infra.models.http import USER_AGENT, HttpClient, load_hf_token
from local_ai_infra.models.refresh import CatalogRefresher, diff_entries, parse_architecture
from local_ai_infra.models.service import refresh_exit_code
from tests.unit.models.conftest import HF, OLLAMA, FakeServer, fixture_json

EMB = "Qwen/Qwen3-Embedding-0.6B"
EMB_SHA = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
GGUF = "Qwen/Qwen3-8B-GGUF"
GGUF_SHA = "7c41481f57cb95916b40956ab2f0b9b3e78e8a1e"
MANIFEST_DIGEST = "sha256:" + "9" * 64


def serve_fixtures(server: FakeServer) -> None:
    server.json(HF, f"/api/models/{EMB}", fixture_json("hf_model_info_qwen3_embedding.json"))
    server.json(
        HF, f"/api/models/{EMB}/tree/{EMB_SHA}", fixture_json("hf_tree_qwen3_embedding.json")
    )
    server.json(
        HF, f"/{EMB}/resolve/{EMB_SHA}/config.json", fixture_json("hf_config_qwen3_embedding.json")
    )
    server.json(HF, f"/api/models/{GGUF}", fixture_json("hf_model_info_qwen3_8b_gguf.json"))
    server.json(
        HF, f"/api/models/{GGUF}/tree/{GGUF_SHA}", fixture_json("hf_tree_qwen3_8b_gguf.json")
    )
    server.json(
        OLLAMA,
        "/v2/library/qwen3/manifests/8b",
        fixture_json("ollama_manifest_qwen3_8b.json"),
        headers={"Docker-Content-Digest": MANIFEST_DIGEST},
    )


def two_entry_catalog() -> Catalog:
    seed = {e.id: e for e in load_seed()}
    return Catalog([seed["qwen3-embedding-0.6b"], seed["qwen3-8b-gguf"]])


def test_refresh_fills_official_api_facts(app_ctx: AppContext, server: FakeServer) -> None:
    serve_fixtures(server)
    refresher = CatalogRefresher(
        app_ctx.console,
        server.client(app_ctx.console),
        hf_endpoint="https://huggingface.co",
        clock=lambda: "2026-12-15T10:00:00Z",
    )
    report = refresher.refresh(two_entry_catalog())
    assert report.failures == {}
    emb = report.catalog.get("qwen3-embedding-0.6b")
    assert emb.sha == EMB_SHA
    assert emb.retrieved_at == "2026-12-15T10:00:00Z"
    assert emb.parameters == 595_776_512
    assert emb.provenance["parameters"] == "official-api"
    assert emb.source.hf_object_id == "683f05dc98de733bf4c59f3d"
    assert emb.quantizations == ["BF16"]
    assert emb.architecture is not None
    assert emb.architecture.num_key_value_heads == 8
    assert not emb.architecture.has_auto_map
    weights = [f for f in emb.files or [] if f.path == "model.safetensors"]
    assert weights[0].sha256 == "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd"
    assert emb.repo_weights_bytes == 1_191_586_416
    assert emb.runtimes == ["vllm"]
    assert emb.provenance["runtimes"] == "estimated"
    assert all(f.path != "1_Pooling" for f in emb.files or [])  # directories dropped

    gguf = report.catalog.get("qwen3-8b-gguf")
    assert gguf.sha == GGUF_SHA
    assert gguf.quantizations == ["Q4_K_M", "Q8_0"]
    assert gguf.context_length == 40960
    assert gguf.license == "apache-2.0"
    assert gguf.license_url == f"https://huggingface.co/{GGUF}/blob/main/LICENSE"
    assert gguf.ollama_manifest is not None
    assert gguf.ollama_manifest.digest == MANIFEST_DIGEST
    assert gguf.ollama_manifest.model_layer is not None
    assert gguf.ollama_manifest.model_layer.size == 5_225_374_496
    assert gguf.runtimes == ["llama.cpp", "ollama"]

    kinds = {(c.entry_id, c.kind) for c in report.changes}
    # same commit as the seed prefix, size within the seed rounding: not a change
    assert not any(entry_id == "qwen3-embedding-0.6b" for entry_id, _ in kinds)
    assert ("qwen3-8b-gguf", "new-revision") in kinds
    assert ("qwen3-8b-gguf", "license") in kinds  # seed had no license (unverified)
    assert ("qwen3-8b-gguf", "ollama-digest") in kinds


def test_requests_carry_user_agent_and_pinned_paths(
    app_ctx: AppContext, server: FakeServer
) -> None:
    serve_fixtures(server)
    refresher = CatalogRefresher(
        app_ctx.console, server.client(app_ctx.console), hf_endpoint="https://huggingface.co"
    )
    refresher.refresh(two_entry_catalog())
    assert all(r.headers["User-Agent"] == USER_AGENT for r in server.requests)
    assert f"/api/models/{EMB}/tree/{EMB_SHA}" in server.paths_requested()
    tree_request = next(r for r in server.requests if "/tree/" in r.url.path)
    assert tree_request.url.params["recursive"] == "true"
    info_request = next(r for r in server.requests if r.url.path == f"/api/models/{EMB}")
    assert "safetensors" in info_request.url.params.get_list("expand[]")
    manifest = next(r for r in server.requests if r.url.host == OLLAMA)
    assert manifest.headers["Accept"] == "application/vnd.docker.distribution.manifest.v2+json"


def test_license_change_is_a_warning(app_ctx: AppContext, server: FakeServer) -> None:
    serve_fixtures(server)
    seed = {e.id: e for e in load_seed()}
    old = seed["qwen3-embedding-0.6b"].model_copy(update={"license": "mit"})
    refresher = CatalogRefresher(
        app_ctx.console, server.client(app_ctx.console), hf_endpoint="https://huggingface.co"
    )
    new = refresher.refresh_entry(old)
    changes = diff_entries(old, new)
    lic = [c for c in changes if c.kind == "license"]
    assert lic
    assert lic[0].warning
    assert lic[0].old == "mit"
    assert lic[0].new == "apache-2.0"


def test_refresh_catalog_writes_and_reports(
    app_ctx: AppContext,
    server: FakeServer,
    console_stream: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve_fixtures(server)
    old = two_entry_catalog()
    old.put(old.get("qwen3-embedding-0.6b").model_copy(update={"license": "mit"}))
    monkeypatch.setattr("local_ai_infra.models.service.load", lambda _ctx: old)
    report = refresh_catalog(app_ctx, client=server.client(app_ctx.console))
    assert refresh_exit_code(report) is ExitCode.OK
    assert catalog_path(app_ctx.paths).exists()
    out = console_stream.getvalue()
    assert "[WARN] license changed for qwen3-embedding-0.6b: mit -> apache-2.0" in out


def test_dry_run_writes_nothing(
    app_ctx: AppContext, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_fixtures(server)
    monkeypatch.setattr("local_ai_infra.models.service.load", lambda _ctx: two_entry_catalog())
    app_ctx.dry_run = True
    report = refresh_catalog(app_ctx, client=server.client(app_ctx.console))
    assert report.changes
    assert not catalog_path(app_ctx.paths).exists()
    assert not app_ctx.paths.state.exists() or not any(app_ctx.paths.state.rglob("*.json"))


def test_partial_failure_is_degraded(
    app_ctx: AppContext, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve_fixtures(server)
    server.add(HF, f"/api/models/{GGUF}", httpx.Response(500))
    monkeypatch.setattr("local_ai_infra.models.service.load", lambda _ctx: two_entry_catalog())
    report = refresh_catalog(app_ctx, client=server.client(app_ctx.console))
    assert report.refreshed == ["qwen3-embedding-0.6b"]
    assert "qwen3-8b-gguf" in report.failures
    assert refresh_exit_code(report) is ExitCode.DEGRADED
    saved = report.catalog.get("qwen3-8b-gguf")
    assert saved.sha is None  # previous facts kept


def test_all_failed_is_network(
    app_ctx: AppContext, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    server.add(HF, f"/api/models/{EMB}", boom)
    server.add(HF, f"/api/models/{GGUF}", boom)
    monkeypatch.setattr("local_ai_infra.models.service.load", lambda _ctx: two_entry_catalog())
    report = refresh_catalog(app_ctx, client=server.client(app_ctx.console))
    assert report.all_failed
    assert refresh_exit_code(report) is ExitCode.NETWORK
    assert not catalog_path(app_ctx.paths).exists()


def test_retries_on_429_then_succeeds(app_ctx: AppContext, server: FakeServer) -> None:
    sleeps: list[float] = []
    serve_fixtures(server)
    ok = server.routes[(HF, f"/api/models/{EMB}")]
    server.add(
        HF,
        f"/api/models/{EMB}",
        [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(503), ok],
    )
    client = HttpClient(app_ctx.console, sleep=sleeps.append, transport=server.transport())
    info = CatalogRefresher(
        app_ctx.console, client, hf_endpoint="https://huggingface.co"
    ).hub.model_info(EMB)
    assert info["sha"] == EMB_SHA
    assert sleeps == [7.0, 2.0]


def test_retries_exhausted_raise_network_error(app_ctx: AppContext, server: FakeServer) -> None:
    server.add(HF, "/api/models/o/r", httpx.Response(502))
    client = server.client(app_ctx.console)
    with pytest.raises(NetworkError, match="failed after 5 attempt"):
        client.get_json("https://huggingface.co/api/models/o/r")


def test_gated_access_denied_has_hint(app_ctx: AppContext, server: FakeServer) -> None:
    server.add(HF, "/api/models/o/r", httpx.Response(401))
    with pytest.raises(NetworkError) as info:
        server.client(app_ctx.console).get_json("https://huggingface.co/api/models/o/r")
    assert info.value.hint is not None
    assert "HF_TOKEN" in info.value.hint


def test_token_only_sent_to_hf_and_never_logged(
    app_ctx: AppContext, server: FakeServer, console_stream: io.StringIO
) -> None:
    token = "hf_" + "x" * 30
    serve_fixtures(server)
    refresher = CatalogRefresher(
        app_ctx.console,
        server.client(app_ctx.console, token=token),
        hf_endpoint="https://huggingface.co",
    )
    refresher.refresh(two_entry_catalog())
    hf_requests = [r for r in server.requests if r.url.host == HF]
    assert all(r.headers["Authorization"] == f"Bearer {token}" for r in hf_requests)
    assert all("Authorization" not in r.headers for r in server.requests if r.url.host == OLLAMA)
    assert token not in console_stream.getvalue()


def test_token_sources(app_ctx: AppContext) -> None:
    etc = app_ctx.paths.etc
    assert load_hf_token(etc, {"HF_TOKEN": "hf_env"}) == "hf_env"
    assert load_hf_token(etc, {}) is None
    (etc / "tokens").mkdir(parents=True)
    path = etc / "tokens" / "hf_token"
    path.write_text("hf_file\n")
    path.chmod(0o644)
    assert load_hf_token(etc, {}, app_ctx.console) == "hf_file"


def test_tree_pagination(app_ctx: AppContext, server: FakeServer) -> None:
    page2 = "https://huggingface.co/api/models/o/r/tree/" + "c" * 40 + "/page2"
    server.json(
        HF,
        "/api/models/o/r/tree/" + "c" * 40,
        [{"type": "file", "path": "a", "size": 1}],
        headers={"Link": f'<{page2}>; rel="next"'},
    )
    server.json(
        HF,
        "/api/models/o/r/tree/" + "c" * 40 + "/page2",
        [{"type": "file", "path": "b", "size": 2}],
    )
    refresher = CatalogRefresher(
        app_ctx.console, server.client(app_ctx.console), hf_endpoint="https://huggingface.co"
    )
    items = refresher.hub.tree("o/r", "c" * 40)
    assert [i["path"] for i in items] == ["a", "b"]


def test_search_flags_uncurated(app_ctx: AppContext, server: FakeServer) -> None:
    server.json(HF, "/api/models", fixture_json("hf_search_gguf.json"))
    refresher = CatalogRefresher(
        app_ctx.console, server.client(app_ctx.console), hf_endpoint="https://huggingface.co"
    )
    results = refresher.search("qwen3 8b", limit=5, catalog=two_entry_catalog())
    request = server.requests[-1]
    assert request.url.params["filter"] == "gguf"
    assert request.url.params["sort"] == "downloads"
    assert request.url.params["limit"] == "5"
    assert [(r.repo, r.curated) for r in results] == [
        (GGUF, True),
        ("someone/qwen3-8b-custom-GGUF", False),
    ]
    assert results[1].to_json()["note"] == "not curated"
    assert results[0].license == "apache-2.0"


def test_parse_architecture_nested_and_moe() -> None:
    config: dict[str, Any] = {
        "model_type": "x",
        "auto_map": {"AutoModel": "m.M"},
        "text_config": {
            "num_hidden_layers": 4,
            "num_attention_heads": 8,
            "num_key_value_heads": 2,
            "head_dim": 64,
            "n_routed_experts": 64,
            "num_experts_per_tok": 4,
            "layer_types": ["full_attention"] * 4,
            "sliding_window": True,
        },
    }
    arch = parse_architecture(config)
    assert arch.num_hidden_layers == 4
    assert arch.num_experts == 64
    assert arch.has_auto_map
    assert arch.model_type == "x"
    assert arch.sliding_window is None  # booleans are not sizes


def test_invalid_manifest_digest_rejected(app_ctx: AppContext, server: FakeServer) -> None:
    server.json(
        OLLAMA,
        "/v2/library/qwen3/manifests/8b",
        fixture_json("ollama_manifest_qwen3_8b.json"),
        headers={"Docker-Content-Digest": "sha256:../../etc"},
    )
    refresher = CatalogRefresher(
        app_ctx.console, server.client(app_ctx.console), hf_endpoint="https://huggingface.co"
    )
    with pytest.raises(NetworkError, match="invalid manifest digest"):
        refresher.ollama.manifest("qwen3:8b")


def test_diff_is_seed_aware() -> None:
    seed = {e.id: e for e in load_seed()}["qwen3.5-9b"]
    sha = seed.seed_sha + "0" * 28  # type: ignore[operator]
    refreshed = seed.model_copy(update={"sha": sha, "repo_weights_bytes": 19_311_000_000})
    assert diff_entries(seed, refreshed) == []
    moved = seed.model_copy(update={"sha": "f" * 40, "repo_weights_bytes": 25_000_000_000})
    assert [c.kind for c in diff_entries(seed, moved)] == ["new-revision", "size"]
    # once pinned, any size difference is reported
    pinned = refreshed.model_copy(update={"repo_weights_bytes": 19_311_000_001})
    assert [c.kind for c in diff_entries(refreshed, pinned)] == ["size"]
    unknown = seed.model_copy(update={"license": None, "gated": None})
    changes = diff_entries(unknown, refreshed)
    assert {c.kind: c.warning for c in changes} == {"license": False, "gated": False}
    relicensed = refreshed.model_copy(update={"license": "other", "license_name": "x"})
    (change,) = diff_entries(refreshed, relicensed)
    assert change.warning
    assert change.describe() == "qwen3.5-9b: license: apache-2.0 -> other (x)"


def test_gguf_repo_uses_base_model_config(app_ctx: AppContext, server: FakeServer) -> None:
    serve_fixtures(server)
    base_sha = "c" * 40
    server.json(HF, "/api/models/Qwen/Qwen3-8B", {"id": "Qwen/Qwen3-8B", "sha": base_sha})
    server.json(
        HF,
        f"/Qwen/Qwen3-8B/resolve/{base_sha}/config.json",
        {
            "num_hidden_layers": 36,
            "num_attention_heads": 32,
            "num_key_value_heads": 8,
            "head_dim": 128,
            "max_position_embeddings": 40960,
            "auto_map": {"x": "y"},
        },
    )
    refresher = CatalogRefresher(
        app_ctx.console, server.client(app_ctx.console), hf_endpoint="https://huggingface.co"
    )
    entry = refresher.refresh_entry({e.id: e for e in load_seed()}["qwen3-8b-gguf"], ollama=False)
    assert entry.architecture is not None
    assert entry.architecture.num_hidden_layers == 36
    assert not entry.architecture.has_auto_map  # GGUF runtimes never run repository code
    assert entry.provenance["architecture"] == "estimated"
    assert any("base model Qwen/Qwen3-8B@cccccccccccc" in n for n in entry.notes)
