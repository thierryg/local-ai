"""`local-ai models ...` through typer's CliRunner, relocated with LOCAL_AI_ROOT."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from local_ai_infra.cli.main import app
from tests.unit.models.conftest import HF, SHA_A, FakeServer, add_repo, fixture_json
from tests.unit.models.test_models_install import FILES, REPO

runner = CliRunner()


@pytest.fixture
def root(fake_root: Path, no_hf_token: None) -> Path:
    config = fake_root / "etc" / "local-ai" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("models:\n  min_free_disk_gib: 0\n")
    return fake_root


def run(*args: str) -> tuple[int, str, str]:
    result = runner.invoke(app, list(args))
    return result.exit_code, result.stdout, result.stderr


def test_list_json(root: Path) -> None:
    code, out, _ = run("--json", "models", "list", "--category", "reranker")
    assert code == 0
    data = json.loads(out)
    assert {m["id"] for m in data["models"]} == {
        "bge-reranker-v2-m3",
        "qwen3-reranker-0.6b",
        "jina-reranker-v3",
    }
    assert all(m["category"] == "reranker" for m in data["models"])


def test_list_human_and_bad_category(root: Path) -> None:
    code, _, err = run("models", "list")
    assert code == 0
    assert "catalog not refreshed yet" in err
    code, _, err = run("models", "list", "--category", "nope")
    assert code == 2
    assert "unknown category" in err


def test_inspect_shows_provenance_and_estimate(root: Path) -> None:
    code, out, _ = run(
        "--json", "models", "inspect", "gpt-oss-20b", "--vram-gib", "24", "--ram-gib", "64"
    )
    assert code == 0
    data = json.loads(out)
    assert data["entry"]["provenance"]["parameters"] == "official-card"
    assert data["estimate"]["is_estimate"] is True
    assert data["estimate"]["disclaimer"] == "estimate, not a guarantee"
    assert data["fit"]["verdict"] in {"fits-vram", "fits-vram+ram"}
    code, _, err = run("models", "inspect", "llama-3.1-8b-instruct")
    assert code == 0
    assert "[official-card]" in err
    assert "estimate, not a guarantee" in err


def test_inspect_unknown_id(root: Path) -> None:
    code, _, err = run("models", "inspect", "nope")
    assert code == 2
    assert "unknown model id" in err


def _serve_refresh(server: FakeServer, *, fail_gguf: bool = False) -> None:
    emb, emb_sha = "Qwen/Qwen3-Embedding-0.6B", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
    server.json(HF, f"/api/models/{emb}", fixture_json("hf_model_info_qwen3_embedding.json"))
    server.json(
        HF, f"/api/models/{emb}/tree/{emb_sha}", fixture_json("hf_tree_qwen3_embedding.json")
    )
    if fail_gguf:
        server.add(HF, "/api/models/Qwen/Qwen3-8B-GGUF", httpx.Response(503))


def test_refresh_dry_run_partial_failure_is_degraded(
    root: Path, patched_transport: FakeServer
) -> None:
    _serve_refresh(patched_transport, fail_gguf=True)
    code, _, err = run("models", "refresh", "--dry-run", "qwen3-embedding-0.6b", "qwen3-8b-gguf")
    assert code == 14
    assert "refresh failed for qwen3-8b-gguf" in err
    assert "no change since the previous catalog" in err
    assert "1 refreshed, 1 failed" in err
    assert not (root / "var" / "lib" / "local-ai" / "catalog" / "catalog.json").exists()


def test_refresh_writes_catalog(root: Path, patched_transport: FakeServer) -> None:
    _serve_refresh(patched_transport)
    code, out, _ = run("--json", "models", "refresh", "qwen3-embedding-0.6b")
    assert code == 0
    assert json.loads(out)["refreshed"] == ["qwen3-embedding-0.6b"]
    db = root / "var" / "lib" / "local-ai" / "catalog" / "catalog.json"
    entries = {e["id"]: e for e in json.loads(db.read_text())["entries"]}
    assert entries["qwen3-embedding-0.6b"]["sha"] == "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
    assert entries["qwen3-embedding-0.6b"]["provenance"]["sha"] == "official-api"
    code, out, _ = run("--json", "models", "list")
    assert code == 0


def test_refresh_all_failed_is_network(root: Path, patched_transport: FakeServer) -> None:
    code, _, err = run("models", "refresh", "qwen3-embedding-0.6b", "bge-m3")
    assert code == 9
    assert "0 refreshed, 2 failed" in err


def test_search_marks_uncurated(root: Path, patched_transport: FakeServer) -> None:
    patched_transport.json(HF, "/api/models", fixture_json("hf_search_gguf.json"))
    code, out, _ = run("--json", "models", "search", "qwen3")
    assert code == 0
    results = json.loads(out)["results"]
    assert results[1]["note"] == "not curated"


def test_install_verify_remove_cycle(root: Path, patched_transport: FakeServer) -> None:
    add_repo(patched_transport, REPO, SHA_A, FILES)
    code, out, err = run("--json", "models", "install", f"hf:{REPO}")
    assert code == 0, err
    assert json.loads(out)["installed"]["sha"] == SHA_A
    assert "not curated" in err
    code, out, _ = run("--json", "models", "list", "--installed")
    assert [m["id"] for m in json.loads(out)["models"]] == ["acme--tiny"]
    assert run("models", "verify")[0] == 0
    weights = root / "var/lib/local-ai/models/acme/tiny" / SHA_A / "model.safetensors"
    weights.write_bytes(b"tampered")
    code, _, err = run("models", "verify", "acme--tiny")
    assert code == 10
    code, _, err = run("models", "remove", "acme--tiny")
    assert code == 15  # confirmation required in non-interactive mode
    assert run("--yes", "models", "remove", "acme--tiny")[0] == 0
    assert not weights.exists()


def test_install_options_validation(root: Path) -> None:
    assert run("models", "install", "x", "--file", "*.gguf", "--quant", "Q4_K_M")[0] == 2
    assert run("models", "install", "x", "--source", "ftp")[0] == 2
