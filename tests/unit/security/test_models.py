"""AI model checks: formats by magic bytes, custom code, HF scanner status, integrity."""

from __future__ import annotations

import hashlib
import json
import pickle
from pathlib import Path

from local_ai_infra.core.context import AppContext
from local_ai_infra.security import scan_models
from local_ai_infra.security.models_check import file_risk

from .conftest import Router, official_routes

SHA = "7ae557604adf67be50417f59c2c2f167def9a775"


def install(ctx: AppContext, files: dict[str, bytes], *, tamper: str | None = None) -> Path:
    base = ctx.paths.models / "Qwen" / "Qwen2.5-0.5B-Instruct" / SHA
    base.mkdir(parents=True)
    entries = []
    for rel, data in files.items():
        (base / rel).write_bytes(data)
        entries.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    if tamper:
        (base / tamper).write_bytes(b"X" * len(files[tamper]))
    lock = {
        "version": 1,
        "models": [
            {
                "id": "qwen",
                "source": "hf",
                "repo": "Qwen/Qwen2.5-0.5B-Instruct",
                "sha": SHA,
                "files": entries,
                "installed_at": "2026-12-01T00:00:00Z",
            }
        ],
    }
    ctx.paths.models_lock.parent.mkdir(parents=True, exist_ok=True)
    ctx.paths.models_lock.write_text(json.dumps(lock))
    return base


def test_file_risk_by_magic_not_extension(tmp_path: Path) -> None:
    disguised = tmp_path / "weights.safetensors"
    disguised.write_bytes(pickle.dumps({"a": 1}, protocol=4))
    assert file_risk(disguised, "weights.safetensors").risk == "high"
    gguf = tmp_path / "model.gguf"
    gguf.write_bytes(b"GGUF" + b"\x00" * 32)
    assert file_risk(gguf, "model.gguf").magic == "gguf"
    assert file_risk(gguf, "model.gguf").risk == "low"


def test_scan_models_safe_gguf(app_ctx: AppContext, router: Router) -> None:
    official_routes(router)
    install(app_ctx, {"model.gguf": b"GGUF" + b"\x00" * 64, "config.json": b"{}"})
    [report] = scan_models(app_ctx)
    data = report.to_dict()
    assert data["risk"] in ("low", "info")
    assert data["integrity"] == "ok"
    assert data["hf_scan"] in ("safe", "partial", "unknown")
    assert "llama.cpp" in data["parsers"]
    hf = [r for r in router.requests if r.url.host == "huggingface.co"]
    assert hf
    assert SHA in str(hf[0].url)


def test_scan_models_flags_pickle_custom_code_and_tampering(
    app_ctx: AppContext, router: Router
) -> None:
    official_routes(router)
    files = {
        "pytorch_model.bin": pickle.dumps([1, 2, 3], protocol=4),
        "config.json": json.dumps({"auto_map": {"AutoModel": "modeling_x.Model"}}).encode(),
        "modeling_x.py": b"import os\n",
    }
    install(app_ctx, files, tamper="modeling_x.py")
    [report] = scan_models(app_ctx, offline=True)
    data = report.to_dict()
    assert data["remote_code"] is True
    assert data["integrity"] == "failed"
    assert data["risk"] in ("high", "critical")
    assert any("pickle" in r for r in data["reasons"])
    assert router.requests == []  # offline: no Hugging Face request


def test_no_models(app_ctx: AppContext) -> None:
    assert scan_models(app_ctx, offline=True) == []
