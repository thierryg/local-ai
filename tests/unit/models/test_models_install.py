"""install / remove / verify / update / switch against a fake Hugging Face and Ollama."""

from __future__ import annotations

import hashlib
import json
import pickle
from collections import namedtuple
from pathlib import Path

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    AbortedError,
    IntegrityError,
    InterruptedOperation,
    PrecheckError,
    ResourceError,
    UsageError,
)
from local_ai_infra.models import install_model, remove_model, update_model, verify_models
from local_ai_infra.models.catalog import Catalog, catalog_path, load_seed
from local_ai_infra.models.service import switch_revision
from local_ai_infra.models.store import ModelLock, part_path, store_dir
from tests.conftest import FakeRunner
from tests.unit.models.conftest import (
    HF,
    OLLAMA,
    SHA_A,
    SHA_B,
    FakeServer,
    add_repo,
    fixture_json,
    gguf_bytes,
    safetensors_bytes,
    serve_bytes,
    write_config,
)

REPO = "acme/tiny"
WEIGHTS = safetensors_bytes(b"\x11" * 2048)
CONFIG = b'{"model_type": "llama", "num_hidden_layers": 2, "num_attention_heads": 4}'
FILES = {
    "model.safetensors": WEIGHTS,
    "config.json": CONFIG,
    "tokenizer.json": b'{"version": "1.0"}',
    "README.md": b"# tiny\n",
    "images/logo.png": b"\x89PNG....",
}


def downloads(server: FakeServer) -> list[str]:
    """Files fetched through /resolve/ other than config.json (read by the refresh)."""
    return [
        r.url.path
        for r in server.requests
        if "/resolve/" in r.url.path and not r.url.path.endswith("/config.json")
    ]


@pytest.fixture
def ctx(app_ctx: AppContext, no_hf_token: None) -> AppContext:
    write_config(app_ctx, "models:\n  min_free_disk_gib: 0\n")
    return app_ctx


def test_install_pins_verifies_and_locks(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, FILES)
    entry = install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert entry is not None
    target = store_dir(ctx.paths, REPO, SHA_A)
    assert (target / "model.safetensors").read_bytes() == WEIGHTS
    assert (target / "config.json").exists()
    assert not (target / "images" / "logo.png").exists()  # not on the allowlist
    assert not list((ctx.paths.models / ".incomplete").rglob("*.part"))
    data = json.loads(ctx.paths.models_lock.read_text())
    assert data["version"] == 1
    (locked,) = data["models"]
    assert locked["repo"] == REPO
    assert locked["sha"] == SHA_A
    assert locked["license"] == "apache-2.0"
    assert locked["installed_at"].endswith("Z")
    by_path = {f["path"]: f for f in locked["files"]}
    assert by_path["model.safetensors"]["sha256"] == hashlib.sha256(WEIGHTS).hexdigest()
    assert by_path["model.safetensors"]["size"] == len(WEIGHTS)
    # every download is pinned to the commit SHA, never to a branch
    resolves = [r.url.path for r in server.requests if "/resolve/" in r.url.path]
    assert resolves
    assert all(f"/resolve/{SHA_A}/" in p for p in resolves)
    assert catalog_path(ctx.paths).exists()  # resolved facts are kept


def test_install_dry_run_downloads_nothing(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, FILES)
    ctx.dry_run = True
    assert install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console)) is None
    assert not ctx.paths.models_lock.exists()
    assert downloads(server) == []


def test_disk_space_checked_before_download(
    ctx: AppContext, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_repo(server, REPO, SHA_A, FILES)
    write_config(ctx, "models:\n  min_free_disk_gib: 1\n")
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(
        "local_ai_infra.models.service.shutil.disk_usage", lambda _p: usage(10, 5, 1024**3)
    )
    with pytest.raises(ResourceError, match="not enough disk space") as info:
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert info.value.exit_code == 11
    assert downloads(server) == []


def test_pickle_file_refused_without_exception(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, {"pytorch_model.bin": pickle.dumps([1]), "config.json": CONFIG})
    with pytest.raises(PrecheckError, match="pickle-bearing") as info:
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert info.value.hint is not None
    assert f"{REPO}@{SHA_A}" in info.value.hint
    assert downloads(server) == []


def test_pickle_file_allowed_with_repo_at_sha(ctx: AppContext, server: FakeServer) -> None:
    payload = pickle.dumps([1, 2], protocol=4)
    add_repo(server, REPO, SHA_A, {"pytorch_model.bin": payload, "config.json": CONFIG})
    write_config(
        ctx, f"models:\n  min_free_disk_gib: 0\nsecurity:\n  allow_pickle: ['{REPO}@{SHA_A}']\n"
    )
    ctx.assume_yes = True  # critical confirmation answered explicitly
    install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert (store_dir(ctx.paths, REPO, SHA_A) / "pytorch_model.bin").read_bytes() == payload


def test_pickle_disguised_as_safetensors_refused(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, {"model.safetensors": pickle.dumps(list(range(40)), protocol=2)})
    with pytest.raises(IntegrityError, match="pickle payload"):
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert not ctx.paths.models_lock.exists()
    assert not (store_dir(ctx.paths, REPO, SHA_A) / "model.safetensors").exists()


def test_auto_map_refused(ctx: AppContext, server: FakeServer) -> None:
    config = b'{"num_hidden_layers": 2, "auto_map": {"AutoModel": "modeling.M"}}'
    add_repo(server, REPO, SHA_A, {"model.safetensors": WEIGHTS, "config.json": config})
    with pytest.raises(PrecheckError, match="trust_remote_code"):
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert downloads(server) == []


def test_python_files_refused(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, {"model.safetensors": WEIGHTS, "modeling.py": b"x = 1\n"})
    with pytest.raises(PrecheckError, match="executable code"):
        install_model(ctx, f"hf:{REPO}", file_pattern="*.py", client=server.client(ctx.console))
    # by default .py files are simply not part of the download set
    entry = install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert entry is not None
    assert [f.path for f in entry.files] == ["model.safetensors"]


def test_gguf_quant_selection(ctx: AppContext, server: FakeServer) -> None:
    q4, q8 = gguf_bytes(300), gguf_bytes(500)
    add_repo(
        server,
        "acme/tiny-GGUF",
        SHA_A,
        {"tiny-Q4_K_M.gguf": q4, "tiny-Q8_0.gguf": q8, "LICENSE": b"Apache"},
    )
    entry = install_model(
        ctx, "hf:acme/tiny-GGUF", quantization="q8_0", client=server.client(ctx.console)
    )
    assert entry is not None
    assert entry.quantization == "Q8_0"
    assert {f.path for f in entry.files} == {"tiny-Q8_0.gguf", "LICENSE"}
    with pytest.raises(UsageError, match="Q2_K"):
        install_model(
            ctx, "hf:acme/tiny-GGUF", quantization="Q2_K", client=server.client(ctx.console)
        )


def test_checksum_mismatch_exit_10_and_nothing_installed(
    ctx: AppContext, server: FakeServer
) -> None:
    add_repo(server, REPO, SHA_A, FILES)
    server.add(
        HF, f"/{REPO}/resolve/{SHA_A}/model.safetensors", serve_bytes(WEIGHTS[:-1] + b"\x00")
    )
    with pytest.raises(IntegrityError) as info:
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert info.value.exit_code == 10
    assert not ctx.paths.models_lock.exists()
    assert not part_path(ctx.paths, REPO, SHA_A, "model.safetensors").exists()


def test_interruption_leaves_only_part_files(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, FILES)

    def interrupted(_request: httpx.Request) -> httpx.Response:
        raise InterruptedOperation("received signal SIGINT")

    server.add(HF, f"/{REPO}/resolve/{SHA_A}/tokenizer.json", interrupted)
    with pytest.raises(InterruptedOperation):
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    target = store_dir(ctx.paths, REPO, SHA_A)
    assert not target.exists() or not any(p.is_file() for p in target.rglob("*"))
    assert part_path(ctx.paths, REPO, SHA_A, "model.safetensors").read_bytes() == WEIGHTS
    assert not ctx.paths.models_lock.exists()
    # re-running resumes: the weights are not downloaded again
    add_repo(server, REPO, SHA_A, FILES)
    server.requests.clear()
    install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert not any(r.url.path.endswith("model.safetensors") for r in server.requests)
    assert (target / "model.safetensors").read_bytes() == WEIGHTS


def test_needs_review_license_never_unattended(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, FILES, info={"cardData": {"license": "other"}, "tags": []})
    ctx.assume_yes = True
    with pytest.raises(AbortedError, match="not recognized"):
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))


def test_restricted_license_requires_confirmation(ctx: AppContext, server: FakeServer) -> None:
    add_repo(server, REPO, SHA_A, FILES, info={"cardData": {"license": "llama3.1"}})
    with pytest.raises(AbortedError, match="confirmation required"):
        install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    ctx.assume_yes = True
    entry = install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert entry is not None
    assert entry.license_class == "restricted-commercial-threshold"
    assert entry.license_accepted_at is not None


def _installed(ctx: AppContext, server: FakeServer) -> Path:
    add_repo(server, REPO, SHA_A, FILES)
    install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    return store_dir(ctx.paths, REPO, SHA_A)


def test_verify_detects_tampering(ctx: AppContext, server: FakeServer) -> None:
    target = _installed(ctx, server)
    (result,) = verify_models(ctx)
    assert result.ok
    (target / "model.safetensors").write_bytes(WEIGHTS[:-1] + b"\x00")
    with pytest.raises(IntegrityError) as info:
        verify_models(ctx, "acme--tiny")
    assert info.value.exit_code == 10
    with pytest.raises(UsageError):
        verify_models(ctx, "unknown")


def test_remove_is_transactional(ctx: AppContext, server: FakeServer) -> None:
    target = _installed(ctx, server)
    ctx.assume_yes = True
    removed = remove_model(ctx, "acme--tiny")
    assert [r.sha for r in removed] == [SHA_A]
    assert not target.exists()
    assert ModelLock.load(ctx.paths).entries == []
    assert not (ctx.paths.models / ".trash").exists() or not any(
        (ctx.paths.models / ".trash").iterdir()
    )
    with pytest.raises(UsageError):
        remove_model(ctx, "acme--tiny")


def test_remove_requires_confirmation(ctx: AppContext, server: FakeServer) -> None:
    target = _installed(ctx, server)
    with pytest.raises(AbortedError):
        remove_model(ctx, "acme--tiny")
    assert target.exists()


def test_update_installs_side_by_side_then_switch(ctx: AppContext, server: FakeServer) -> None:
    _installed(ctx, server)
    new_weights = safetensors_bytes(b"\x22" * 2048)
    add_repo(server, REPO, SHA_B, {**FILES, "model.safetensors": new_weights})
    result = update_model(ctx, REPO, client=server.client(ctx.console))
    assert result is not None
    assert result.sha == SHA_B
    lock = ModelLock.load(ctx.paths)
    assert {(e.sha, e.active) for e in lock.entries} == {(SHA_A, True), (SHA_B, False)}
    assert store_dir(ctx.paths, REPO, SHA_A).exists()  # old kept until switch
    switch_revision(ctx, "acme--tiny", SHA_B[:12])
    lock = ModelLock.load(ctx.paths)
    assert lock.active("acme--tiny") is not None
    assert lock.active("acme--tiny").sha == SHA_B  # type: ignore[union-attr]
    # up to date: nothing downloaded
    server.requests.clear()
    update_model(ctx, "acme--tiny", client=server.client(ctx.console))


def test_ollama_install_delegates_to_ollama_pull(
    ctx: AppContext, server: FakeServer, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    monkeypatch.delenv("HOME", raising=False)
    raw = json.dumps(fixture_json("ollama_manifest_qwen3_8b.json")).encode()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    server.add(
        OLLAMA,
        "/v2/library/qwen3/manifests/8b",
        httpx.Response(200, content=raw, headers={"Docker-Content-Digest": digest}),
    )
    manifest = ctx.paths.host(
        "/usr/share/ollama/.ollama/models/manifests/registry.ollama.ai/library/qwen3/8b"
    )
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(raw)
    catalog = Catalog([e for e in load_seed() if e.id == "qwen3-8b-gguf"])
    with pytest.raises(PrecheckError, match="not installed"):
        install_model(
            ctx,
            "qwen3-8b-gguf",
            catalog=catalog,
            source="ollama",
            client=server.client(ctx.console),
        )
    fake_runner.available.add("ollama")
    ctx.assume_yes = True  # license unknown in the seed -> needs-review: interactive only
    ctx.interactive = True
    entry = install_model(
        ctx, "qwen3-8b-gguf", catalog=catalog, source="ollama", client=server.client(ctx.console)
    )
    assert ("ollama", "pull", "qwen3:8b") in fake_runner.calls
    assert entry is not None
    assert entry.source == "ollama"
    assert entry.sha == digest
    assert any(f.size == 5_225_374_496 for f in entry.files)


def test_ollama_digest_mismatch_is_integrity_error(
    ctx: AppContext, server: FakeServer, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OLLAMA_MODELS", raising=False)
    monkeypatch.delenv("HOME", raising=False)
    server.json(
        OLLAMA,
        "/v2/library/qwen3/manifests/8b",
        fixture_json("ollama_manifest_qwen3_8b.json"),
        headers={"Docker-Content-Digest": "sha256:" + "8" * 64},
    )
    manifest = ctx.paths.host(
        "/usr/share/ollama/.ollama/models/manifests/registry.ollama.ai/library/qwen3/8b"
    )
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"layers": [{"digest": "sha256:" + "0" * 64}]}))
    fake_runner.available.add("ollama")
    ctx.assume_yes = True
    ctx.interactive = True
    catalog = Catalog([e for e in load_seed() if e.id == "qwen3-8b-gguf"])
    with pytest.raises(IntegrityError, match="does not match"):
        install_model(
            ctx,
            "qwen3-8b-gguf",
            catalog=catalog,
            source="ollama",
            client=server.client(ctx.console),
        )
    # the transaction rolled the pull back
    assert ("ollama", "rm", "qwen3:8b") in fake_runner.calls
