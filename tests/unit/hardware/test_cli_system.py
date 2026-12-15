"""`local-ai system ...` through Typer's CliRunner against a fake root (LOCAL_AI_ROOT).

PATH points to an empty directory so no host tool (nvidia-smi, smartctl...) can run, and
the port bind test is replaced so results do not depend on the host's listening sockets.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from local_ai_infra.cli.main import app
from local_ai_infra.hardware import readiness
from tests.conftest import FakeRunner
from tests.unit.hardware import conftest as sc
from tests.unit.hardware.conftest import HostTree


@pytest.fixture
def cli(tree: HostTree, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    empty = tmp_path / "bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setattr(readiness, "bind_test", lambda host, port: "free")
    return CliRunner()


def test_detect_json(cli: CliRunner, tree: HostTree, fake_runner: FakeRunner) -> None:
    sc.scenario_intel_arc_npu(tree, fake_runner)
    result = cli.invoke(app, ["--json", "system", "detect"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["distribution"]["id"] == "ubuntu"
    assert data["summary"]["arch"] == "x86_64"
    assert any(a.startswith("NPU:") for a in data["summary"]["accelerators"])


def test_detect_human(cli: CliRunner, tree: HostTree) -> None:
    tree.base()
    result = cli.invoke(app, ["system", "detect"])
    assert result.exit_code == 0
    assert "none (CPU only)" in result.output
    assert "tier1" in result.output


def test_inventory_full_json(cli: CliRunner, tree: HostTree, fake_runner: FakeRunner) -> None:
    sc.scenario_bluefield(tree, fake_runner)
    result = cli.invoke(app, ["--json", "system", "inventory"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert set(data) >= {
        "ok",
        "cpu",
        "memory",
        "accelerators",
        "storage",
        "network",
        "software",
        "collected_at",
    }
    assert {a["kind"] for a in data["accelerators"]} == {"cpu", "dpu", "lpu"}


@pytest.mark.parametrize(
    "section",
    ["platform", "os", "cpu", "memory", "accelerators", "storage", "network", "software", "config"],
)
def test_inventory_each_section(cli: CliRunner, tree: HostTree, section: str) -> None:
    tree.base()
    human = cli.invoke(app, ["system", "inventory", "--section", section])
    assert human.exit_code == 0, human.output
    machine = cli.invoke(app, ["--json", "system", "inventory", "-s", section])
    data = json.loads(machine.stdout)
    assert set(data) == {"ok", section}


def test_inventory_rejects_unknown_section(cli: CliRunner, tree: HostTree) -> None:
    tree.base()
    assert cli.invoke(app, ["system", "inventory", "--section", "gpu"]).exit_code == 2


def test_check_ready_exit_0(cli: CliRunner, tree: HostTree) -> None:
    tree.base()
    result = cli.invoke(app, ["system", "check"])
    assert result.exit_code == 0, result.output
    assert "verdict: READY" in result.output


def test_check_warnings_exit_14(cli: CliRunner, tree: HostTree, fake_runner: FakeRunner) -> None:
    sc.scenario_nvidia_no_driver(tree, fake_runner)
    result = cli.invoke(app, ["--json", "system", "check"])
    assert result.exit_code == 14, result.output
    assert json.loads(result.stdout)["verdict"] == "ready_with_warnings"


def test_check_failures_exit_4(cli: CliRunner, tree: HostTree, fake_runner: FakeRunner) -> None:
    sc.scenario_alpine(tree, fake_runner)
    result = cli.invoke(app, ["--no-color", "system", "check"])
    assert result.exit_code == 4
    assert "[FAIL]" in result.output
    assert "NOT_READY" in result.output


def test_check_without_os_release(cli: CliRunner, tree: HostTree) -> None:
    tree.base()
    tree.p("/etc/os-release").unlink()
    result = cli.invoke(app, ["--json", "system", "check"])
    assert result.exit_code == 4
    data = json.loads(result.stdout)
    assert data["distribution"] is None
    assert data["checks"][0]["status"] == "fail"
