"""``local-ai models import``: local models (fine-tuned, converted) copied from the import
directory into the verified store, recorded in models.lock (source "local")."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from local_ai_infra.cli.main import app
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import PrecheckError, UsageError
from local_ai_infra.models import importer
from local_ai_infra.models.store import ModelLock


def _drop(ctx: AppContext, rel: str, data: bytes = b"GGUF" + b"\0" * 60) -> Path:
    path = importer.import_dir(ctx) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_import_gguf_records_lock(app_ctx: AppContext) -> None:
    src = _drop(app_ctx, "mine.Q4_K_M.gguf")
    entry = importer.import_model(app_ctx, src, name="mine", license_id="apache-2.0",
                                  base_model="Qwen/Qwen3-8B")  # fmt: skip
    assert entry is not None
    assert entry.source == "local"
    assert entry.base_model == "Qwen/Qwen3-8B"
    assert entry.quantization == "Q4_K_M"
    stored = Path(entry.store_path or "") / "mine.Q4_K_M.gguf"
    assert stored.read_bytes() == src.read_bytes()
    assert stored.is_relative_to(app_ctx.paths.models)
    lock = ModelLock.load(app_ctx.paths)
    assert lock.active("mine") is not None
    assert entry.files[0].sha256 == hashlib.sha256(src.read_bytes()).hexdigest()


def test_import_refusals(app_ctx: AppContext, tmp_path: Path) -> None:
    src = _drop(app_ctx, "a.gguf")
    with pytest.raises(UsageError, match="license is required"):
        importer.import_model(app_ctx, src, name="a")
    with pytest.raises(UsageError, match="invalid name"):
        importer.import_model(app_ctx, src, name="../x", license_id="mit")
    outside = tmp_path / "out.gguf"
    outside.write_bytes(b"GGUF")
    with pytest.raises(UsageError, match="outside the import directory"):
        importer.import_model(app_ctx, outside, name="o", license_id="mit")
    link = importer.import_dir(app_ctx) / "link.gguf"
    link.symlink_to(outside)
    with pytest.raises(UsageError, match="symbolic link"):
        importer.import_model(app_ctx, link, name="l", license_id="mit")
    _drop(app_ctx, "pk/model.bin", b"x")
    _drop(app_ctx, "pk/model.safetensors", b"x")
    with pytest.raises(PrecheckError, match="pickle"):
        importer.plan_import(app_ctx, importer.import_dir(app_ctx) / "pk")
    _drop(app_ctx, "code/model.safetensors", b"x")
    _drop(app_ctx, "code/config.json", json.dumps({"auto_map": {"a": "b"}}).encode())
    with pytest.raises(PrecheckError, match="auto_map"):
        importer.plan_import(app_ctx, importer.import_dir(app_ctx) / "code")
    with pytest.raises(UsageError, match="accept-license"):
        importer.import_model(app_ctx, src, name="a", license_id="llama3.1")
    assert ModelLock.load(app_ctx.paths).entries == []


def test_import_safetensors_dir_keeps_allowed_files(app_ctx: AppContext) -> None:
    _drop(app_ctx, "st/model.safetensors", b"x" * 10)
    _drop(app_ctx, "st/config.json", b"{}")
    _drop(app_ctx, "st/notes.exe", b"MZ")
    plan = importer.plan_import(app_ctx, importer.import_dir(app_ctx) / "st")
    names = {p.name for p in plan.files}
    assert {"model.safetensors", "config.json"} <= names
    assert "notes.exe" not in names


def test_cli_import_and_dry_run(fake_root: Path) -> None:
    config = fake_root / "etc" / "local-ai" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("models:\n  min_free_disk_gib: 0\n")
    src = fake_root / "var" / "lib" / "local-ai" / "import" / "m.gguf"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"GGUF" + b"\0" * 12)
    runner = CliRunner()
    dry = runner.invoke(app, ["--dry-run", "--json", "models", "import", str(src), "--name", "m",
                              "--license", "mit"])  # fmt: skip
    assert dry.exit_code == 0, dry.output
    assert json.loads(dry.stdout)["imported"] is None
    done = runner.invoke(app, ["--json", "models", "import", str(src), "--name", "m",
                               "--license", "mit"])  # fmt: skip
    assert done.exit_code == 0, done.output
    assert json.loads(done.stdout)["imported"]["source"] == "local"
    missing = runner.invoke(app, ["models", "import", str(src), "--name", "m2"])
    assert missing.exit_code != 0
