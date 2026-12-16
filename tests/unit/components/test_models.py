"""Model updates: Hugging Face commits after the pinned SHA, license change, Ollama digest,
disk planning and a side-by-side apply that keeps the previous revision."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from local_ai_infra.components import updates
from local_ai_infra.components.cache import CheckCache
from local_ai_infra.components.model import Status
from local_ai_infra.components.models import ModelComponent, backup_tag, model_components
from local_ai_infra.components.sources import Sources
from local_ai_infra.configstore import config_header
from local_ai_infra.core.context import AppContext
from local_ai_infra.models import install_model
from local_ai_infra.models.store import LockedFile, LockEntry, ModelLock, store_dir
from tests.conftest import FakeRunner
from tests.unit.components.test_updates import Job
from tests.unit.models.conftest import (
    HF,
    OLLAMA,
    SHA_A,
    SHA_B,
    FakeServer,
    add_repo,
    fixture_json,
    no_hf_token,
    patched_transport,
    safetensors_bytes,
    server,
    write_config,
)

REPO = "acme/tiny"
OLD = {
    "model.safetensors": safetensors_bytes(b"\x11" * 2048),
    "config.json": b'{"model_type": "llama", "num_hidden_layers": 2, "num_attention_heads": 4}',
    "README.md": b"# tiny\nlicense: apache-2.0\n",
}
NEW = {
    **OLD,
    "model.safetensors": safetensors_bytes(b"\x22" * 4096),
    "README.md": b"# tiny\nlicense: mit\nFixed the chat template.\n",
}


@pytest.fixture
def ctx(app_ctx: AppContext, no_hf_token: None) -> AppContext:
    managed_config(app_ctx, "models:\n  min_free_disk_gib: 0\n")
    return app_ctx


def managed_config(ctx: AppContext, text: str) -> None:
    """config.yaml written by local-ai (recorded as managed), settings reloaded."""
    with ctx.transaction("test-config") as tx:
        tx.mkdir(ctx.paths.config_file.parent)
        tx.write_file(ctx.paths.config_file, (config_header() + text).encode(), mode=0o640)
    write_config(ctx, config_header() + text)


def _installed(ctx: AppContext, server: FakeServer) -> LockEntry:
    add_repo(server, REPO, SHA_A, OLD)
    entry = install_model(ctx, f"hf:{REPO}", client=server.client(ctx.console))
    assert entry is not None
    return entry


def _new_revision(server: FakeServer) -> None:
    add_repo(
        server, REPO, SHA_B, NEW, info={"cardData": {"license": "mit"}, "tags": ["license:mit"]}
    )
    commits = [
        {
            "id": SHA_B,
            "title": "Security fix: chat template prompt injection",
            "date": "2026-12-10T00:00:00Z",
        },
        {"id": SHA_A, "title": "initial", "date": "2026-01-01T00:00:00Z"},
    ]
    server.json(HF, f"/api/models/{REPO}/commits/main", commits)


def _sources(ctx: AppContext, server: FakeServer) -> Sources:
    return Sources(ctx.console, hf_client=server.client(ctx.console), transport=server.transport())


def test_hf_commits_after_pin_license_change_and_diff(ctx: AppContext, server: FakeServer) -> None:
    entry = _installed(ctx, server)
    comp = ModelComponent(entry)
    server.json(HF, f"/api/models/{REPO}/commits/main", [{"id": SHA_A, "title": "initial"}])
    assert comp.check(ctx, _sources(ctx, server)) == []  # nothing after the pin yet
    _new_revision(server)
    (cand,) = comp.check(ctx, _sources(ctx, server))
    assert cand.version == SHA_B
    assert cand.pin == {"revision": SHA_B}
    assert cand.integrity.kind == "hf-lfs-sha256"
    assert cand.integrity.verified
    assert (
        cand.integrity.values["model.safetensors"]
        == hashlib.sha256(NEW["model.safetensors"]).hexdigest()
    )
    assert sorted(cand.files_changed) == ["README.md", "model.safetensors"]
    assert cand.size_bytes == len(NEW["model.safetensors"]) + len(NEW["README.md"])
    assert cand.size_delta == sum(map(len, NEW.values())) - sum(map(len, OLD.values()))
    assert cand.license_old == "apache-2.0"
    assert cand.license_new == "mit"
    assert cand.license_changed
    assert cand.security
    assert "chat template prompt injection" in cand.changelog
    assert "+Fixed the chat template." in cand.readme_diff
    assert f"https://huggingface.co/{REPO}/commit/{SHA_B}" in cand.provenance


def test_plan_refuses_when_disk_is_short(ctx: AppContext, server: FakeServer) -> None:
    entry = _installed(ctx, server)
    _new_revision(server)

    comp = ModelComponent(entry)
    cand = comp.check(ctx, _sources(ctx, server))
    CheckCache.for_paths(ctx.paths).save(
        {
            comp.id: Status(
                comp.id,
                comp.name,
                "models",
                "managed",
                comp.current(ctx),
                cand,
                checked_at="2026-12-15T00:00:00Z",
            )
        }
    )
    plan = updates.plan_update(ctx, comp.id)
    assert plan.allowed, plan.blockers
    assert plan.needs_license_acceptance
    assert plan.disk["keeps_previous"]
    assert plan.disk["need"] == len(NEW["model.safetensors"]) + len(NEW["README.md"])
    managed_config(ctx, "models:\n  min_free_disk_gib: 1000000\n")
    short = updates.plan_update(ctx, comp.id)
    assert not short.allowed
    assert "not enough disk space" in short.blockers[0]
    assert "GiB to download" in short.blockers[0]


def test_hf_update_side_by_side_then_active(
    ctx: AppContext, server: FakeServer, patched_transport: FakeServer
) -> None:
    entry = _installed(ctx, server)
    _new_revision(server)
    comp = ModelComponent(entry)

    CheckCache.for_paths(ctx.paths).save(
        {
            comp.id: Status(
                comp.id,
                comp.name,
                "models",
                "managed",
                comp.current(ctx),
                comp.check(ctx, _sources(ctx, server)),
                checked_at="2026-12-15T00:00:00Z",
            )
        }
    )
    ctx.assume_yes = True
    plan = updates.plan_update(ctx, comp.id)

    result = updates.apply_update(
        ctx,
        plan,
        Job(),
        actor="alice",
        reason="",
        accept_license=True,
        health_timeout=0.05,
        sleep=lambda _s: None,
        post_update=None,
    )
    assert result["to"] == SHA_B
    lock = ModelLock.load(ctx.paths)
    active = lock.active(entry.id)
    assert active is not None
    assert active.sha == SHA_B
    # the previous revision stays on disk
    assert (store_dir(ctx.paths, REPO, SHA_A) / "model.safetensors").exists()
    assert (store_dir(ctx.paths, REPO, SHA_B) / "model.safetensors").exists()
    assert f"{SHA_B}" in ctx.paths.config_file.read_text()  # components.model_revisions


def _ollama_entry(ctx: AppContext, digest: str) -> LockEntry:
    entry = LockEntry(
        id="qwen3-8b-gguf",
        source="ollama",
        repo="qwen3:8b",
        sha=digest,
        files=[LockedFile(path="application/vnd.ollama.image.model", size=1, sha256="4" * 64)],
        license="apache-2.0",
        installed_at="2026-01-01T00:00:00Z",
    )
    lock = ModelLock.load(ctx.paths)
    lock.upsert(entry)
    with ctx.transaction("t") as tx:
        lock.save(tx)
    return entry


def test_ollama_digest_change(ctx: AppContext, server: FakeServer) -> None:
    raw = json.dumps(fixture_json("ollama_manifest_qwen3_8b.json")).encode()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    server.add(
        OLLAMA,
        "/v2/library/qwen3/manifests/8b",
        httpx.Response(200, content=raw, headers={"docker-content-digest": digest}),
    )
    same = ModelComponent(_ollama_entry(ctx, digest))
    assert same.check(ctx, _sources(ctx, server)) == []
    comp = ModelComponent(_ollama_entry(ctx, "sha256:" + "9" * 64))
    (cand,) = comp.check(ctx, _sources(ctx, server))
    assert cand.version == digest
    assert cand.integrity.kind == "ollama-manifest"
    assert cand.integrity.values["manifest"] == digest
    assert cand.integrity.values["application/vnd.ollama.image.model"] == "sha256:" + "4" * 64
    assert "application/vnd.ollama.image.model" not in cand.files_changed  # same layer
    assert "https://ollama.com/library/qwen3:8b" in cand.provenance
    assert backup_tag("qwen3:8b") == "qwen3:8b-lai-prev"


def test_ollama_apply_keeps_backup_tag(
    ctx: AppContext, server: FakeServer, fake_runner: FakeRunner
) -> None:
    raw = json.dumps(fixture_json("ollama_manifest_qwen3_8b.json")).encode()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    server.add(OLLAMA, "/v2/library/qwen3/manifests/8b", httpx.Response(200, content=raw))
    comp = ModelComponent(_ollama_entry(ctx, "sha256:" + "9" * 64))

    CheckCache.for_paths(ctx.paths).save(
        {
            comp.id: Status(
                comp.id,
                comp.name,
                "models",
                "managed",
                comp.current(ctx),
                comp.check(ctx, _sources(ctx, server)),
                checked_at="2026-12-15T00:00:00Z",
            )
        }
    )
    fake_runner.available.add("ollama")

    updates.apply_update(
        ctx,
        updates.plan_update(ctx, comp.id),
        Job(),
        actor="a",
        reason="",
        health_timeout=0.05,
        sleep=lambda _s: None,
        post_update=None,
    )
    assert ("ollama", "cp", "qwen3:8b", "qwen3:8b-lai-prev") in fake_runner.calls
    assert ("ollama", "pull", "qwen3:8b") in fake_runner.calls
    active = ModelLock.load(ctx.paths).active("qwen3-8b-gguf")
    assert active is not None
    assert active.sha == digest
    assert len(active.files) == 4


def test_registry_lists_installed_models(ctx: AppContext) -> None:
    assert model_components(ctx) == []
    _ollama_entry(ctx, "sha256:" + "9" * 64)
    (comp,) = model_components(ctx)
    assert comp.id == "model:qwen3-8b-gguf"
    assert comp.config_key == "components.model_revisions.qwen3-8b-gguf"


__all__ = ["no_hf_token", "patched_transport", "server"]  # fixtures re-exported for pytest
