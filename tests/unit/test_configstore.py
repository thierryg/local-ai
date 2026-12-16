"""Configuration store shared by the console, the CLI and IaC (configstore) and the
``local-ai config`` commands."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import typer
import yaml
from typer.testing import CliRunner

from local_ai_infra import configstore as cs
from local_ai_infra.cli import config as cli_config
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ApplyError, UsageError

UNIT = """[Unit]
Description=llama
[Service]
ExecStart=/opt/llama-server \\
    --host 127.0.0.1 \\
    --port 8080 \\
    --ctx-size \\
    4096
Restart=on-failure
"""


def root_app(app_ctx: AppContext) -> typer.Typer:
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = app_ctx

    root.add_typer(cli_config.app, name="config")
    return root


def invoke(app_ctx: AppContext, *args: str) -> tuple[int, dict[str, object]]:
    app_ctx.console.json_mode = True
    stream = app_ctx.console._out
    assert isinstance(stream, io.StringIO)
    stream.seek(0)
    stream.truncate()
    result = CliRunner().invoke(root_app(app_ctx), ["config", *args, "--json"])
    text = stream.getvalue().strip()
    payload = json.loads(text) if text.startswith("{") else {}
    return result.exit_code, payload


# -- keys ---------------------------------------------------------------------------------------
def test_parse_key_and_escaped_dots() -> None:
    assert cs.parse_key("runtimes.vllm.enabled") == ("config.yaml", ["runtimes", "vllm", "enabled"])
    assert cs.parse_key(r"ai-policy.yaml:presets.qwen2\.5.top_p") == (
        "ai-policy.yaml",
        ["presets", "qwen2.5", "top_p"],
    )
    with pytest.raises(UsageError):
        cs.parse_key("secrets.yaml:x")
    with pytest.raises(UsageError):
        cs.parse_key("a..b")


def test_with_key_set_and_unset(app_ctx: AppContext) -> None:
    files = cs.with_key(app_ctx, "ai-policy.yaml:presets.m.temperature", 0.4)
    data = yaml.safe_load(files["ai-policy.yaml"] or "")
    assert data["presets"]["m"]["temperature"] == 0.4
    path = app_ctx.paths.etc / "ai-policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(files["ai-policy.yaml"] or "")
    assert cs.get_key(app_ctx, "ai-policy.yaml:presets.m.temperature") == 0.4
    removed = cs.with_key(app_ctx, "ai-policy.yaml:presets.m.temperature")
    assert "presets" not in yaml.safe_load(removed["ai-policy.yaml"] or "") or {}


# -- documents (export bundle = Ansible format) ------------------------------------------------
def test_files_from_document_bundle_and_single_file(app_ctx: AppContext) -> None:
    bundle = {
        "local_ai_config_export": 1,
        "files": {"ai-policy.yaml": {"presets": {"m": {"top_p": 0.9}}}},
    }
    files = cs.files_from_document(yaml.safe_dump(bundle), None, cs.read_managed(app_ctx))
    assert "top_p: 0.9" in (files["ai-policy.yaml"] or "")
    single = cs.files_from_document("presets: {m: {top_p: 0.8}}\n", "ai-policy.yaml")
    assert "0.8" in (single["ai-policy.yaml"] or "")
    with pytest.raises(UsageError, match="target"):
        cs.files_from_document("presets: {}\n", "other.yaml")
    with pytest.raises(UsageError, match="redacted"):
        cs.files_from_document(
            yaml.safe_dump(
                {
                    "local_ai_config_export": 1,
                    "files": {"config.yaml": {"web": {"smtp_password": cs.REDACTED}}},
                }
            ),
            None,
            {},
        )


def test_export_redacts_secrets(app_ctx: AppContext) -> None:
    path = app_ctx.paths.etc / "api-front.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("api_front:\n  upstream_token: s3cret\n  read_timeout: 100\n")
    text = cs.export_bundle(app_ctx)
    assert "s3cret" not in text
    assert cs.REDACTED in text
    restored = cs.import_files(app_ctx, text)
    assert "s3cret" in (restored["api-front.yaml"] or "")


# -- unit ExecStart rewrite ----------------------------------------------------------------------
def test_swap_exec_args() -> None:
    out = cs.swap_exec_args(
        UNIT, ["--ctx-size", "4096"], ["--ctx-size", "8192", "--parallel", "2"], {"--port": "8080"}
    )
    assert "8192" in out
    assert "4096" not in out
    assert "Restart=on-failure" in out
    with pytest.raises(ApplyError, match="edited outside"):
        cs.swap_exec_args(UNIT, ["--ctx-size", "2048"], [])


# -- IaC markers, drift, external records ------------------------------------------------------
def test_iac_markers() -> None:
    markers = cs.IacMarkers("ansible", ("ai-policy.yaml", "config.yaml:runtimes.llama_cpp.*"))
    assert markers.manages("ai-policy.yaml:presets.m.top_p")
    assert markers.manages("config.yaml:runtimes.llama_cpp.extra_args")
    assert not markers.manages("config.yaml:runtimes.vllm.enabled")
    assert cs.changed_keys("x.yaml", "a: {b: 1, c: 2}\n", "a: {b: 1, c: 3}\n") == ["x.yaml:a.c"]


def test_propose_flags_iac_keys(app_ctx: AppContext) -> None:
    etc = app_ctx.paths.etc
    etc.mkdir(parents=True, exist_ok=True)
    (etc / "iac.yaml").write_text("managed_by: ansible\nmanage: [ai-policy.yaml]\n")
    change = cs.propose(
        app_ctx, "set", "s", cs.with_key(app_ctx, "ai-policy.yaml:presets.m.seed", 1)
    )
    assert "ai-policy.yaml:presets.m.seed" in change.iac
    assert change.restart == []


def test_record_external_is_idempotent(app_ctx: AppContext) -> None:
    history = cs.history_for(app_ctx)
    first = cs.record_external(app_ctx, history, actor="ansible", reason="deploy", source="ansible")
    assert first is not None
    assert first["version"] == 0
    assert first["source"] == "ansible"
    assert (
        cs.record_external(app_ctx, history, actor="ansible", reason="", source="ansible") is None
    )
    path = app_ctx.paths.etc / "ai-policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("presets:\n  m:\n    top_p: 0.5\n")
    assert cs.drift(app_ctx, history) == ["ai-policy.yaml"]
    entry = cs.record_external(app_ctx, history, actor="ansible", reason="r", source="ansible")
    assert entry is not None
    assert entry["kind"] == "external"
    assert entry["actor"] == "ansible"
    assert cs.drift(app_ctx, history) == []
    path.write_text("presets:\n  m:\n    top_p: 7\n")  # invalid: refused, not recorded
    with pytest.raises(Exception, match="top_p"):
        cs.record_external(app_ctx, history, actor="x", reason="", source="ansible")


# -- CLI -----------------------------------------------------------------------------------------
def test_cli_set_get_history_and_idempotent_apply(app_ctx: AppContext, tmp_path: Path) -> None:
    code, out = invoke(
        app_ctx,
        "set",
        "ai-policy.yaml:presets.qwen3-*.temperature",
        "0.3",
        "--actor",
        "ansible",
        "--source",
        "ansible",
        "--reason",
        "deploy",
    )
    assert code == 0, out
    assert out["changed"] is True
    assert out["version"] == 1
    code, out = invoke(app_ctx, "get", "ai-policy.yaml:presets.qwen3-*.temperature")
    assert out["value"] == 0.3
    code, out = invoke(app_ctx, "history")
    latest = out["versions"][0]  # type: ignore[index]
    assert latest["source"] == "ansible"
    assert latest["actor"] == "ansible"
    assert latest["reason"] == "deploy"

    bundle = tmp_path / "bundle.yaml"
    bundle.write_text(
        yaml.safe_dump(
            {
                "local_ai_config_export": 1,
                "files": {"ai-policy.yaml": {"presets": {"qwen3-*": {"temperature": 0.3}}}},
            }
        )
    )
    code, out = invoke(app_ctx, "apply", "--file", str(bundle), "--source", "ansible")
    assert code == 0
    assert out["changed"] is False

    bundle.write_text(
        yaml.safe_dump(
            {
                "local_ai_config_export": 1,
                "files": {"ai-policy.yaml": {"presets": {"qwen3-*": {"temperature": 9}}}},
            }
        )
    )
    code, out = invoke(app_ctx, "validate", "--file", str(bundle))
    assert code != 0


def test_cli_dry_run_writes_nothing(app_ctx: AppContext) -> None:
    app_ctx.dry_run = True
    code, out = invoke(app_ctx, "set", "runtimes.llama_cpp.models_max", "2", "--no-restart")
    assert code == 0, out
    assert out["dry_run"] is True
    assert not (app_ctx.paths.etc / "config.yaml").exists()
    assert cs.history_for(app_ctx).list() == []


def test_cli_rollback_and_record(app_ctx: AppContext) -> None:
    assert invoke(app_ctx, "set", "ai-policy.yaml:presets.m.top_p", "0.5")[0] == 0
    assert invoke(app_ctx, "set", "ai-policy.yaml:presets.m.top_p", "0.6")[0] == 0
    code, out = invoke(app_ctx, "rollback", "1", "--reason", "back")
    assert code == 0, out
    assert cs.get_key(app_ctx, "ai-policy.yaml:presets.m.top_p") == 0.5
    (app_ctx.paths.etc / "ai-policy.yaml").write_text("presets:\n  m:\n    top_p: 0.7\n")
    code, out = invoke(app_ctx, "drift")
    assert out["drifted"] == ["ai-policy.yaml"]
    code, out = invoke(app_ctx, "record", "--actor", "ansible", "--source", "ansible")
    assert code == 0
    assert out["changed"] is True
    code, out = invoke(app_ctx, "set", "x", "1", "--source", "Bad Source")
    assert code != 0


def test_cli_params_compile_and_validate(app_ctx: AppContext) -> None:
    code, out = invoke(
        app_ctx, "params", "llama.cpp", "--set", "ctx_size=8192", "--set", "parallel=2", "--compile"
    )
    assert code == 0, out
    assert out["value"]["extra_args"] == ["--ctx-size", "8192", "--parallel", "2"]  # type: ignore[index]
    code, _ = invoke(app_ctx, "params", "llama.cpp", "--set", "ctx_size=-3", "--compile")
    assert code != 0
    code, out = invoke(app_ctx, "params", "vllm")
    assert code == 0
    assert "catalog" in out
