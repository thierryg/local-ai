"""apply / rollback / revert / status through FakeRunner and fake_root."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings import Settings
from local_ai_infra.tuning import (
    apply_optimizations,
    evaluate,
    revert_optimizations,
    select_optimizations,
    tuning_status,
    verify_optimizations,
)
from local_ai_infra.tuning.engine import state_path
from tests.conftest import FakeRunner
from tests.unit.tuning.fixtures import facts

SYSCTL_FILE = (
    "# Managed by local-ai (local-ai tune). Remove with: local-ai tune revert\n"
    "# Reference: https://docs.kernel.org/admin-guide/sysctl/vm.html\n"
    "# >>> local-ai tune: memory.swappiness\n"
    "vm.swappiness = 10\n"
    "# <<< local-ai tune: memory.swappiness\n"
)
DROPIN = (
    "# Managed by local-ai (local-ai tune) for local-ai-llama.service. Remove with: "
    "local-ai tune revert\n"
    "# Resource/scheduling directives only: the unit's sandboxing is never relaxed\n"
    "# (docs/research/ai-security.md section 7.5).\n"
    "[Service]\n"
    "# >>> local-ai tune: cpu.numa-pin\n"
    "CPUAffinity=0-55,112-167\n"
    "NUMAPolicy=bind\n"
    "NUMAMask=0\n"
    "# <<< local-ai tune: cpu.numa-pin\n"
    "# >>> local-ai tune: memory.memlock-llama\n"
    "LimitMEMLOCK=infinity\n"
    "# <<< local-ai tune: memory.memlock-llama\n"
)
UDEV = (
    "# Managed by local-ai (local-ai tune). Remove with: local-ai tune revert\n"
    "# Syntax: udev(7) (ATTR{key}= writes a sysfs attribute).\n"
    "# >>> local-ai tune: storage.nvme-scheduler-none\n"
    'ACTION=="add|change", SUBSYSTEM=="block", ENV{DEVTYPE}=="disk", '
    'KERNEL=="nvme[0-9]*n[0-9]*", ATTR{queue/scheduler}="none"\n'
    "# <<< local-ai tune: storage.nvme-scheduler-none\n"
)


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def rtx_host(fake_root: Path, fake_runner: FakeRunner) -> Path:
    _write(fake_root, "/proc/sys/vm/swappiness", "60\n")
    _write(fake_root, "/sys/devices/system/cpu/cpufreq/policy0/scaling_governor", "schedutil\n")
    fake_runner.available = {"systemctl", "cpupower"}
    fake_runner.script[("systemctl", "is-enabled")] = (1, "disabled\n", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "inactive\n", "")
    return fake_root


READ_ONLY = {("systemctl", "is-enabled"), ("systemctl", "is-active"), ("tuned-adm", "active")}


def _mutating(calls: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
    return [c for c in calls if c[:2] not in READ_ONLY]


def _select(app_ctx: AppContext, name: str, profile: str = "safe", **kw: object) -> list:  # type: ignore[type-arg]
    result = evaluate(app_ctx, None, Settings(), facts=facts(name, **kw))
    return select_optimizations(app_ctx, result.proposals, profile=profile)


def test_apply_writes_dropins_and_commands(
    app_ctx: AppContext, rtx_host: Path, fake_runner: FakeRunner
) -> None:
    selected = _select(app_ctx, "rtx_24gb")
    assert [p.optimization_id for p in selected] == [
        "memory.swappiness",
        "cpu.governor-performance",
        "gpu.nvidia-persistenced",
    ]
    with app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, selected)
    assert (rtx_host / "etc/sysctl.d/90-local-ai.conf").read_text() == SYSCTL_FILE
    unit = (rtx_host / "etc/systemd/system/local-ai-cpu-performance.service").read_text()
    assert "ExecStart=/usr/bin/cpupower frequency-set -g performance\n" in unit
    assert _mutating(fake_runner.calls) == [
        ("sysctl", "-w", "vm.swappiness=10"),
        ("systemctl", "daemon-reload"),
        ("systemctl", "enable", "--now", "local-ai-cpu-performance.service"),
        ("systemctl", "enable", "--now", "nvidia-persistenced.service"),
    ]
    runs = {a.description: a.details for a in tx.actions if a.kind == "run"}
    assert runs["sysctl -w vm.swappiness=10"]["undo"] == ["sysctl", "-w", "vm.swappiness=60"]
    assert runs["systemctl enable --now nvidia-persistenced.service"]["undo"] == [
        "systemctl",
        "disable",
        "--now",
        "nvidia-persistenced.service",
    ]
    record = json.loads(state_path(app_ctx).read_text())["applied"]
    assert record["memory.swappiness"]["previous"] == {"vm.swappiness": "60"}
    assert record["cpu.governor-performance"]["previous"] == {"governor": "schedutil"}


def test_failure_rolls_back(app_ctx: AppContext, rtx_host: Path, fake_runner: FakeRunner) -> None:
    selected = _select(app_ctx, "rtx_24gb")
    fake_runner.script[("systemctl", "enable", "--now", "nvidia-persistenced.service")] = (
        1,
        "",
        "unit masked",
    )
    with pytest.raises(Exception, match="nvidia-persistenced"), app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, selected)
    assert not (rtx_host / "etc/sysctl.d/90-local-ai.conf").exists()
    assert not (rtx_host / "etc/systemd/system/local-ai-cpu-performance.service").exists()
    calls = _mutating(fake_runner.calls)
    undo_calls = calls[
        calls.index(("systemctl", "enable", "--now", "nvidia-persistenced.service")) + 1 :
    ]
    assert undo_calls == [
        ("systemctl", "disable", "--now", "local-ai-cpu-performance.service"),
        ("/usr/bin/cpupower", "frequency-set", "-g", "schedutil"),
        ("systemctl", "daemon-reload"),
        ("sysctl", "-w", "vm.swappiness=60"),
    ]


def test_idempotent_second_run(app_ctx: AppContext, rtx_host: Path) -> None:
    with app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, _select(app_ctx, "rtx_24gb"))
    _write(rtx_host, "/proc/sys/vm/swappiness", "10\n")  # what the kernel now reports
    result = evaluate(
        app_ctx, None, Settings(), facts=facts("rtx_24gb", sysctl={"vm.swappiness": "10"})
    )
    swap = next(p for p in result.proposals if p.optimization_id == "memory.swappiness")
    assert swap.already_applied is True
    assert swap.default_selected is False
    assert "memory.swappiness" not in {
        p.optimization_id for p in select_optimizations(app_ctx, result.proposals)
    }
    checks = {c.name: c.ok for c in verify_optimizations(app_ctx, [swap])}
    assert checks == {"memory.swappiness": True}


def test_dropins_shared_and_udev(
    app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner
) -> None:
    _write(fake_root, "/proc/sys/vm/swappiness", "60\n")
    fake_runner.available = {"systemctl", "tuned-adm"}
    fake_runner.script[("systemctl", "show", "-p", "LoadState")] = (0, "loaded\n", "")
    selected = _select(app_ctx, "cpu_avx512_numa2", profile="balanced")
    with app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, selected)
    dropin = fake_root / "etc/systemd/system/local-ai-llama.service.d/90-tuning.conf"
    assert dropin.read_text() == DROPIN
    assert (fake_root / "etc/udev/rules.d/90-local-ai-io.rules").read_text() == UDEV
    assert ("tuned-adm", "profile", "throughput-performance") in fake_runner.calls
    assert (
        "udevadm",
        "trigger",
        "--action=change",
        "--subsystem-match=block",
        "--sysname-match=nvme0n1",
    ) in fake_runner.calls
    assert ("systemctl", "try-restart", "local-ai-llama.service") in fake_runner.calls


def test_dropin_before_the_runtime_unit_exists(
    app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner
) -> None:
    """First install: tuning runs before local-ai-llama.service is written. try-restart
    would fail with exit 5 (unit not found) and roll the whole install back."""
    _write(fake_root, "/proc/sys/vm/swappiness", "60\n")
    fake_runner.available = {"systemctl", "tuned-adm"}
    fake_runner.script[("systemctl", "show", "-p", "LoadState")] = (0, "not-found\n", "")
    fake_runner.script[("systemctl", "try-restart")] = (5, "", "Unit not found.")
    selected = _select(app_ctx, "cpu_avx512_numa2", profile="balanced")
    with app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, selected)
    dropin = fake_root / "etc/systemd/system/local-ai-llama.service.d/90-tuning.conf"
    assert dropin.read_text() == DROPIN
    assert ("systemctl", "daemon-reload") in fake_runner.calls
    assert not any(c[:2] == ("systemctl", "try-restart") for c in fake_runner.calls)


def test_revert_restores(app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner) -> None:
    _write(fake_root, "/proc/sys/vm/swappiness", "60\n")
    fake_runner.available = {"systemctl", "tuned-adm"}
    selected = _select(app_ctx, "cpu_avx512_numa2", profile="balanced")
    with app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, selected)
    fake_runner.calls.clear()
    host = facts("cpu_avx512_numa2")
    with app_ctx.transaction("tune-revert") as tx:
        done = revert_optimizations(app_ctx, tx, host, Settings())
    assert set(done) == {p.optimization_id for p in selected}
    assert not (fake_root / "etc/sysctl.d/90-local-ai.conf").exists()
    assert not (fake_root / "etc/systemd/system/local-ai-llama.service.d/90-tuning.conf").exists()
    assert not (fake_root / "etc/udev/rules.d/90-local-ai-io.rules").exists()
    assert not state_path(app_ctx).exists()
    assert ("sysctl", "-w", "vm.swappiness=60") in fake_runner.calls
    assert ("tuned-adm", "profile", "balanced") in fake_runner.calls
    sched = str(fake_root / "sys/block/nvme0n1/queue/scheduler")
    assert ("tee", sched) in fake_runner.calls


def test_status_reports_drift(app_ctx: AppContext, rtx_host: Path) -> None:
    with app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, _select(app_ctx, "rtx_24gb"))
    _write(rtx_host, "/proc/sys/vm/swappiness", "10\n")
    rows = {
        r.optimization_id: r.status for r in tuning_status(app_ctx, facts("rtx_24gb"), Settings())
    }
    assert rows["memory.swappiness"] == "applied"
    _write(rtx_host, "/proc/sys/vm/swappiness", "60\n")  # someone changed it back
    rows = {
        r.optimization_id: r.status for r in tuning_status(app_ctx, facts("rtx_24gb"), Settings())
    }
    assert rows["memory.swappiness"] == "drifted"
    assert rows["storage.nvme-scheduler-none"] == "not applied"


def test_dry_run_changes_nothing(
    app_ctx: AppContext, rtx_host: Path, fake_runner: FakeRunner
) -> None:
    app_ctx.dry_run = True
    fake_runner.dry_run = True
    with app_ctx.transaction("tune") as tx:
        apply_optimizations(app_ctx, tx, _select(app_ctx, "rtx_24gb"))
    assert not (rtx_host / "etc/sysctl.d/90-local-ai.conf").exists()
    assert _mutating(fake_runner.calls) == []
