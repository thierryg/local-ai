from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware import AcceleratorKind, collect_inventory
from local_ai_infra.hardware.gpu import cuda_for_driver, gfx_from_version
from local_ai_infra.hardware.model import GIB, MIB, Accelerator, Inventory
from local_ai_infra.hardware.pci import PciIdDatabase, normalize_address
from local_ai_infra.hardware.probes import registered_probes
from tests.conftest import FakeRunner
from tests.unit.hardware import conftest as sc
from tests.unit.hardware.conftest import HostTree, Scenario

Build = Callable[[Scenario], HostTree]


def _one(inv: Inventory, kind: AcceleratorKind) -> Accelerator:
    found = inv.of_kind(kind)
    assert len(found) == 1, found
    return found[0]


def test_cpu_is_always_listed_as_accelerator(build: Build, app_ctx: AppContext) -> None:
    build(sc.scenario_cpu_laptop)
    inv = collect_inventory(app_ctx)
    cpu = _one(inv, AcceleratorKind.CPU)
    assert cpu.usable_for_inference
    assert "simd" in cpu.compute_api
    assert "openvino" in cpu.compute_api
    assert inv.gpus == ()


def test_nvidia_workstation_via_nvidia_smi(
    build: Build, app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    build(sc.scenario_nvidia_workstation)
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.model == "NVIDIA GeForce RTX 4090"
    assert gpu.vendor == "NVIDIA Corporation"  # from the host pci.ids
    assert gpu.pci_address == "0000:01:00.0"
    assert gpu.pci_id == "10de:2684"
    assert gpu.memory_bytes == 24564 * MIB
    assert gpu.compute_capability == "8.9"
    assert gpu.driver == "nvidia"
    assert gpu.driver_version == "620.73.04"
    assert gpu.cuda_version == "13.5"  # derived from the R620 branch
    assert gpu.compute_api == ("cuda", "vulkan")
    assert "/dev/nvidiactl" in gpu.device_nodes
    assert gpu.usable_for_inference
    assert gpu.source == "nvidia-smi"
    assert (
        "nvidia-smi",
        "--query-gpu=pci.bus_id,name,memory.total,driver_version,compute_cap",
        "--format=csv,noheader,nounits",
    ) in fake_runner.calls


def test_nvidia_without_tools_reports_unknowns(
    build: Build, app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    build(sc.scenario_nvidia_workstation)
    fake_runner.available.clear()
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.memory_bytes is None
    assert gpu.compute_capability is None
    assert gpu.driver_version == "620.73.04"  # /sys/module/nvidia/version
    assert any("NVML and nvidia-smi unavailable" in n for n in gpu.notes)
    assert gpu.model == "AD102 [GeForce RTX 4090]"  # pci.ids name


def test_nvidia_no_driver(build: Build, app_ctx: AppContext) -> None:
    build(sc.scenario_nvidia_no_driver)
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.driver is None
    assert not gpu.usable_for_inference
    assert gpu.compute_api == ()
    assert any("no kernel driver bound" in n for n in gpu.notes)


def test_nvidia_nouveau(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    tree.pci("0000:01:00.0", 0x10DE, 0x2684, 0x030000, "nouveau", drm=("card0",))
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.compute_api == ("vulkan",)
    assert any("nouveau conflicts" in n for n in gpu.notes)


def test_nvidia_device_nodes_only_in_container(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    for node in ("nvidiactl", "nvidia0", "nvidia-uvm"):
        tree.write(f"/dev/{node}")
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.pci_address is None
    assert gpu.source == "device-nodes"
    assert "PCI not visible" in gpu.notes[0]


def test_amd_radeon_rocm(build: Build, app_ctx: AppContext) -> None:
    build(sc.scenario_amd_radeon)
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.gfx_target == "gfx1100"
    assert gpu.memory_bytes == 24 * GIB
    assert gpu.segment == "consumer"
    assert gpu.compute_api == ("rocm", "hip", "vulkan")
    assert "/dev/kfd" in gpu.device_nodes
    assert "/dev/dri/renderD128" in gpu.device_nodes
    assert gpu.usable_for_inference


def test_amd_unsupported_gfx_falls_back_to_vulkan(
    tree: HostTree, app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    sc.scenario_amd_radeon(tree, fake_runner, kfd="kfd-node-gfx1032.properties")
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.gfx_target == "gfx1032"
    assert gpu.compute_api == ("vulkan",)
    assert any("not in the ROCm 10.2 support matrix" in n for n in gpu.notes)


def test_amd_instinct_segment(tree: HostTree, app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    sc.scenario_amd_radeon(tree, fake_runner, kfd="kfd-node-gfx942.properties")
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.gfx_target == "gfx942"
    assert gpu.segment == "datacenter"


def test_amd_without_kfd_is_unverified(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    tree.pci("0000:03:00.0", 0x1002, 0x744C, 0x030000, "amdgpu", drm=("renderD128",))
    gpu = _one(collect_inventory(app_ctx), AcceleratorKind.GPU)
    assert gpu.gfx_target is None
    assert gpu.compute_api == ("vulkan",)
    assert any("unverified" in n for n in gpu.notes)


def test_intel_arc_igpu_and_npu(build: Build, app_ctx: AppContext) -> None:
    build(sc.scenario_intel_arc_npu)
    inv = collect_inventory(app_ctx)
    gpus = {g.pci_address: g for g in inv.gpus}
    igpu, arc = gpus["0000:00:02.0"], gpus["0000:03:00.0"]
    assert igpu.segment == "integrated"
    assert igpu.shared_memory
    assert arc.segment == "discrete"
    assert arc.model == "DG2 [Arc A770]"
    assert "sycl" in arc.compute_api
    assert arc.usable_for_inference
    npu = _one(inv, AcceleratorKind.NPU)
    assert npu.driver == "intel_vpu"
    assert npu.device_nodes == ("/dev/accel/accel0",)
    assert npu.compute_api == ("openvino", "level-zero")
    assert npu.usable_for_inference


def test_coral_pcie_tpu(build: Build, app_ctx: AppContext) -> None:
    build(sc.scenario_coral)
    tpu = _one(collect_inventory(app_ctx), AcceleratorKind.TPU)
    assert tpu.pci_id == "1ac1:089a"
    assert tpu.driver == "apex"
    assert tpu.device_nodes == ("/dev/apex_0",)
    assert not tpu.usable_for_inference
    assert any("Cloud TPUs" in n for n in tpu.notes)


def test_coral_usb_is_flagged_unverified(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    tree.write("/sys/bus/usb/devices/1-2/idVendor", "18d1\n")
    tree.write("/sys/bus/usb/devices/1-2/idProduct", "9302\n")
    tree.write("/sys/bus/usb/devices/1-3/idVendor", "046d\n")
    tree.write("/sys/bus/usb/devices/1-3/idProduct", "c52b\n")
    tpu = _one(collect_inventory(app_ctx), AcceleratorKind.TPU)
    assert tpu.source == "usb"
    assert "not verified" in tpu.notes[0]


def test_bluefield_dpu_grouped_per_slot_and_groq_lpu(build: Build, app_ctx: AppContext) -> None:
    build(sc.scenario_bluefield)
    inv = collect_inventory(app_ctx)
    dpu = _one(inv, AcceleratorKind.DPU)
    assert dpu.model.startswith("NVIDIA BlueField: MT42822 BlueField-2")
    assert "2 PCI function(s)" in dpu.notes[0]
    assert "not used for inference" in dpu.notes[0]
    lpu = _one(inv, AcceleratorKind.LPU)
    assert lpu.vendor == "Groq"
    assert lpu.model == "TSP [GroqChip]"
    assert "cloud service" in lpu.notes[0]


def test_pensando_and_generic_accelerators(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    tree.pci("0000:07:00.0", 0x1DD8, 0x0002, 0x060400)
    tree.pci("0000:08:00.0", 0x1E52, 0x401E, 0x120000)  # Tenstorrent Wormhole
    tree.pci("0000:09:00.0", 0xABCD, 0x0001, 0x120000)  # unknown vendor
    inv = collect_inventory(app_ctx)
    assert _one(inv, AcceleratorKind.DPU).model.startswith("AMD Pensando")
    others = inv.of_kind(AcceleratorKind.OTHER)
    assert len(others) == 2
    assert any("Tenstorrent" in o.notes[0] for o in others)
    assert any("unknown accelerator" in o.notes[0] for o in others)


def test_platform_accel_node_without_pci(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    tree.mkdir("/sys/devices/platform/fdab0000.npu/driver")
    tree.link("/sys/class/accel/accel0/device", "../../../devices/platform/fdab0000.npu")
    npu = _one(collect_inventory(app_ctx), AcceleratorKind.NPU)
    assert npu.source == "accel-class"
    assert npu.model == "accel device fdab0000.npu"


def test_registry_order_ends_with_generic_probe() -> None:
    names = [p.name for p in registered_probes()]
    assert names[:3] == ["nvidia-gpu", "amd-gpu", "intel-gpu"]
    assert names[-1] == "generic-accelerator"


@pytest.mark.parametrize(
    ("value", "target"),
    [(110000, "gfx1100"), (90010, "gfx90a"), (90402, "gfx942"), (110501, "gfx1151"), (0, None)],
)
def test_gfx_from_version(value: int, target: str | None) -> None:
    assert gfx_from_version(value) == target


@pytest.mark.parametrize(
    ("driver", "cuda"),
    [
        ("620.73.04", "13.5"),
        ("580.95.05", "13.0"),
        ("550.163.01", "12.x"),
        ("470.1", None),
        (None, None),
        ("garbage", None),
    ],
)
def test_cuda_for_driver(driver: str | None, cuda: str | None) -> None:
    assert cuda_for_driver(driver) == cuda


def test_normalize_address() -> None:
    assert normalize_address("00000000:02:00.0") == "0000:02:00.0"
    assert normalize_address("02:00.0") == "0000:02:00.0"
    assert normalize_address("weird") == "weird"


def test_pci_ids_parser() -> None:
    db = PciIdDatabase.parse(
        "# c\n10de  NVIDIA Corporation\n\t2684  AD102\n\t\t1 2  sub\n"
        "zzzz  bad\nC 03  Display\n\t00  VGA\n"
    )
    assert db.vendor_name(0x10DE) == "NVIDIA Corporation"
    assert db.device_name(0x10DE, 0x2684) == "AD102"
    assert db.vendor_name(0x0003) is None


def test_inventory_to_dict_is_json_ready(build: Build, app_ctx: AppContext) -> None:
    build(sc.scenario_intel_arc_npu)
    inv = collect_inventory(app_ctx)
    data = json.loads(json.dumps(inv.to_dict()))
    assert {a["kind"] for a in data["accelerators"]} == {"cpu", "gpu", "npu"}
    assert isinstance(data["cpu"]["flags"], list)
    assert inv.section("accelerators") == data["accelerators"]
    with pytest.raises(KeyError):
        inv.section("bogus")
