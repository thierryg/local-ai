"""``local-ai tune`` through typer.testing.CliRunner (FakeRunner, fake root)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from local_ai_infra.cli import tune
from local_ai_infra.core.context import AppContext
from tests.conftest import FakeRunner
from tests.unit.tuning.fixtures import BUILDERS


@pytest.fixture
def inventory_file(tmp_path: Path) -> Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(BUILDERS["rtx_24gb"]()))
    return path


@pytest.fixture
def host(app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner) -> AppContext:
    for rel, text in {
        "proc/sys/vm/swappiness": "60\n",
        "sys/devices/system/cpu/cpufreq/policy0/scaling_governor": "schedutil\n",
        "sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors": (
            "performance schedutil\n"
        ),
    }.items():
        (fake_root / rel).parent.mkdir(parents=True, exist_ok=True)
        (fake_root / rel).write_text(text)
    fake_runner.available = {"systemctl", "cpupower"}
    fake_runner.script[("systemctl", "is-enabled")] = (1, "disabled\n", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "inactive\n", "")
    app_ctx.assume_yes = True
    return app_ctx


def _json(app_ctx: AppContext) -> object:
    out = app_ctx.console._out
    assert isinstance(out, io.StringIO)
    return json.loads(out.getvalue())


def test_plan_json_is_read_only(
    host: AppContext, inventory_file: Path, fake_runner: FakeRunner
) -> None:
    result = CliRunner().invoke(
        tune.app, ["plan", "--json", "--inventory", str(inventory_file)], obj=host
    )
    assert result.exit_code == 0, result.output
    data = _json(host)
    assert isinstance(data, dict)
    ids = {p["id"]: p for p in data["proposals"]}
    assert ids["memory.swappiness"]["selected"] is True
    assert ids["gpu.nvidia-persistenced"]["selected"] is True
    assert {e["id"] for e in data["excluded"]} >= {"kernel.mitigations-off"}
    assert set(data["runtime_profiles"]) == {"llama.cpp", "ollama", "vllm"}
    mutating = [c for c in fake_runner.calls if c[1:2] not in (("is-enabled",), ("is-active",))]
    assert mutating == []


def test_apply_status_revert(
    host: AppContext, inventory_file: Path, fake_root: Path, fake_runner: FakeRunner
) -> None:
    runner = CliRunner()
    result = runner.invoke(
        tune.app,
        ["apply", "--inventory", str(inventory_file), "--exclude", "cpu.governor-performance"],
        obj=host,
    )
    # persistenced verify reads is-active (scripted inactive) -> exit 8 (VERIFY)
    assert result.exit_code == 8, result.output
    assert (fake_root / "etc/sysctl.d/90-local-ai.conf").exists()
    assert ("sysctl", "-w", "vm.swappiness=10") in fake_runner.calls
    assert not (fake_root / "etc/systemd/system/local-ai-cpu-performance.service").exists()

    (fake_root / "proc/sys/vm/swappiness").write_text("10\n")
    result = runner.invoke(tune.app, ["status", "--inventory", str(inventory_file)], obj=host)
    assert result.exit_code == 14  # persistenced recorded but inactive -> drifted

    result = runner.invoke(tune.app, ["revert", "--inventory", str(inventory_file)], obj=host)
    assert result.exit_code == 0, result.output
    assert not (fake_root / "etc/sysctl.d/90-local-ai.conf").exists()
    assert ("sysctl", "-w", "vm.swappiness=60") in fake_runner.calls
    assert ("systemctl", "disable", "--now", "nvidia-persistenced.service") in fake_runner.calls


def test_apply_unknown_id_is_usage_error(host: AppContext, inventory_file: Path) -> None:
    result = CliRunner().invoke(
        tune.app,
        ["apply", "--inventory", str(inventory_file), "--include", "kernel.mitigations-off"],
        obj=host,
    )
    assert result.exit_code == 2


def test_runtime_profile_command(host: AppContext, inventory_file: Path) -> None:
    host.console.json_mode = True
    result = CliRunner().invoke(
        tune.app,
        ["runtime-profile", "--runtime", "vllm", "--inventory", str(inventory_file)],
        obj=host,
    )
    assert result.exit_code == 0, result.output
    data = _json(host)
    assert isinstance(data, dict)
    assert list(data) == ["vllm"]
    assert "--enable-prefix-caching" in data["vllm"]["args"]
    assert data["vllm"]["is_estimate"] is True


def test_warmup_reads_files(host: AppContext, tmp_path: Path) -> None:
    models = tmp_path / "models"
    models.mkdir()
    (models / "a-Q4_K_M.gguf").write_bytes(b"x" * 1000)
    (models / "README.md").write_text("ignored")
    host.console.json_mode = True
    result = CliRunner().invoke(tune.app, ["warmup", "--path", str(models)], obj=host)
    assert result.exit_code == 0, result.output
    data = _json(host)
    assert isinstance(data, dict)
    assert (data["files"], data["bytes_read"]) == (1, 1000)
