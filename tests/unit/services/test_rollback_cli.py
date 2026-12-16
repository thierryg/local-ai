from __future__ import annotations

import json
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import install as install_cli
from local_ai_infra.cli import runtime as runtime_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, ExitCode, UsageError
from local_ai_infra.services.rollback import list_journal, rollback_operation
from tests.unit.services.conftest import Harness

UNIT = "local-ai-llama.service"


def _install(h: Harness) -> str:
    h.first_run_script()
    report = h.run(models=("org/tiny-model",))
    assert report.op_id is not None
    return report.op_id


# -- rollback service ---------------------------------------------------------------------------


def test_rollback_from_journal(harness: Harness) -> None:
    op_id = _install(harness)
    assert [e.op_id for e in list_journal(harness.make_ctx())] == [op_id]
    harness.runner.calls.clear()
    result = rollback_operation(harness.make_ctx(), op_id)
    assert not harness.unit.exists()
    assert not (harness.root / "etc/local-ai/config.yaml").exists()
    assert not (harness.root / "etc/local-ai/tokens/api.token").exists()
    assert ("systemctl", "disable", "--now", UNIT) in harness.runner.calls
    assert ("userdel", "local-ai") in harness.runner.calls
    assert any("symlink" in m or "point" in m for m in result.manual)  # custom actions
    journal = harness.root / "var/lib/local-ai/journal" / f"{op_id}.json"
    assert json.loads(journal.read_text())["status"] == "rolled-back"
    with pytest.raises(ConflictError, match="already rolled back"):
        rollback_operation(harness.make_ctx(), op_id)


def test_rollback_restores_backup_of_updated_file(harness: Harness) -> None:
    _install(harness)
    config = harness.root / "etc/local-ai/config.yaml"
    first = config.read_text()
    harness.installed_script()
    report = harness.run(models=("org/other-model",))
    assert report.op_id is not None
    assert "org/other-model" in config.read_text()
    rollback_operation(harness.make_ctx(), report.op_id)
    assert config.read_text() == first


def test_rollback_refuses_modified_file(harness: Harness) -> None:
    op_id = _install(harness)
    harness.unit.write_text("# edited by operator\n")
    with pytest.raises(ConflictError, match="modified after"):
        rollback_operation(harness.make_ctx(), op_id)
    assert harness.unit.read_text() == "# edited by operator\n"
    rollback_operation(harness.make_ctx(force=True), op_id)
    assert not harness.unit.exists()


@pytest.mark.parametrize("op_id", ["../../etc/passwd", "x", "20261215T000000Z-zzzzzz"])
def test_rollback_invalid_op_id(harness: Harness, op_id: str) -> None:
    with pytest.raises(UsageError):
        rollback_operation(harness.make_ctx(), op_id)


def test_rollback_dry_run_changes_nothing(harness: Harness) -> None:
    op_id = _install(harness)
    harness.runner.dry_run = True
    rollback_operation(harness.make_ctx(dry_run=True), op_id)
    assert harness.unit.exists()


# -- CLI ---------------------------------------------------------------------------------------


def _app(ctx: AppContext) -> typer.Typer:
    """Mirror of cli/main.py registration (main.py is owned by the CLI team)."""
    app = typer.Typer()

    @app.callback()
    def main(typer_ctx: typer.Context) -> None:
        typer_ctx.obj = ctx

    app.add_typer(install_cli.app, name="install")
    app.add_typer(install_cli.rollback_app, name="rollback")
    app.add_typer(runtime_cli.app, name="runtime")
    return app


def _invoke(ctx: AppContext, *args: str) -> Any:
    return CliRunner().invoke(_app(ctx), list(args))


def test_cli_install_and_idempotent(harness: Harness) -> None:
    harness.first_run_script()
    ctx = harness.make_ctx(assume_yes=False)
    result = _invoke(ctx, "install", "--models", "org/tiny-model", "--yes", "--no-web")
    assert result.exit_code == 0, result.output
    assert harness.unit.exists()
    harness.installed_script()
    result = _invoke(harness.make_ctx(), "install", "--no-web")
    assert result.exit_code == 0


def test_cli_check_only_exit_code(harness: Harness) -> None:
    harness.fakes.verdict = "NOT_READY"
    result = _invoke(harness.make_ctx(), "install", "--check-only")
    assert result.exit_code == ExitCode.PRECHECK


def test_cli_conflict_exit_code(harness: Harness) -> None:
    harness.first_run_script()
    config = harness.root / "etc/local-ai/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("server:\n  api_port: 9000\n")
    result = _invoke(harness.make_ctx(), "install", "--models", "a/b")
    assert result.exit_code == ExitCode.CONFLICT


def test_cli_bad_tls_mode(harness: Harness) -> None:
    result = _invoke(harness.make_ctx(), "install", "--tls-mode", "self-signed")
    assert result.exit_code == ExitCode.USAGE


def test_cli_chat_options(harness: Harness) -> None:
    harness.first_run_script()
    result = _invoke(harness.make_ctx(), "install", "--chat", "openwebui", "--chat-port", "8444")
    assert result.exit_code == 0, result.output
    assert "plan_chat:openwebui:8444" in harness.fakes.calls
    result = _invoke(harness.make_ctx(), "install", "--chat", "bogus")
    assert result.exit_code == ExitCode.USAGE
    result = _invoke(harness.make_ctx(), "install", "--no-chat", "--chat-port", "8444")
    assert result.exit_code == ExitCode.USAGE


def test_cli_rollback_list_and_run(harness: Harness) -> None:
    op_id = _install(harness)
    result = _invoke(harness.make_ctx(), "rollback", "--list")
    assert result.exit_code == 0
    result = _invoke(harness.make_ctx(), "rollback", op_id)
    assert result.exit_code == 0, result.output
    assert not harness.unit.exists()
    assert _invoke(harness.make_ctx(), "rollback").exit_code == ExitCode.USAGE


def test_cli_runtime_commands(harness: Harness) -> None:
    _install(harness)
    harness.installed_script()
    ctx = harness.make_ctx()
    assert _invoke(ctx, "runtime", "list").exit_code == 0
    harness.runner.calls.clear()
    assert _invoke(ctx, "runtime", "restart", "llama.cpp").exit_code == 0
    assert ("systemctl", "restart", UNIT) in harness.runner.calls
    harness.runner.script[("journalctl",)] = (0, "line1\nline2\n", "")
    result = _invoke(ctx, "runtime", "logs", "llama.cpp", "--lines", "5")
    assert result.exit_code == 0
    assert ("journalctl", "--no-pager", "--output=short-iso", "-n", "5", "-u", UNIT) in (
        harness.runner.calls
    )
    assert _invoke(ctx, "runtime", "status", "llama.cpp").exit_code in (0, ExitCode.DEGRADED)
    assert _invoke(ctx, "runtime", "start", "nope").exit_code == ExitCode.USAGE


def test_cli_runtime_without_unit(harness: Harness) -> None:
    result = _invoke(harness.make_ctx(), "runtime", "stop", "vllm")
    assert result.exit_code == ExitCode.UNSUPPORTED
