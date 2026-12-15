from __future__ import annotations

import json
import socket
from collections.abc import Callable

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.distributions.detect import Distribution, classify
from local_ai_infra.hardware import (
    ReadinessReport,
    Status,
    Verdict,
    collect_inventory,
    evaluate_readiness,
    run_system_check,
)
from local_ai_infra.hardware.model import GIB
from local_ai_infra.hardware.readiness import bind_test
from local_ai_infra.settings import Settings
from tests.conftest import FakeRunner
from tests.unit.hardware import conftest as sc
from tests.unit.hardware.conftest import HostTree, Scenario

UBUNTU_2404 = classify({"ID": "ubuntu", "VERSION_ID": "24.04", "PRETTY_NAME": "Ubuntu 24.04"})


def free(host: str, port: int) -> str:
    return "free"


def evaluate(
    app_ctx: AppContext,
    distro: Distribution | None = UBUNTU_2404,
    settings: Settings | None = None,
    ports: Callable[[str, int], str] = free,
) -> ReadinessReport:
    inv = collect_inventory(app_ctx)
    settings = settings or Settings.model_validate({"models": {"min_free_disk_gib": 0.5}})
    return evaluate_readiness(inv, settings, distro, port_checker=ports)


def status(report: ReadinessReport, check_id: str) -> Status:
    check = report.by_id(check_id)
    assert check is not None, [c.id for c in report.checks]
    return check.status


@pytest.fixture
def run(
    tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext
) -> Callable[[Scenario], ReadinessReport]:
    def _run(scenario: Scenario) -> ReadinessReport:
        scenario(tree, fake_runner)
        return evaluate(app_ctx)

    return _run


def test_cpu_laptop_is_ready(run: Callable[[Scenario], ReadinessReport]) -> None:
    report = run(sc.scenario_cpu_laptop)
    assert report.verdict is Verdict.READY, [
        c for c in report.checks if c.status not in (Status.PASS, Status.INFO)
    ]
    assert report.exit_code is ExitCode.OK
    assert status(report, "cpu.isa") is Status.PASS
    assert status(report, "gpu.present") is Status.INFO
    assert report.recommendation.runtime == "llama.cpp"
    assert report.recommendation.llama_cpp_backend == "cpu"


def test_nvidia_workstation_checks(run: Callable[[Scenario], ReadinessReport]) -> None:
    report = run(sc.scenario_nvidia_workstation)
    assert report.verdict is Verdict.READY
    assert status(report, "nvidia.cc.0000:01:00.0") is Status.PASS
    assert status(report, "nvidia.driver.0000:01:00.0") is Status.PASS
    assert status(report, "gpu.nodes.0000:01:00.0") is Status.PASS
    assert report.recommendation.llama_cpp_backend == "cuda"


def test_pascal_gpu_warns(tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext) -> None:
    sc.scenario_nvidia_workstation(tree, fake_runner, csv="nvidia-smi-query-pascal.csv")
    report = evaluate(app_ctx)
    assert status(report, "nvidia.cc.0000:01:00.0") is Status.WARN
    assert report.verdict is Verdict.READY_WITH_WARNINGS
    assert report.exit_code is ExitCode.DEGRADED
    assert report.recommendation.llama_cpp_backend == "vulkan"


def test_no_driver_and_secure_boot(run: Callable[[Scenario], ReadinessReport]) -> None:
    report = run(sc.scenario_nvidia_no_driver)
    assert status(report, "gpu.driver.0000:01:00.0") is Status.WARN
    assert status(report, "nvidia.cc.0000:01:00.0") is Status.WARN  # unknown
    sb = report.by_id("secureboot")
    assert sb is not None
    assert sb.status is Status.WARN
    assert "MOK" in (sb.remediation or "")
    assert any("not usable yet" in n for n in report.recommendation.notes)


def test_amd_radeon_and_unsupported_target(
    tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext
) -> None:
    sc.scenario_amd_radeon(tree, fake_runner)
    report = evaluate(app_ctx)
    assert status(report, "amd.gfx.0000:03:00.0") is Status.PASS
    assert report.recommendation.llama_cpp_backend == "rocm"
    tree.fixture("/sys/class/kfd/kfd/topology/nodes/1/properties", "kfd-node-gfx1032.properties")
    report = evaluate(app_ctx)
    assert status(report, "amd.gfx.0000:03:00.0") is Status.WARN
    assert report.recommendation.llama_cpp_backend == "vulkan"


def test_intel_npu_is_reported(run: Callable[[Scenario], ReadinessReport]) -> None:
    report = run(sc.scenario_intel_arc_npu)
    assert status(report, "npu.0000:00:0b.0") is Status.PASS
    assert report.recommendation.runtime == "OpenVINO Model Server"
    assert report.recommendation.llama_cpp_backend == "sycl"


def test_dpu_lpu_tpu_are_info(
    run: Callable[[Scenario], ReadinessReport], tree: HostTree, app_ctx: AppContext
) -> None:
    report = run(sc.scenario_bluefield)
    assert status(report, "dpu.0000:05:00.0") is Status.INFO
    assert status(report, "lpu.0000:06:00.0") is Status.INFO
    sc.scenario_coral(tree, FakeRunner(app_ctx.console))
    assert status(evaluate(app_ctx), "tpu.0000:04:00.0") is Status.INFO


def test_alpine_musl_not_ready(
    tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext
) -> None:
    sc.scenario_alpine(tree, fake_runner)
    alpine = classify({"ID": "alpine", "VERSION_ID": "3.23.0", "PRETTY_NAME": "Alpine"})
    report = evaluate(app_ctx, distro=alpine)
    assert report.verdict is Verdict.NOT_READY
    assert report.exit_code is ExitCode.PRECHECK
    assert status(report, "distro.tier") is Status.FAIL
    assert status(report, "systemd") is Status.FAIL
    assert status(report, "libc") is Status.WARN
    assert any("musl" in n for n in report.recommendation.notes)


def test_missing_distro_fails(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    assert status(evaluate(app_ctx, distro=None), "distro.tier") is Status.FAIL


def test_tier2_warns(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    jammy = classify({"ID": "ubuntu", "VERSION_ID": "22.04"})
    assert status(evaluate(app_ctx, distro=jammy), "distro.tier") is Status.WARN


@pytest.mark.parametrize(
    ("meminfo", "cgroup", "expected"),
    [
        ("meminfo-32g", None, Status.PASS),
        ("meminfo-32g", str(12 * GIB), Status.WARN),
        ("meminfo-6g-noswap", None, Status.FAIL),
    ],
)
def test_ram_thresholds(
    tree: HostTree, app_ctx: AppContext, meminfo: str, cgroup: str | None, expected: Status
) -> None:
    tree.base().memory(meminfo, cgroup_max=cgroup)
    report = evaluate(app_ctx)
    assert status(report, "memory.total") is expected
    if meminfo == "meminfo-6g-noswap":
        assert status(report, "memory.swap") is Status.INFO
        assert status(report, "memory.available") is Status.WARN


def test_memory_pressure_and_cgroup_v1(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base().memory(psi_memory_avg60=25.0)
    tree.p("/sys/fs/cgroup/cgroup.controllers").unlink()
    report = evaluate(app_ctx)
    assert status(report, "memory.pressure") is Status.WARN
    assert status(report, "cgroup.version") is Status.WARN


@pytest.mark.parametrize(("minimum", "expected"), [(0, Status.PASS), (10**6, Status.FAIL)])
def test_disk_threshold(
    tree: HostTree, app_ctx: AppContext, minimum: float, expected: Status
) -> None:
    tree.base()
    settings = Settings.model_validate({"models": {"min_free_disk_gib": minimum}})
    assert status(evaluate(app_ctx, settings=settings), "storage.free") is expected


def test_rotational_and_network_fs(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base().storage(rotational=True)
    assert status(evaluate(app_ctx), "storage.media") is Status.WARN
    tree.storage(fstype="nfs4")
    check = evaluate(app_ctx).by_id("storage.media")
    assert check is not None
    assert "network filesystem" in check.detail


def test_cpu_without_avx_in_vm(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base().cpu("cpuinfo-x86-novx-vm")
    report = evaluate(app_ctx)
    check = report.by_id("cpu.isa")
    assert check is not None
    assert check.status is Status.WARN
    assert "hypervisor" in check.detail
    assert status(report, "virtualization") is Status.INFO


def test_aarch64_and_unsupported_arch(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base().cpu("cpuinfo-aarch64", arch="aarch64")
    report = evaluate(app_ctx)
    assert status(report, "cpu.arch") is Status.PASS
    assert status(report, "cpu.isa") is Status.PASS
    tree.write("/proc/sys/kernel/arch", "riscv64\n")
    assert status(evaluate(app_ctx), "cpu.arch") is Status.FAIL


def test_ports_and_container_engine_for_vllm(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    settings = Settings.model_validate({"runtimes": {"vllm": {"enabled": True}}})

    def busy(host: str, port: int) -> str:
        assert host == "127.0.0.1"
        return "in use" if port == 8000 else "free"

    report = evaluate(app_ctx, settings=settings, ports=busy)
    assert status(report, "port.8000") is Status.WARN
    assert status(report, "port.8443") is Status.PASS
    assert status(report, "port.9931") is Status.PASS
    assert status(report, "container.engine") is Status.WARN


def test_bind_test_detects_busy_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        assert bind_test("127.0.0.1", port) == "in use"
    assert bind_test("127.0.0.1", port) == "free"


def test_report_to_dict_and_run_system_check(
    tree: HostTree, app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree.base()
    app_ctx.console.json_mode = True
    report = run_system_check(app_ctx, port_checker=free)
    out = app_ctx.console._out.getvalue()  # type: ignore[attr-defined]
    data = json.loads(out)
    assert data == json.loads(json.dumps(report.to_dict()))
    assert data["verdict"] == "ready"
    assert data["exit_code"] == 0
    assert data["distribution"]["id"] == "ubuntu"
    assert {"id", "title", "status", "detail", "remediation"} <= set(data["checks"][0])
    assert "Estimates only" in data["recommendation"]["disclaimer"]


def test_human_rendering(tree: HostTree, app_ctx: AppContext, console_stream: object) -> None:
    sc.scenario_alpine(tree, FakeRunner(app_ctx.console))
    report = run_system_check(app_ctx, port_checker=free)
    text = console_stream.getvalue()  # type: ignore[attr-defined]
    assert report.verdict is Verdict.NOT_READY
    assert "[FAIL] systemd: not running as init" in text
    assert "verdict: NOT_READY (exit code 4)" in text
    assert "Recommendations (estimates, not guarantees)" in text
