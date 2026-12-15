"""`local-ai clients ...` through typer's CliRunner, with HOME and LOCAL_AI_ROOT in tmp.

A fake ``claude`` shell script on a private PATH stands in for the real client, so the
whole chain (detection, env injection, smoke test) runs without touching the host.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from clients_fakes import MODEL, SECRET
from typer.testing import CliRunner

from local_ai_infra.cli import clients as clients_cli
from local_ai_infra.cli.main import app
from local_ai_infra.core.errors import ExitCode

FAKE_CLAUDE = f"""#!/bin/sh
if [ "${{1:-}}" = "--version" ]; then echo "2.1.347 (Claude Code)"; exit 0; fi
if [ "${{ANTHROPIC_AUTH_TOKEN:-}}" = "{SECRET}" ] && [ -z "${{ANTHROPIC_API_KEY:-}}" ]; then
    echo "LOCAL-AI-OK"
else
    echo "token not injected"
fi
"""


@pytest.fixture
def cli_env(tmp_path: Path, home: Path, token_file: Path, fake_root: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    claude = bin_dir / "claude"
    claude.write_text(FAKE_CLAUDE)
    claude.chmod(0o755)
    return {
        "HOME": str(home),
        "LOCAL_AI_ROOT": str(fake_root),
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "NO_COLOR": "1",
        "ANTHROPIC_API_KEY": "sk-ant-cloud-key-must-not-leak-000000",
    }


def run(env: dict[str, str], *args: str) -> Any:
    return CliRunner().invoke(app, list(args), env=env)


def test_list_reports_installed_clients(cli_env: dict[str, str]) -> None:
    result = run(cli_env, "--json", "clients", "list")
    assert result.exit_code == 0, result.output
    rows = {r["client"]: r for r in json.loads(result.stdout)["clients"]}
    assert rows["claude-code"]["installed"] is True
    assert rows["claude-code"]["version"] == "2.1.347 (Claude Code)"
    assert rows["claude-code"]["support_level"] == "experimental"
    assert rows["codex"]["installed"] is False
    assert rows["codex"]["protocol"] == "openai-responses"
    assert rows["gemini-cli"]["backend_compatibility"] == "not-compatible"
    assert rows["opencode"]["backend_compatibility"] == "unknown"


def test_configure_print_writes_nothing(cli_env: dict[str, str], home: Path) -> None:
    result = run(cli_env, "clients", "configure", "codex", "--model", MODEL, "--print")
    assert result.exit_code == 0, result.output
    assert 'wire_api = "responses"' in result.output
    assert SECRET not in result.output
    assert not (home / ".codex").exists()


def test_configure_requires_confirmation(cli_env: dict[str, str], home: Path) -> None:
    result = run(cli_env, "clients", "configure", "goose", "--model", MODEL)
    assert result.exit_code == ExitCode.ABORTED
    assert not (home / ".config/goose").exists()


def test_configure_project_scope_then_unconfigure(
    cli_env: dict[str, str], home: Path, tmp_path: Path
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    result = run(
        cli_env,
        "--yes",
        "clients",
        "configure",
        "claude",
        "--model",
        MODEL,
        "--scope",
        "project",
        "--project-dir",
        str(project),
    )
    assert result.exit_code == 0, result.output
    assert "+++" in result.output  # diff shown before writing
    assert SECRET not in result.output
    settings = json.loads((project / ".claude/settings.local.json").read_text())
    assert settings["env"]["ANTHROPIC_MODEL"] == MODEL
    assert (home / ".local/bin/claude-local").exists()
    result = run(cli_env, "--yes", "clients", "unconfigure", "claude-code")
    assert result.exit_code == 0, result.output
    assert not (project / ".claude/settings.local.json").exists()
    assert not (home / ".local/bin/claude-local").exists()


def test_configure_conflict_exit_code(cli_env: dict[str, str], home: Path) -> None:
    target = home / ".codex/config.toml"
    target.parent.mkdir()
    target.write_text("model = = broken\n")
    result = run(cli_env, "--yes", "clients", "configure", "codex", "--model", MODEL)
    assert result.exit_code == ExitCode.CONFLICT
    assert target.read_text() == "model = = broken\n"


def test_configure_gemini_is_unsupported(cli_env: dict[str, str], home: Path) -> None:
    result = run(cli_env, "--yes", "clients", "configure", "gemini-cli", "--model", MODEL)
    assert result.exit_code == ExitCode.UNSUPPORTED
    assert "NOT SUPPORTED" in result.output
    assert list(home.rglob("*gemini*")) == []


def test_env_prints_token_reference_only(cli_env: dict[str, str], token_file: Path) -> None:
    result = run(cli_env, "clients", "env", "claude-code", "--model", MODEL)
    assert result.exit_code == 0, result.output
    assert f'export ANTHROPIC_AUTH_TOKEN="$(cat {token_file})"' in result.stdout
    assert "unset ANTHROPIC_API_KEY" in result.stdout
    assert "export ANTHROPIC_BASE_URL=https://127.0.0.1:8443" in result.stdout
    assert SECRET not in result.output


def test_smoke_test_pass_skip_and_fail(cli_env: dict[str, str], tmp_path: Path) -> None:
    result = run(cli_env, "clients", "test", "claude-code", "--model", MODEL)
    assert result.exit_code == 0, result.output
    assert "PASS" in result.output
    assert "not a full client validation" in result.output
    assert SECRET not in result.output

    result = run(cli_env, "clients", "test", "codex", "--model", MODEL)
    assert result.exit_code == ExitCode.PRECHECK
    assert "not installed" in result.output

    bad = tmp_path / "bad-token"
    bad.write_text("wrong\n")
    result = run(cli_env, "clients", "test", "claude", "--model", MODEL, "--token-file", str(bad))
    assert result.exit_code == ExitCode.VERIFY
    assert "FAIL" in result.output


def test_check_backend_then_list_shows_compatibility(
    cli_env: dict[str, str], backend: Any, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    backend.serve_responses = False
    monkeypatch.setattr(clients_cli, "TRANSPORT_OVERRIDE", backend.transport())
    result = run(cli_env, "--json", "clients", "check-backend")
    assert result.exit_code == 0, result.output
    assert "API conformance only" in result.output
    payload = json.loads(result.stdout)
    assert payload["capabilities"]["apis"] == {
        "openai-chat": True,
        "openai-responses": False,
        "anthropic-messages": True,
    }
    assert payload["clients"]["codex"]["compatibility"] == "not-compatible"
    assert payload["clients"]["claude-code"]["compatibility"] == "compatible"
    assert SECRET not in result.output
    assert (home / ".local/state/local-ai/clients/backend-capabilities.json").exists()

    rows = {
        r["client"]: r
        for r in json.loads(run(cli_env, "--json", "clients", "list").stdout)["clients"]
    }
    assert rows["codex"]["backend_compatibility"] == "not-compatible"
    # the discovered model becomes the default for later commands
    result = run(cli_env, "clients", "env", "opencode")
    assert result.exit_code == 0, result.output


def test_check_backend_degraded_exit_code(
    cli_env: dict[str, str], backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend.broken_anthropic_stream = True
    monkeypatch.setattr(clients_cli, "TRANSPORT_OVERRIDE", backend.transport())
    assert run(cli_env, "clients", "check-backend").exit_code == ExitCode.DEGRADED
    backend.serve_chat = backend.serve_messages = backend.serve_responses = False
    assert run(cli_env, "clients", "check-backend").exit_code == ExitCode.VERIFY


def test_check_backend_without_token_file(cli_env: dict[str, str], token_file: Path) -> None:
    token_file.unlink()
    result = run(cli_env, "clients", "check-backend")
    assert result.exit_code == ExitCode.PRECHECK
    assert "token" in result.output


def test_unknown_client(cli_env: dict[str, str]) -> None:
    assert run(cli_env, "clients", "env", "roo-code").exit_code == ExitCode.USAGE
