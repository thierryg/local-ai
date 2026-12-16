"""``local-ai updates`` commands (Typer, fake root)."""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from typing import Any

import typer
from typer.testing import CliRunner

from local_ai_infra.cli import updates as cli_updates
from local_ai_infra.core.context import AppContext
from local_ai_infra.updates import store
from local_ai_infra.updates.backends import APT_DROPIN
from tests.conftest import FakeRunner
from tests.unit.updates.conftest import fixture

Make = Callable[[str], AppContext]


def invoke(app_ctx: AppContext, *args: str, json_out: bool = True) -> tuple[int, dict[str, Any]]:
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = app_ctx

    root.add_typer(cli_updates.app, name="updates")
    app_ctx.console.json_mode = json_out
    stream = app_ctx.console._out
    assert isinstance(stream, io.StringIO)
    stream.seek(0)
    stream.truncate()
    result = CliRunner().invoke(root, ["updates", *args])
    text = stream.getvalue().strip()
    payload = json.loads(text) if text.startswith("{") else {}
    return result.exit_code, payload


def test_status_and_plan(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    code, out = invoke(ctx, "status", "--json")
    assert code == 0
    assert out["status"]["mechanism"] == "unattended-upgrades"
    assert out["doctor"]["checks"]
    code, out = invoke(ctx, "plan", "--json")
    assert code == 0
    assert any(c["target"] == APT_DROPIN for c in out["plan"])


def test_configure_then_dry_run(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    code, _ = invoke(
        ctx, "configure", "--mode", "all", "--hold", "pg*", "--reboot", "when-required"
    )
    assert code == 0
    assert "mode: all" in (ctx.paths.etc / "updates.yaml").read_text()
    assert "pg" in ctx.paths.host(APT_DROPIN).read_text()
    code, _ = invoke(ctx, "configure", "--mode", "sometimes")
    assert code != 0
    fake_runner.script[("apt", "list", "--upgradable")] = (
        0,
        fixture("apt-list-upgradable.txt"),
        "",
    )
    code, out = invoke(ctx, "run", "--dry-run", "--json")
    assert code == 0
    assert out["report"]["result"] == "dry-run"
    assert ("unattended-upgrade", "-v", "--dry-run") in fake_runner.calls


def test_run_failure_exit_code_history_show(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    ctx.paths.host("/var").mkdir(parents=True, exist_ok=True)
    fake_runner.script[("dpkg", "--audit")] = (0, "half configured", "")
    code, out = invoke(ctx, "run", "--json")
    assert code == 3 or code != 0
    assert out["report"]["result"] == "aborted"
    rid = out["report"]["id"]
    code, out = invoke(ctx, "history", "--json")
    assert code == 0
    assert out["runs"][0]["id"] == rid
    code, out = invoke(ctx, "show", rid, "--json")
    assert code == 0
    assert out["report"]["id"] == rid
    code, _ = invoke(ctx, "show", "../x", "--json")
    assert code != 0


def test_pending_and_changelog(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("apt", "list", "--upgradable")] = (
        0,
        fixture("apt-list-upgradable.txt"),
        "",
    )
    code, out = invoke(ctx, "pending", "--refresh", "--json")
    assert code == 0
    assert out["total"] == 7
    code, _ = invoke(ctx, "changelog", "bash", "--json")
    assert code != 0
    fake_runner.script[("apt-get", "changelog")] = (0, fixture("debian-changelog-libc6.txt"), "")
    store.write_json(
        store.pending_file(ctx.paths),
        {"packages": [{"name": "libc6", "candidate": "u6", "installed": "2.41-12+deb13u4"}]},
    )
    code, out = invoke(ctx, "changelog", "libc6", "--json")
    assert code == 0
    assert "deb13u5" in out["text"]


def test_packages_scope_needs_names(distro: Make) -> None:
    code, _ = invoke(distro("debian13"), "run", "--scope", "packages", "--json")
    assert code != 0
