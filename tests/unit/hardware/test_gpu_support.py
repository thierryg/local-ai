"""GPU generation / compute capability inference without a driver (hardware/gpu_support.py)."""

from __future__ import annotations

from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware import collect_inventory, evaluate_readiness
from local_ai_infra.hardware.gpu_support import (
    GIB,
    INFERENCE_MIN_CC,
    RUNTIME_MIN_CC,
    assess_gpu,
    assess_inventory,
    chip_compute_capability,
    marketing_name,
    nvidia_generation,
)
from local_ai_infra.settings import Settings
from tests.unit.hardware.conftest import HostTree


def gpu(pci_id: str, model: str, **extra: Any) -> dict[str, Any]:
    return {
        "kind": "gpu",
        "vendor": "x",
        "model": model,
        "pci_address": "0000:01:00.0",
        "pci_id": pci_id,
        **extra,
    }


@pytest.mark.parametrize(
    ("chip", "cc"),
    [
        ("GF108", (2, 1)),
        ("GK107", (3, 0)),
        ("GK110", (3, 5)),
        ("GK210", (3, 7)),
        ("GM107", (5, 0)),
        ("GM204", (5, 2)),
        ("GP100", (6, 0)),
        ("GP104", (6, 1)),
        ("GV100", (7, 0)),
        ("TU104", (7, 5)),
        ("GA100", (8, 0)),
        ("GA102", (8, 6)),
        ("AD102", (8, 9)),
        ("GH100", (9, 0)),
        ("GB100", (10, 0)),
        ("GB202", (12, 0)),
    ],
)
def test_chip_table(chip: str, cc: tuple[int, int]) -> None:
    assert chip_compute_capability(chip) == cc


@pytest.mark.parametrize(
    ("device", "name", "chip", "arch", "source"),
    [
        (0x0FFE, "GK107GL [Quadro K2000]", "GK107", "Kepler", "pci-name"),
        (0x0FFE, "NVIDIA device 10de:0ffe", "GK107", "Kepler", "pci-id"),
        (0x1EB8, "TU104GL [Tesla T4]", "TU104", "Turing", "pci-name"),
        (0x2684, "NVIDIA device 10de:2684", "AD102", "Ada Lovelace", "pci-id"),
        (0x1B80, "NVIDIA device 10de:1b80", "GP104", "Pascal", "pci-id"),
        (0x2330, "GH100 [H100 SXM5 80GB]", "GH100", "Hopper", "pci-name"),
        (0x2B85, "GB202 [GeForce RTX 5090]", "GB202", "Blackwell", "pci-name"),
    ],
)
def test_generation_without_driver(
    device: int, name: str, chip: str, arch: str, source: str
) -> None:
    gen = nvidia_generation(device, name)
    assert (gen.chip, gen.architecture, gen.source) == (chip, arch, source)


def test_unknown_generation_is_not_guessed() -> None:
    gen = nvidia_generation(0x0001, "NVIDIA device 10de:0001")
    assert gen.architecture is None
    assert gen.compute_capability is None
    assert gen.source == "unknown"


def test_driver_reported_capability_wins() -> None:
    gen = nvidia_generation(0x9999, "NVIDIA device 10de:9999", "8.9")
    assert gen.compute_capability == (8, 9)
    assert gen.architecture == "Ada Lovelace"
    assert gen.source == "driver"


def test_runtime_minimums() -> None:
    assert INFERENCE_MIN_CC == (5, 0)
    assert RUNTIME_MIN_CC["llama.cpp (CUDA 13.5 build)"] == (7, 5)
    assert RUNTIME_MIN_CC["Ollama (CUDA)"] == (5, 0)


def test_marketing_name() -> None:
    assert marketing_name("GK107GL [Quadro K2000]") == "Quadro K2000"
    assert marketing_name("NVIDIA device 10de:0ffe") == "NVIDIA device 10de:0ffe"


def test_quadro_k2000_unsupported() -> None:
    """The host that motivated the step: Kepler, cc 3.0, 2 GiB, no driver bound."""
    a = assess_gpu(gpu("10de:0ffe", "GK107GL [Quadro K2000]"))
    assert a.status == "unsupported"
    assert a.supported is False
    assert a.vram_bytes == 2 * GIB
    assert a.label == "Quadro K2000 (Kepler, compute capability 3.0, 2 GiB)"
    assert "not supported by current CUDA runtimes" in a.reason
    assert "inference stays on CPU" in a.reason
    assert a.legacy_branch == 470
    assert "nvidia-driver-470-server" in a.reason
    assert a.runtimes == ()


def test_kepler_with_legacy_driver_still_unsupported() -> None:
    a = assess_gpu(
        gpu("10de:0ffe", "GK107GL [Quadro K2000]", driver="nvidia", compute_capability="3.0")
    )
    assert a.status == "unsupported"


def test_turing_without_driver_needs_driver() -> None:
    a = assess_gpu(gpu("10de:1eb8", "TU104GL [Tesla T4]"))
    assert a.status == "no-driver"
    assert a.supported is True
    assert a.needs_driver
    assert "--gpu-driver auto" in (a.remediation or "")
    assert set(a.runtimes) == set(RUNTIME_MIN_CC)


def test_unknown_nvidia_without_driver() -> None:
    a = assess_gpu(gpu("10de:0001", "NVIDIA device 10de:0001"))
    assert a.status == "no-driver"
    assert a.supported is None
    assert "unknown" in a.reason


def test_reboot_pending_status() -> None:
    a = assess_gpu(gpu("10de:1eb8", "TU104GL [Tesla T4]"), reboot_pending=True)
    assert a.status == "reboot-required"
    assert a.reason == "driver installed, reboot required"


def test_nouveau_and_vfio() -> None:
    assert assess_gpu(gpu("10de:1eb8", "TU104GL", driver="nouveau")).status == "nouveau"
    assert assess_gpu(gpu("10de:1eb8", "TU104GL", driver="vfio-pci")).status == "vfio"


def test_low_vram() -> None:
    a = assess_gpu(
        gpu(
            "10de:1f82",
            "TU117 [GeForce GTX 1650]",
            driver="nvidia",
            compute_capability="7.5",
            memory_bytes=4 * GIB,
        ),
        min_model_bytes=5 * GIB,
    )
    assert a.status == "low-vram"
    assert a.supported is False


def test_pascal_with_driver_is_ready_but_not_cuda13() -> None:
    a = assess_gpu(
        gpu("10de:1b80", "GP104 [GeForce GTX 1080]", driver="nvidia", compute_capability="6.1")
    )
    assert a.status == "ready"
    assert "CUDA 13" in a.reason
    assert a.runtimes == ("Ollama (CUDA)",)


def test_amd_and_intel_in_kernel() -> None:
    amd = assess_gpu(
        gpu(
            "1002:744c",
            "Navi 31 [Radeon RX 7900 XTX]",
            driver="amdgpu",
            gfx_target="gfx1100",
            memory_bytes=24 * GIB,
        )
    )
    assert (amd.vendor, amd.status, amd.supported) == ("amd", "ready", True)
    assert "ROCm" in amd.reason
    unbound = assess_gpu(gpu("1002:744c", "Navi 31"))
    assert unbound.status == "no-driver"
    assert "firmware-amd-graphics" in (unbound.remediation or "")
    intel = assess_gpu(gpu("8086:56a0", "DG2 [Arc A770]", driver="i915"))
    assert (intel.vendor, intel.status) == ("intel", "ready")


def test_assess_inventory_reads_accelerators() -> None:
    inventory = {
        "accelerators": [
            {"kind": "cpu", "model": "cpu"},
            gpu("10de:0ffe", "GK107GL [Quadro K2000]"),
        ]
    }
    assert [a.name for a in assess_inventory(inventory)] == ["Quadro K2000"]
    assert assess_inventory({"gpus": []}) == []
    assert assess_inventory(None) == []


# -- readiness hints (hardware/readiness.py) ---------------------------------------------------
def test_readiness_names_the_real_flag_and_explains_kepler(
    tree: HostTree, app_ctx: AppContext
) -> None:
    tree.base().software(secure_boot=0)
    tree.pci("0000:01:00.0", 0x10DE, 0x0FFE, 0x030000, None)
    tree.pci("0000:02:00.0", 0x10DE, 0x1EB8, 0x030200, None)
    report = evaluate_readiness(
        collect_inventory(app_ctx),
        Settings.model_validate({"models": {"min_free_disk_gib": 0.5}}),
        None,
        port_checker=lambda _h, _p: "free",
    )
    kepler = report.by_id("gpu.driver.0000:01:00.0")
    assert kepler is not None
    assert "not supported by current CUDA runtimes" in kepler.detail
    assert "--gpu-driver nvidia-driver-470-server" in (kepler.remediation or "")
    cc = report.by_id("nvidia.cc.0000:01:00.0")
    assert cc is not None
    assert cc.detail.startswith("3.0 (Kepler, inferred from the PCI id")
    turing = report.by_id("gpu.driver.0000:02:00.0")
    assert turing is not None
    assert "local-ai install --gpu-driver auto" in (turing.remediation or "")
    assert "GPU step" not in (turing.remediation or "")
