"""HostFacts parsing: real inventory shape, tolerance to missing keys."""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware.model import (
    Accelerator,
    AcceleratorKind,
    BlockDevice,
    CpuInfo,
    Inventory,
    MemoryInfo,
    NetworkInfo,
    SoftwareInfo,
    StorageInfo,
)
from local_ai_infra.tuning.facts import GIB, HostFacts, probe_host_state
from tests.conftest import FakeRunner
from tests.unit.tuning.fixtures import BUILDERS


def test_parses_real_inventory_dataclasses() -> None:
    inventory = Inventory(
        cpu=CpuInfo(
            arch="x86_64",
            vendor="GenuineIntel",
            physical_cores=8,
            threads=16,
            numa_nodes=1,
            flags=frozenset({"avx2"}),
        ),
        memory=MemoryInfo(total_bytes=32 * GIB, swap_total_bytes=0),
        accelerators=(
            Accelerator(
                kind=AcceleratorKind.GPU,
                vendor="NVIDIA Corporation",
                model="RTX",
                memory_bytes=12 * GIB,
                compute_capability="8.6",
                usable_for_inference=True,
                pci_address="0000:01:00.0",
            ),
        ),
        storage=StorageInfo(
            model_store_device="nvme0n1",
            block_devices=(BlockDevice("nvme0n1", nvme=True, scheduler="none"),),
        ),
        network=NetworkInfo(),
        software=SoftwareInfo(python_version="3.12", systemd=True),
    )
    facts = HostFacts.from_inventory_dict(inventory.to_dict())
    assert facts.physical_cores == 8
    assert facts.cpu_flags == frozenset({"avx2"})
    assert facts.effective_memory == 32 * GIB
    assert facts.gpus[0].vendor == "nvidia"
    assert facts.gpus[0].cc == (8, 6)
    assert facts.discrete_gpus == facts.gpus
    assert facts.disks[0].scheduler == "none"
    assert facts.systemd is True


def test_empty_inventory_is_tolerated() -> None:
    facts = HostFacts.from_inventory_dict({})
    assert facts.physical_cores is None
    assert facts.gpus == ()
    assert "cpu" in facts.unknown
    assert "accelerators" in facts.unknown


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_every_fixture_parses(name: str) -> None:
    facts = HostFacts.from_inventory_dict(BUILDERS[name]())
    assert facts.physical_cores
    assert facts.memory_total


def test_vendor_classification_and_npu() -> None:
    assert [g.vendor for g in HostFacts.from_inventory_dict(BUILDERS["amd_radeon"]()).gpus] == [
        "amd"
    ]
    arc = HostFacts.from_inventory_dict(BUILDERS["intel_arc_npu"]())
    assert arc.gpus[0].vendor == "intel"
    assert arc.npus == 1
    laptop = HostFacts.from_inventory_dict(BUILDERS["laptop_low_ram"]())
    assert laptop.discrete_gpus == ()
    vm = HostFacts.from_inventory_dict(BUILDERS["vm_no_hugepages"]())
    assert vm.is_virtual


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_probe_host_state_reads_fake_root(
    app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner
) -> None:
    _write(fake_root, "/proc/sys/vm/swappiness", "60\n")
    _write(fake_root, "/proc/sys/vm/overcommit_memory", "0\n")
    _write(fake_root, "/sys/kernel/mm/transparent_hugepage/enabled", "always [madvise] never\n")
    _write(fake_root, "/sys/devices/system/cpu/cpufreq/policy0/scaling_governor", "powersave\n")
    _write(
        fake_root,
        "/sys/devices/system/cpu/cpufreq/policy0/scaling_available_governors",
        "performance powersave\n",
    )
    _write(fake_root, "/sys/devices/system/node/node0/cpulist", "0-7\n")
    _write(fake_root, "/sys/class/power_supply/BAT0/status", "Discharging\n")
    fake_runner.available = {"systemctl", "tuned-adm"}
    fake_runner.script[("tuned-adm", "active")] = (0, "Current active profile: balanced\n", "")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "disabled\n", "")
    facts = HostFacts.from_inventory_dict(BUILDERS["rtx_24gb"]())
    state = probe_host_state(app_ctx, facts)
    assert state.sysctl["vm.swappiness"] == "60"
    assert state.thp_mode == "madvise"
    assert state.governors == ("powersave",)
    assert state.tuned_profile == "balanced"
    assert state.persistenced_unit is True
    assert state.persistenced_enabled is False
    assert state.battery is True
    assert state.numa_cpulists == {0: "0-7"}
    # read-only: only non-mutating probes were executed
    assert all(c[0] in ("tuned-adm", "systemctl") for c in fake_runner.calls)
