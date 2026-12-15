"""Fake /proc, /sys and /dev trees for hardware probes.

``HostTree`` writes files under ``fake_root``; scenario builders compose a whole machine
(CPU-only laptop, NVIDIA workstation, AMD Radeon, Intel Arc + NPU, Coral, BlueField, Alpine,
GPU without driver). Device nodes are plain files: probes only test existence/access.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware.hostfs import ProbeEnv
from tests.conftest import FIXTURES, FakeRunner

HW = FIXTURES / "hardware"


class HostTree:
    def __init__(self, root: Path) -> None:
        self.root = root

    def p(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    def write(self, absolute: str, content: str | bytes = "") -> HostTree:
        path = self.p(absolute)
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return self

    def fixture(self, absolute: str, name: str) -> HostTree:
        return self.write(absolute, (HW / name).read_text(encoding="utf-8"))

    def link(self, absolute: str, target: str) -> HostTree:
        path = self.p(absolute)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            path.unlink()
        os.symlink(target, path)
        return self

    def mkdir(self, absolute: str) -> HostTree:
        self.p(absolute).mkdir(parents=True, exist_ok=True)
        return self

    # -- building blocks --------------------------------------------------------------------
    def cpu(
        self,
        cpuinfo: str = "cpuinfo-x86-avx2",
        *,
        arch: str | None = "x86_64",
        cores: int = 2,
        threads_per_core: int = 1,
        numa: int = 1,
        freq_khz: int | None = 5000000,
    ) -> HostTree:
        self.fixture("/proc/cpuinfo", cpuinfo)
        if arch:
            self.write("/proc/sys/kernel/arch", arch + "\n")
        total = cores * threads_per_core
        self.write("/sys/devices/system/cpu/online", f"0-{total - 1}\n")
        for cpu in range(total):
            base = f"/sys/devices/system/cpu/cpu{cpu}/topology"
            self.write(f"{base}/physical_package_id", "0\n")
            self.write(f"{base}/core_id", f"{cpu // threads_per_core}\n")
        if freq_khz:
            self.write("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", f"{freq_khz}\n")
        for idx, (level, ctype, size) in enumerate(
            [
                (1, "Data", "48K"),
                (1, "Instruction", "32K"),
                (2, "Unified", "1280K"),
                (3, "Unified", "18432K"),
            ]
        ):
            base = f"/sys/devices/system/cpu/cpu0/cache/index{idx}"
            self.write(f"{base}/level", f"{level}\n").write(f"{base}/type", ctype + "\n")
            self.write(f"{base}/size", size + "\n")
        for node in range(numa):
            self.mkdir(f"/sys/devices/system/node/node{node}")
        return self

    def memory(
        self,
        meminfo: str = "meminfo-32g",
        *,
        cgroup_max: str | None = None,
        psi_memory_avg60: float = 0.0,
    ) -> HostTree:
        self.fixture("/proc/meminfo", meminfo)
        for res in ("cpu", "io"):
            self.write(
                f"/proc/pressure/{res}",
                "some avg10=0.00 avg60=0.50 avg300=0.00 total=1\n"
                "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n",
            )
        self.write(
            "/proc/pressure/memory",
            f"some avg10=0.00 avg60={psi_memory_avg60:.2f} avg300=0.00 total=1\n"
            "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n",
        )
        self.write("/sys/fs/cgroup/cgroup.controllers", "cpu memory io\n")
        self.write("/proc/self/cgroup", "0::/system.slice/local-ai.service\n")
        self.write("/sys/fs/cgroup/system.slice/memory.max", "max\n")
        self.write(
            "/sys/fs/cgroup/system.slice/local-ai.service/memory.max", (cgroup_max or "max") + "\n"
        )
        return self

    def pci(
        self,
        address: str,
        vendor: int,
        device: int,
        klass: int,
        driver: str | None = None,
        *,
        drm: tuple[str, ...] = (),
        files: dict[str, str] | None = None,
    ) -> HostTree:
        base = f"/sys/bus/pci/devices/{address}"
        self.write(f"{base}/vendor", f"0x{vendor:04x}\n")
        self.write(f"{base}/device", f"0x{device:04x}\n")
        self.write(f"{base}/class", f"0x{klass:06x}\n")
        self.write(f"{base}/numa_node", "-1\n")
        if driver:
            self.link(f"{base}/driver", f"../../../bus/pci/drivers/{driver}")
        for node in drm:
            self.mkdir(f"{base}/drm/{node}")
            self.write(f"/dev/dri/{node}")
        for name, value in (files or {}).items():
            self.write(f"{base}/{name}", value)
        return self

    def module(self, name: str, version: str | None = None) -> HostTree:
        self.mkdir(f"/sys/module/{name}")
        if version:
            self.write(f"/sys/module/{name}/version", version + "\n")
        return self

    def storage(self, *, rotational: bool = False, fstype: str = "ext4") -> HostTree:
        self.write(
            "/proc/self/mounts",
            f"/dev/nvme0n1p2 / {fstype} rw,relatime 0 0\n"
            "proc /proc proc rw 0 0\n"
            "/dev/mapper/vg-data /srv\\040data xfs rw 0 0\n",
        )
        base = "/sys/block/nvme0n1"
        self.write(f"{base}/size", "1953525168\n")
        self.write(f"{base}/queue/rotational", f"{int(rotational)}\n")
        self.write(f"{base}/queue/nr_requests", "1023\n")
        self.write(f"{base}/queue/scheduler", "[none] mq-deadline\n")
        self.write(f"{base}/device/model", "Samsung SSD 990 PRO 2TB\n")
        self.mkdir("/sys/block/loop0")
        self.mkdir("/var/lib")
        return self

    def network(self) -> HostTree:
        self.write("/sys/class/net/eth0/operstate", "up\n")
        self.write("/sys/class/net/eth0/mtu", "1500\n")
        self.write("/sys/class/net/eth0/speed", "10000\n")
        self.link("/sys/class/net/eth0/device/driver", "../../../bus/pci/drivers/ixgbe")
        self.write("/sys/class/net/lo/operstate", "unknown\n")
        self.write("/sys/class/net/lo/mtu", "65536\n")
        self.write(
            "/proc/net/route",
            "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\t"
            "Window\tIRTT\n"
            "eth0\t00000000\t0100A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
            "eth0\t0000A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n",
        )
        self.write(
            "/proc/net/ipv6_route",
            "00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
            "fe800000000000000000000000000001 00000400 00000001 00000000 00000003 "
            "eth0\n",
        )
        return self

    def software(
        self,
        *,
        libc: str = "glibc",
        systemd: bool = True,
        secure_boot: int | None = 0,
        selinux: str | None = None,
        apparmor: bool = True,
    ) -> HostTree:
        self.write("/proc/sys/kernel/osrelease", "6.8.0-49-generic\n")
        if libc == "musl":
            self.write("/lib/ld-musl-x86_64.so.1")
        else:
            self.write("/lib64/ld-linux-x86-64.so.2")
        if systemd:
            self.mkdir("/run/systemd/system")
        if secure_boot is not None:
            self.mkdir("/sys/firmware/efi")
            self.write(
                "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c",
                bytes([6, 0, 0, 0, secure_boot]),
            )
        if selinux is not None:
            self.write("/sys/fs/selinux/enforce", selinux + "\n")
        if apparmor:
            self.write("/sys/module/apparmor/parameters/enabled", "Y\n")
        self.write("/etc/os-release", (FIXTURES / "os-release" / "ubuntu-24.04").read_text())
        return self

    def pci_ids(self) -> HostTree:
        return self.fixture("/usr/share/misc/pci.ids", "pci.ids")

    def base(self) -> HostTree:
        """A complete, healthy CPU-only machine; scenarios add devices on top."""
        self.cpu().memory().storage().network().software().pci_ids()
        return self.config()

    def config(self, min_free_disk_gib: float = 0.5) -> HostTree:
        """Operator config; a small disk minimum keeps tests independent of the tmp disk."""
        return self.write(
            "/etc/local-ai/config.yaml", f"models:\n  min_free_disk_gib: {min_free_disk_gib}\n"
        )


# -- scenarios -------------------------------------------------------------------------------
def scenario_cpu_laptop(t: HostTree, runner: FakeRunner) -> None:
    t.base()
    t.pci("0000:00:1f.6", 0x8086, 0x0DC5, 0x020000, "e1000e")


def scenario_nvidia_workstation(
    t: HostTree, runner: FakeRunner, csv: str = "nvidia-smi-query.csv"
) -> None:
    t.base().memory("meminfo-128g")
    t.pci("0000:01:00.0", 0x10DE, 0x2684, 0x030000, "nvidia", drm=("card0", "renderD128"))
    if "2gpu" in csv:
        t.pci("0000:02:00.0", 0x10DE, 0x2331, 0x030200, "nvidia")
    t.module("nvidia", "620.73.04")
    for node in ("nvidiactl", "nvidia0", "nvidia1", "nvidia-uvm", "nvidia-modeset"):
        t.write(f"/dev/{node}")
    runner.available.add("nvidia-smi")
    runner.script[("nvidia-smi",)] = (0, (HW / csv).read_text(), "")


def scenario_amd_radeon(
    t: HostTree, runner: FakeRunner, kfd: str = "kfd-node-gfx1100.properties"
) -> None:
    t.base()
    t.pci(
        "0000:03:00.0",
        0x1002,
        0x744C,
        0x030000,
        "amdgpu",
        drm=("card0", "renderD128"),
        files={"mem_info_vram_total": str(24 * 1024**3) + "\n"},
    )
    t.module("amdgpu")
    t.write("/dev/kfd")
    t.fixture("/sys/class/kfd/kfd/topology/nodes/0/properties", "kfd-node-cpu.properties")
    t.fixture("/sys/class/kfd/kfd/topology/nodes/1/properties", kfd)


def scenario_intel_arc_npu(t: HostTree, runner: FakeRunner) -> None:
    t.base()
    t.pci("0000:00:02.0", 0x8086, 0xA7A0, 0x030000, "i915", drm=("card1", "renderD129"))
    t.pci("0000:03:00.0", 0x8086, 0x56A0, 0x030000, "i915", drm=("card0", "renderD128"))
    t.pci("0000:00:0b.0", 0x8086, 0x7D1D, 0x120000, "intel_vpu")
    t.module("i915").module("intel_vpu")
    t.link("/sys/class/accel/accel0/device", "../../../bus/pci/devices/0000:00:0b.0")
    t.write("/dev/accel/accel0")


def scenario_coral(t: HostTree, runner: FakeRunner) -> None:
    t.base()
    t.pci("0000:04:00.0", 0x1AC1, 0x089A, 0x088000, "apex")
    t.module("apex").module("gasket")
    t.write("/dev/apex_0")


def scenario_bluefield(t: HostTree, runner: FakeRunner) -> None:
    t.base()
    t.pci("0000:05:00.0", 0x15B3, 0xA2D6, 0x020000, "mlx5_core")
    t.pci("0000:05:00.1", 0x15B3, 0xA2D6, 0x020000, "mlx5_core")
    t.pci("0000:06:00.0", 0x1DE0, 0x0000, 0x120000)


def scenario_alpine(t: HostTree, runner: FakeRunner) -> None:
    t.cpu().memory().storage().network().pci_ids().config()
    t.software(libc="musl", systemd=False, secure_boot=None, apparmor=False)
    t.write("/etc/os-release", (FIXTURES / "os-release" / "alpine").read_text())


def scenario_nvidia_no_driver(t: HostTree, runner: FakeRunner) -> None:
    t.base().software(secure_boot=1)
    t.pci("0000:01:00.0", 0x10DE, 0x2684, 0x030000, None)


Scenario = Callable[[HostTree, FakeRunner], None]


@pytest.fixture
def tree(fake_root: Path) -> HostTree:
    return HostTree(fake_root)


@pytest.fixture
def env(app_ctx: AppContext) -> ProbeEnv:
    return ProbeEnv.from_context(app_ctx)


@pytest.fixture
def build(tree: HostTree, fake_runner: FakeRunner) -> Callable[[Scenario], HostTree]:
    def _build(scenario: Scenario) -> HostTree:
        scenario(tree, fake_runner)
        return tree

    return _build
