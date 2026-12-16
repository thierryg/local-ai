"""LoRA adapters (models/adapters.py): inspection (PEFT, GGUF), base compatibility, hashes,
serving plan per runtime (llama.cpp models.ini, vLLM argv), API front routes, CLI."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from local_ai_infra.cli.main import app
from local_ai_infra.configstore import _with_settings
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, IntegrityError, UsageError
from local_ai_infra.models import adapters as ad
from local_ai_infra.models.importer import import_dir
from local_ai_infra.runtimes.base import ServedModel
from local_ai_infra.runtimes.llamacpp import LlamaCpp
from local_ai_infra.settings import Settings

SHA = "c" * 40


def gguf_bytes(meta: dict[str, Any]) -> bytes:
    """A minimal GGUF v3 header (no tensors) with string/float/uint32 values."""
    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(meta))
    for key, value in meta.items():
        raw = key.encode()
        out += struct.pack("<Q", len(raw)) + raw
        if isinstance(value, str):
            data = value.encode()
            out += struct.pack("<IQ", 8, len(data)) + data
        elif isinstance(value, float):
            out += struct.pack("<If", 6, value)
        else:
            out += struct.pack("<II", 4, value)
    return out


def make_gguf(path: Path, **extra: Any) -> Path:
    meta = {"general.type": "adapter", "adapter.type": "lora", "general.architecture": "qwen3",
            "adapter.lora.alpha": 32.0, **extra}  # fmt: skip
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gguf_bytes(meta))
    return path


def make_peft(directory: Path, base: str = "Qwen/Qwen3-8B", rank: int = 16) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    config = {"peft_type": "LORA", "r": rank, "lora_alpha": 32,
              "target_modules": ["q_proj", "v_proj"], "base_model_name_or_path": base}  # fmt: skip
    (directory / "adapter_config.json").write_text(json.dumps(config))
    (directory / "adapter_model.safetensors").write_bytes(b"\0" * 64)
    return directory


def settings_with(adapters: list[dict[str, Any]], runtime: str = "llama.cpp") -> Settings:
    return Settings.model_validate(
        {
            "runtimes": {"default": runtime},
            "models": {
                "selected": [{"id": "qwen3-8b-gguf", "alias": "qwen3-8b"}],
                "adapters": adapters,
            },
        }
    )


def entry(name: str = "sql", **kw: Any) -> dict[str, Any]:
    return {"name": name, "base": "qwen3-8b", "format": "gguf", "path": f"/m/{name}.gguf",
            "files": {f"{name}.gguf": "a" * 64}, "attached": True, **kw}  # fmt: skip


# -- inspection ---------------------------------------------------------------------------
def test_read_peft_config(tmp_path: Path) -> None:
    info = ad.inspect(make_peft(tmp_path / "a"), "peft")
    assert (info.rank, info.alpha, info.base_model) == (16, 32.0, "Qwen/Qwen3-8B")
    assert info.target_modules == ("q_proj", "v_proj")
    assert set(info.files) == {"adapter_config.json", "adapter_model.safetensors"}
    (tmp_path / "b").mkdir()
    with pytest.raises(UsageError, match="not a PEFT adapter"):
        ad.read_peft_config(tmp_path / "b")


def test_read_gguf_adapter(tmp_path: Path) -> None:
    path = make_gguf(tmp_path / "x.gguf", **{"general.base_model.0.name": "Qwen3 8B"})
    info = ad.inspect(path, "gguf")
    assert info.architecture == "qwen3"
    assert info.alpha == 32.0
    assert list(info.files) == ["x.gguf"]
    model = tmp_path / "m.gguf"
    model.write_bytes(gguf_bytes({"general.type": "model", "general.architecture": "qwen3"}))
    with pytest.raises(UsageError, match="not a GGUF LoRA adapter"):
        ad.read_gguf_adapter(model)
    (tmp_path / "bad.gguf").write_bytes(b"GGML")
    with pytest.raises(UsageError, match="not a GGUF file"):
        ad.read_gguf_metadata(tmp_path / "bad.gguf")
    (tmp_path / "short.gguf").write_bytes(b"GGUF\3\0")
    with pytest.raises(UsageError, match="truncated"):
        ad.read_gguf_metadata(tmp_path / "short.gguf")


def test_symlinks_refused_and_verify(tmp_path: Path) -> None:
    real = make_gguf(tmp_path / "real.gguf")
    link = tmp_path / "link.gguf"
    link.symlink_to(real)
    with pytest.raises(UsageError, match="symlink"):
        ad.hash_files(link, "gguf")
    info = ad.inspect(real, "gguf")
    adapter = ad.AdapterSettings(name="x", base="b", format="gguf", path=str(real),
                                 files=info.files)  # fmt: skip
    assert ad.verify(adapter) == []
    real.write_bytes(real.read_bytes() + b"x")
    assert "mismatch" in ad.verify(adapter)[0]


def test_base_mismatch_refused() -> None:
    info = ad.AdapterInfo("peft", base_model="meta-llama/Llama-3.1-8B")
    with pytest.raises(UsageError, match="trained on"):
        ad.check_base(info, base_repo="Qwen/Qwen3-8B-GGUF")
    ad.check_base(
        ad.AdapterInfo("peft", base_model="Qwen/Qwen3-8B"), base_repo="Qwen/Qwen3-8B-GGUF"
    )
    with pytest.raises(UsageError, match="architecture"):
        ad.check_base(ad.AdapterInfo("gguf", architecture="llama"), base_repo=None,
                      base_architecture="qwen3")  # fmt: skip


def test_parse_source_requires_full_commit() -> None:
    assert ad.parse_source(f"hf:org/repo@{SHA}") == ("org/repo", SHA)
    assert ad.parse_source("/srv/x") is None
    for bad in ("hf:org/repo", "hf:org/repo@main", "hf:org/repo@abc123", f"hf:../x@{SHA}"):
        with pytest.raises(UsageError, match="invalid source"):
            ad.parse_source(bad)


# -- serving plan --------------------------------------------------------------------------
def test_routes_mounts_and_permissions() -> None:
    settings = settings_with([entry("sql", scale=0.5, allowed_groups=["data"]),
                              entry("legal", attached=False)])  # fmt: skip
    routes = ad.routes(settings)
    assert list(routes) == ["qwen3-8b+sql"]
    route = routes["qwen3-8b+sql"]
    assert (route.base, route.runtime) == ("qwen3-8b", "llama.cpp")
    assert route.lora_field() == [{"id": 0, "scale": 0.5}]
    assert route.permits("bob", ["data"])
    assert not route.permits("bob", ["sales"])
    assert not route.permits(None, [])
    assert ad.lora_ini_lines(ad.mounts(settings, "llama.cpp")["qwen3-8b"]) == [
        "lora = /m/sql.gguf",
        "lora-init-without-apply = true",
    ]


def test_llamacpp_models_ini_carries_adapters() -> None:
    settings = settings_with([entry("sql")])
    model = ServedModel("qwen3-8b", (Path("/m/q.gguf"),))
    text = LlamaCpp().render_presets([model], ad.mounts(settings, "llama.cpp"))
    assert "lora = /m/sql.gguf" in text
    assert "lora-init-without-apply = true" in text


def test_vllm_args() -> None:
    items = [ad.AdapterMount("sql", "q+sql", "/m/sql", 1.0, 64)]
    volumes, args = ad.vllm_args(items, [])
    assert volumes == ["--volume=/m/sql:/adapters/sql:ro"]
    assert args == ["--enable-lora", "--max-loras", "1", "--max-lora-rank", "64",
                    "--lora-modules", "q+sql=/adapters/sql"]  # fmt: skip
    _, args = ad.vllm_args(items, ["--max-lora-rank", "128"])
    assert "--max-lora-rank" not in args
    assert ad.vllm_lora_rank([None]) == 16
    assert ad.vllm_lora_rank([17]) == 32
    with pytest.raises(ConfigError):
        ad.vllm_lora_rank([600])


def test_check_settings_runtime_and_format() -> None:
    ad.check_settings(settings_with([entry()]))
    with pytest.raises(ConfigError, match="serves gguf"):
        ad.check_settings(settings_with([entry(format="peft", path="/m/dir")]))
    with pytest.raises(ConfigError, match="not managed"):
        ad.check_settings(settings_with([entry()], runtime="ollama"))
    with pytest.raises(ConfigError, match="already used"):
        ad.check_settings(settings_with([entry("a", expose_as="qwen3-8b")]))
    with pytest.raises(ValueError, match="base"):
        settings_with([entry(base="unknown-model")])


def test_check_vllm_rank() -> None:
    settings = settings_with([entry(format="peft", path="/m/dir", rank=64)], runtime="vllm")
    ad.check_vllm_rank(settings, ["--max-lora-rank", "64"])
    with pytest.raises(ConfigError, match="smaller"):
        ad.check_vllm_rank(settings, ["--max-lora-rank", "16"])


def test_verify_attached_detects_tampering(tmp_path: Path) -> None:
    path = make_gguf(tmp_path / "sql.gguf")
    files = ad.hash_files(path, "gguf")
    settings = settings_with([entry(path=str(path), files=files)])
    ad.verify_attached(settings)
    path.write_bytes(b"GGUF tampered")
    with pytest.raises(IntegrityError):
        ad.verify_attached(settings)


def test_config_files_round_trip() -> None:
    settings = settings_with([entry()])
    files = ad.config_files("models:\n  selected:\n  - id: qwen3-8b-gguf\n    alias: qwen3-8b\n",
                            settings.models.adapters)  # fmt: skip
    text = files["config.yaml"]
    assert "adapters:" in text
    assert "qwen3-8b" in text
    cleared = ad.config_files(text, ())
    assert "adapters" not in cleared["config.yaml"]


# -- registration --------------------------------------------------------------------------
def _ctx(app_ctx: AppContext, settings: Settings) -> AppContext:
    return _with_settings(app_ctx, settings)


def test_register_local_requires_license_and_location(app_ctx: AppContext) -> None:
    ctx = _ctx(app_ctx, settings_with([]))
    store_file = make_gguf(ctx.paths.models / "adapters" / "sql.gguf")
    with pytest.raises(UsageError, match="--license"):
        ad.register(ctx, name="sql", base="qwen3-8b", source=str(store_file), fmt="gguf")
    outside = make_gguf(ctx.paths.state / "elsewhere" / "x.gguf")
    with pytest.raises(UsageError, match="neither in the model store"):
        ad.register(ctx, name="x", base="qwen3-8b", source=str(outside), fmt="gguf",
                    license_id="apache-2.0")  # fmt: skip
    entry_ = ad.register(ctx, name="sql", base="qwen3-8b", source=str(store_file), fmt="gguf",
                         license_id="apache-2.0", scale=0.7)  # fmt: skip
    assert entry_.source == "local"
    assert entry_.architecture == "qwen3"
    assert entry_.files == ad.hash_files(store_file, "gguf")


def test_register_refuses_mismatched_base(app_ctx: AppContext, monkeypatch: Any) -> None:
    ctx = _ctx(app_ctx, settings_with([]))
    directory = make_peft(
        ctx.paths.models / "adapters" / "llama-sql", base="meta-llama/Llama-3.1-8B"
    )
    monkeypatch.setattr(ad, "base_facts", lambda *_a: ("Qwen/Qwen3-8B-GGUF", "qwen3"))
    with pytest.raises(UsageError, match="trained on"):
        ad.register(ctx, name="s", base="qwen3-8b", source=str(directory), fmt="peft",
                    license_id="apache-2.0")  # fmt: skip


def test_register_from_import_dir_copies_into_store(app_ctx: AppContext) -> None:
    ctx = _ctx(app_ctx, settings_with([]))
    src = make_gguf(import_dir(ctx) / "sql.gguf")
    result = ad.register(ctx, name="sql", base="qwen3-8b", source=str(src), fmt="gguf",
                         license_id="mit")  # fmt: skip
    assert Path(result.path).is_relative_to(ctx.paths.models)
    assert Path(result.path).read_bytes() == src.read_bytes()


# -- CLI ------------------------------------------------------------------------------------
def test_cli_adapters(fake_root: Path) -> None:
    config = fake_root / "etc" / "local-ai" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("models:\n  selected:\n  - id: qwen3-8b-gguf\n    alias: qwen3-8b\n")
    gguf = make_gguf(fake_root / "var" / "lib" / "local-ai" / "models" / "ad" / "sql.gguf")
    runner = CliRunner()

    def cli(*args: str) -> tuple[int, dict[str, Any], str]:
        result = runner.invoke(app, ["--json", *args])
        text = result.stdout.strip()
        return result.exit_code, json.loads(text) if text.startswith("{") else {}, result.output

    code, out, _ = cli("models", "adapters", "list")
    assert (code, out["adapters"]) == (0, [])
    code, out, text = cli("--dry-run", "models", "adapters", "add", "sql", "--base", "qwen3-8b",
                          "--source", str(gguf), "--format", "gguf", "--license", "mit",
                          "--attach")  # fmt: skip
    assert code == 0, text
    assert out["changed"] is True
    assert out["dry_run"] is True
    assert "qwen3-8b" in out["change"]["diff"] or "sql" in json.dumps(out["change"])
    code, _, text = cli("--dry-run", "models", "adapters", "add", "x", "--base", "qwen3-8b",
                        "--source", "hf:org/repo@main", "--format", "gguf")  # fmt: skip
    assert code != 0
    assert "invalid source" in text
    code, _, text = cli("models", "adapters", "attach", "nope")
    assert code != 0
    assert "unknown adapter" in text
    code, out, _ = cli("models", "adapters", "remove", "nope")
    assert (code, out["changed"]) == (0, False)
    code, out, _ = cli("models", "adapters", "verify")
    assert (code, out["ok"]) == (0, True)
