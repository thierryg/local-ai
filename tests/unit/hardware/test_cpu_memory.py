from __future__ import annotations

from local_ai_infra.hardware.cpu import probe_cpu
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.memory import parse_pressure, probe_memory
from local_ai_infra.hardware.model import GIB
from tests.conftest import FakeRunner
from tests.unit.hardware.conftest import HostTree


def test_cpu_laptop_avx2(tree: HostTree, env: ProbeEnv) -> None:
    tree.cpu(cores=4, threads_per_core=2)
    cpu = probe_cpu(env)
    assert cpu.arch == "x86_64"
    assert cpu.vendor == "GenuineIntel"
    assert cpu.model == "13th Gen Intel(R) Core(TM) i7-1360P"
    assert (cpu.sockets, cpu.physical_cores, cpu.threads) == (1, 4, 8)
    assert cpu.max_freq_mhz == 5000.0
    assert cpu.has("avx2", "avx_vnni", "fma")
    assert not cpu.has("avx512f")
    assert "pge" not in cpu.flags  # only inference-relevant flags are kept
    assert cpu.numa_nodes == 1
    assert [c.size for c in cpu.caches] == ["48K", "32K", "1280K", "18432K"]
    assert cpu.hypervisor is None
    assert cpu.container is None
    assert cpu.unknown == {}


def test_cpu_server_avx512_amx_and_numa(tree: HostTree, env: ProbeEnv) -> None:
    tree.cpu("cpuinfo-x86-server-amx", cores=8, numa=2)
    cpu = probe_cpu(env)
    assert cpu.has("avx512f", "avx512_bf16", "avx512_vnni", "amx_tile", "amx_bf16", "amx_int8")
    assert cpu.numa_nodes == 2


def test_cpu_aarch64_features_and_implementer(tree: HostTree, env: ProbeEnv) -> None:
    tree.cpu("cpuinfo-aarch64", arch=None, freq_khz=None)
    cpu = probe_cpu(env)
    assert cpu.arch == "aarch64"  # inferred from "CPU architecture: 8"
    assert cpu.vendor == "Ampere"
    assert cpu.model == "part 0xac3"
    assert cpu.has("asimd", "sve", "sve2", "i8mm", "bf16")
    assert cpu.max_freq_mhz is None
    assert "cpufreq" in cpu.unknown["max_freq_mhz"]


def test_cpu_vm_without_cpufreq_reports_reasons(tree: HostTree, env: ProbeEnv) -> None:
    tree.cpu("cpuinfo-x86-novx-vm", freq_khz=None)
    tree.write("/sys/hypervisor/type", "xen\n")
    tree.write("/.dockerenv")
    cpu = probe_cpu(env)
    assert cpu.max_freq_mhz == 2400.0  # from "cpu MHz"
    assert cpu.hypervisor == "xen"
    assert cpu.container == "docker"
    assert cpu.vendor == "AuthenticAMD"
    assert not cpu.has("avx")


def test_cpu_systemd_detect_virt(tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner) -> None:
    tree.cpu()
    fake_runner.available.add("systemd-detect-virt")
    fake_runner.script[("systemd-detect-virt", "--vm")] = (0, "kvm\n", "")
    fake_runner.script[("systemd-detect-virt", "--container")] = (1, "none\n", "")
    cpu = probe_cpu(env)
    assert cpu.hypervisor == "kvm"
    assert cpu.container is None
    assert ("systemd-detect-virt", "--vm") in fake_runner.calls


def test_cpu_missing_sources_are_unknown_with_reason(env: ProbeEnv) -> None:
    cpu = probe_cpu(env)
    assert cpu.arch is None
    for key in (
        "cpuinfo",
        "arch",
        "flags",
        "vendor",
        "topology",
        "max_freq_mhz",
        "numa_nodes",
        "caches",
    ):
        assert key in cpu.unknown, key
    assert cpu.to_dict()["unknown"]["arch"]


def test_memory_meminfo_psi_cgroup(tree: HostTree, env: ProbeEnv) -> None:
    tree.memory("meminfo-32g", cgroup_max=str(8 * GIB), psi_memory_avg60=12.5)
    mem = probe_memory(env)
    assert mem.total_bytes == 32768000 * 1024
    assert mem.available_bytes == 24000000 * 1024
    assert mem.swap_total_bytes == 2097148 * 1024
    assert mem.hugepage_size_bytes == 2048 * 1024
    assert mem.hugepages_total == 0
    assert mem.cgroup_version == "v2"
    assert mem.cgroup_memory_max_bytes == 8 * GIB
    assert mem.effective_total_bytes == 8 * GIB
    assert mem.pressure["memory"].some_avg60 == 12.5
    assert set(mem.pressure) == {"cpu", "memory", "io"}


def test_memory_unlimited_cgroup_and_v1(tree: HostTree, env: ProbeEnv) -> None:
    tree.memory()
    assert probe_memory(env).cgroup_memory_max_bytes is None
    tree.p("/sys/fs/cgroup/cgroup.controllers").unlink()
    tree.mkdir("/sys/fs/cgroup/memory")
    mem = probe_memory(env)
    assert mem.cgroup_version == "v1"
    assert "cgroup_memory_max_bytes" in mem.unknown


def test_memory_nothing_readable(env: ProbeEnv) -> None:
    mem = probe_memory(env)
    assert mem.total_bytes is None
    assert {"meminfo", "pressure", "cgroup_version"} <= set(mem.unknown)


def test_parse_pressure() -> None:
    psi = parse_pressure(
        "some avg10=1.00 avg60=2.50 avg300=0.00 total=5\n"
        "full avg10=0.00 avg60=0.75 avg300=0.00 total=1\n"
    )
    assert (psi.some_avg60, psi.full_avg60) == (2.5, 0.75)
