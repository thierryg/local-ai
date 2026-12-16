"""GPU support model: generation, compute capability and inference support **without a driver**.

Pure functions over the inventory's JSON form (``Inventory.to_dict()``, also stored by the web
console in ``inventory.json``), so the installer, the readiness check and the console share one
decision. Sources and retrieval dates: docs/research/gpu-stacks.md §7.

NVIDIA generation is inferred in this order (first hit wins):

1. the compute capability reported by the driver (NVML / ``nvidia-smi``), when one is bound;
2. the chip code in the ``pci.ids`` device name (``GK107GL [Quadro K2000]`` -> GK107);
3. a conservative PCI device-id range table (:data:`NVIDIA_ID_RANGES`).

Anything else is reported as *unknown*: never a guess.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

GIB = 1024**3

VENDOR_IDS = {"10de": "nvidia", "1002": "amd", "8086": "intel"}

# Minimum compute capability per runtime build (gpu-stacks.md §7.2, verified 2026-12-16):
# - the pinned llama.cpp CUDA asset is a CUDA 13.5 build; CUDA 13 dropped pre-Turing (§1.2);
# - vLLM documents compute capability >= 7.0 (CUDA 13 wheels: 7.5, same reason);
# - Ollama documents compute capability >= 5.0 (5.0-6.2 needs driver >= 570), runtimes.md §3.
RUNTIME_MIN_CC: dict[str, tuple[int, int]] = {
    "llama.cpp (CUDA 13.5 build)": (7, 5),
    "vLLM": (7, 0),
    "Ollama (CUDA)": (5, 0),
}
INFERENCE_MIN_CC: tuple[int, int] = min(RUNTIME_MIN_CC.values())
"""Below this, no current CUDA runtime runs on the GPU: inference stays on the CPU."""
CUDA13_MIN_CC: tuple[int, int] = (7, 5)

# chip prefix -> architecture (NVIDIA chip code names; nouveau CodeNames, pci.ids).
NVIDIA_ARCH_BY_PREFIX: dict[str, str] = {
    "GF": "Fermi",
    "GK": "Kepler",
    "GM": "Maxwell",
    "GP": "Pascal",
    "GV": "Volta",
    "TU": "Turing",
    "GA": "Ampere",
    "GH": "Hopper",
    "AD": "Ada Lovelace",
    "GB": "Blackwell",
}

# Last driver branch supporting an architecture (gpu-stacks.md §1.2 and §7.3).
LEGACY_BRANCH: dict[str, int] = {
    "Fermi": 390,
    "Kepler": 470,
    "Maxwell": 580,
    "Pascal": 580,
    "Volta": 580,
}

# Conservative device-id ranges (inclusive) -> chip, used only when pci.ids has no name.
# Checked against every NVIDIA device of pci.ids 2022.01.22 whose name carries a chip code
# (522 ids give the same compute capability, none differs; 2026-12-16). The GH100, Ada and
# GB202 ranges are newer than that file: medium confidence (gpu-stacks.md §7.1). Gaps are
# "unknown", never guessed.
NVIDIA_ID_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0FC0, 0x0FFF, "GK107"),
    (0x102D, 0x102D, "GK210"),  # Tesla K80 (exact id: listed before the GK110 range)
    (0x1000, 0x103F, "GK110"),
    (0x1180, 0x11BF, "GK104"),
    (0x11C0, 0x11FF, "GK106"),
    (0x1280, 0x12BF, "GK208"),
    (0x1340, 0x137F, "GM108"),
    (0x1380, 0x13BF, "GM107"),
    (0x13C0, 0x13FF, "GM204"),
    (0x1400, 0x143F, "GM206"),
    (0x15F0, 0x15FF, "GP100"),
    (0x17C0, 0x17FF, "GM200"),
    (0x1B00, 0x1B3F, "GP102"),
    (0x1B80, 0x1BFF, "GP104"),
    (0x1C00, 0x1C7F, "GP106"),
    (0x1C80, 0x1CFF, "GP107"),
    (0x1D00, 0x1D7F, "GP108"),
    (0x1D80, 0x1DFF, "GV100"),
    (0x1E00, 0x1E7F, "TU102"),
    (0x1E80, 0x1EFF, "TU104"),
    (0x1F00, 0x1F7F, "TU106"),
    (0x1F80, 0x1FFF, "TU117"),
    (0x20B0, 0x20FF, "GA100"),
    (0x2180, 0x21FF, "TU116"),
    (0x2200, 0x223F, "GA102"),
    (0x2330, 0x234F, "GH100"),
    (0x2400, 0x24FF, "GA104"),
    (0x2500, 0x257F, "GA106"),
    (0x2580, 0x25FF, "GA107"),
    (0x2680, 0x26FF, "AD102"),
    (0x2700, 0x277F, "AD103"),
    (0x2780, 0x27FF, "AD104"),
    (0x2800, 0x287F, "AD106"),
    (0x2880, 0x28FF, "AD107"),
    (0x2B80, 0x2BFF, "GB202"),
)

# Exact devices whose memory size is fixed by the product (no driver needed to know it).
# 10de:0ffe: NVIDIA Quadro K2000 product brief (2 GB GDDR5), gpu-stacks.md §7.1.
KNOWN_NVIDIA_VRAM: dict[int, int] = {0x0FFE: 2 * GIB}

_CHIP_RE = re.compile(r"\b(GF|GK|GM|GP|GV|TU|GA|GH|AD|GB)(\d{3})[A-Z]*\b")


@dataclass(frozen=True)
class NvidiaGeneration:
    chip: str | None
    architecture: str | None
    compute_capability: tuple[int, int] | None
    source: str  # "driver" | "pci-name" | "pci-id" | "unknown"

    @property
    def legacy_branch(self) -> int | None:
        return LEGACY_BRANCH.get(self.architecture or "")


def chip_compute_capability(chip: str) -> tuple[int, int] | None:
    """Compute capability of an NVIDIA chip code (``GK107`` -> (3, 0))."""
    match = _CHIP_RE.fullmatch(chip) or _CHIP_RE.match(chip)
    if match is None:
        return None
    prefix, number = match.group(1), int(match.group(2))
    table: dict[str, tuple[int, int]] = {
        "GF": (2, 0) if number in (100, 110) else (2, 1),
        "GK": {110: (3, 5), 180: (3, 5), 208: (3, 5), 210: (3, 7)}.get(number, (3, 0)),
        "GM": (5, 0) if number in (107, 108) else (5, 2),
        "GP": (6, 0) if number == 100 else (6, 1),
        "GV": (7, 0),
        "TU": (7, 5),
        "GA": (8, 0) if number == 100 else (8, 6),
        "GH": (9, 0),
        "AD": (8, 9),
        "GB": (10, 0) if number < 200 else (12, 0),
    }
    return table.get(prefix)


def parse_cc(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d+)\.(\d+)\s*", value)
    return (int(match.group(1)), int(match.group(2))) if match else None


def cc_text(cc: tuple[int, int] | None) -> str | None:
    return f"{cc[0]}.{cc[1]}" if cc else None


def nvidia_generation(
    device_id: int | None, name: str, driver_cc: str | None = None
) -> NvidiaGeneration:
    """Generation of an NVIDIA GPU from what is known without (or with) a driver."""
    chip: str | None = None
    source = "unknown"
    match = _CHIP_RE.search(name or "")
    if match:
        chip, source = match.group(1) + match.group(2), "pci-name"
    elif device_id is not None:
        for low, high, candidate in NVIDIA_ID_RANGES:
            if low <= device_id <= high:
                chip, source = candidate, "pci-id"
                break
    arch = NVIDIA_ARCH_BY_PREFIX.get(chip[:2]) if chip else None
    cc = chip_compute_capability(chip) if chip else None
    reported = parse_cc(driver_cc)
    if reported is not None:
        cc, source = reported, "driver"
        if arch is None:
            arch = arch_for_cc(reported)
    return NvidiaGeneration(chip, arch, cc, source)


def arch_for_cc(cc: tuple[int, int]) -> str | None:
    major, minor = cc
    if major == 8:
        return "Ada Lovelace" if minor == 9 else "Ampere"
    return {
        2: "Fermi",
        3: "Kepler",
        5: "Maxwell",
        6: "Pascal",
        7: "Turing" if minor >= 5 else "Volta",
        9: "Hopper",
        10: "Blackwell",
        12: "Blackwell",
    }.get(major)


def marketing_name(model: str) -> str:
    """``GK107GL [Quadro K2000]`` -> ``Quadro K2000`` (the pci.ids bracket), else the model."""
    match = re.search(r"\[([^\]]+)\]\s*$", model or "")
    return match.group(1).strip() if match else (model or "GPU")


def runtimes_for_cc(cc: tuple[int, int] | None) -> list[str]:
    """Runtime builds able to use a GPU of this compute capability (empty: none)."""
    if cc is None:
        return []
    return [name for name, floor in RUNTIME_MIN_CC.items() if cc >= floor]


# -- assessment ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class GpuAssessment:
    """One GPU as seen by the driver step and the console (JSON-friendly through to_dict)."""

    address: str | None
    pci_id: str | None
    vendor: str  # nvidia | amd | intel | other
    name: str
    model: str
    architecture: str | None = None
    chip: str | None = None
    compute_capability: str | None = None
    cc_source: str | None = None
    vram_bytes: int | None = None
    driver: str | None = None
    driver_version: str | None = None
    status: str = "unknown"
    """ready | no-driver | reboot-required | unsupported | low-vram | nouveau | vfio | unknown"""
    supported: bool | None = None
    """Usable for inference once a working driver is bound (None: cannot tell)."""
    reason: str = ""
    remediation: str | None = None
    legacy_branch: int | None = None
    runtimes: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """``Quadro K2000 (Kepler, compute capability 3.0, 2 GiB)``."""
        parts = [p for p in (self.architecture,) if p]
        if self.compute_capability:
            parts.append(f"compute capability {self.compute_capability}")
        if self.vram_bytes:
            parts.append(_gib(self.vram_bytes))
        return f"{self.name} ({', '.join(parts)})" if parts else self.name

    @property
    def needs_driver(self) -> bool:
        return self.status in ("no-driver", "nouveau")

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["runtimes"] = list(self.runtimes)
        data["label"] = self.label
        return data


def _gib(value: int) -> str:
    gib = value / GIB
    return f"{gib:.0f} GiB" if abs(gib - round(gib)) < 0.05 else f"{gib:.1f} GiB"


def gpu_entries(inventory: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    """GPU records of an inventory dict (``accelerators`` of kind gpu, or a ``gpus`` list)."""
    if not inventory:
        return []
    items: Iterable[Any] = inventory.get("accelerators") or []
    gpus = [a for a in items if isinstance(a, Mapping) and a.get("kind") == "gpu"]
    if not gpus:
        gpus = [g for g in inventory.get("gpus") or [] if isinstance(g, Mapping)]
    return gpus


def _vendor_of(entry: Mapping[str, Any]) -> tuple[str, int | None]:
    pci_id = str(entry.get("pci_id") or "")
    vendor_hex, _, device_hex = pci_id.partition(":")
    device = int(device_hex, 16) if re.fullmatch(r"[0-9a-fA-F]{4}", device_hex) else None
    vendor = VENDOR_IDS.get(vendor_hex.lower())
    if vendor is None:
        text = str(entry.get("vendor") or "").lower()
        vendor = next(
            (
                v
                for k, v in (
                    ("nvidia", "nvidia"),
                    ("amd", "amd"),
                    ("advanced micro", "amd"),
                    ("intel", "intel"),
                )
                if k in text
            ),
            "other",
        )
    return vendor, device


def assess_gpu(
    entry: Mapping[str, Any],
    *,
    min_model_bytes: int | None = None,
    reboot_pending: bool = False,
) -> GpuAssessment:
    """Status, reason and remediation of one GPU record (see :class:`GpuAssessment`)."""
    vendor, device = _vendor_of(entry)
    model = str(entry.get("model") or "GPU")
    driver = entry.get("driver") or None
    memory = entry.get("memory_bytes")
    vram = int(memory) if isinstance(memory, int) and memory > 0 else None
    base: dict[str, Any] = {
        "address": entry.get("pci_address"),
        "pci_id": entry.get("pci_id"),
        "vendor": vendor,
        "name": marketing_name(model),
        "model": model,
        "driver": driver,
        "driver_version": entry.get("driver_version"),
    }
    if vendor == "nvidia":
        return _assess_nvidia(
            base,
            device=device,
            entry=entry,
            vram=vram,
            min_model_bytes=min_model_bytes,
            reboot_pending=reboot_pending,
        )
    if vendor in ("amd", "intel"):
        return _assess_in_kernel(base, vendor, entry, vram, reboot_pending)
    return GpuAssessment(
        **base, vram_bytes=vram, status="unknown", reason="vendor not managed by local-ai"
    )


def _assess_nvidia(
    base: dict[str, Any],
    *,
    device: int | None,
    entry: Mapping[str, Any],
    vram: int | None,
    min_model_bytes: int | None,
    reboot_pending: bool,
) -> GpuAssessment:
    gen = nvidia_generation(device, str(entry.get("model") or ""), entry.get("compute_capability"))
    if vram is None and device is not None:
        vram = KNOWN_NVIDIA_VRAM.get(device)
    driver = base["driver"]
    cc = gen.compute_capability
    common: dict[str, Any] = {
        **base,
        "architecture": gen.architecture,
        "chip": gen.chip,
        "compute_capability": cc_text(cc),
        "cc_source": gen.source if cc else None,
        "vram_bytes": vram,
        "legacy_branch": gen.legacy_branch,
        "runtimes": tuple(runtimes_for_cc(cc)),
    }
    floor = cc_text(INFERENCE_MIN_CC)
    if cc is not None and cc < INFERENCE_MIN_CC:
        branch = gen.legacy_branch
        legacy = (
            f"; the last driver for it is the {branch} legacy branch (CUDA <= "
            f"{'11.4' if branch == 470 else '8.0'}): monitoring and Vulkan only, "
            f"'local-ai install --gpu-driver nvidia-driver-{branch}-server' installs it"
            if branch in (390, 470)
            else ""
        )
        return GpuAssessment(
            **common,
            status="unsupported",
            supported=False,
            reason=(
                f"{gen.architecture or 'pre-Maxwell'} GPU, compute capability {cc_text(cc)}: "
                f"not supported by current CUDA runtimes (compute capability >= {floor} "
                f"needed); inference stays on CPU{legacy}"
            ),
            remediation=None,
        )
    if driver == "vfio-pci":
        return GpuAssessment(
            **common,
            status="vfio",
            supported=None,
            reason="bound to vfio-pci: reserved for a virtual machine",
        )
    if driver is None or driver == "nouveau":
        status = "nouveau" if driver == "nouveau" else "no-driver"
        if reboot_pending and status == "no-driver":
            return GpuAssessment(
                **common,
                status="reboot-required",
                supported=True,
                reason="driver installed, reboot required",
                remediation="reboot, then run: local-ai install",
            )
        what = "bound to nouveau (no CUDA)" if driver else "no driver bound"
        known = "" if cc else "; generation unknown until the driver reports it"
        return GpuAssessment(
            **common,
            status=status,
            supported=True if cc else None,
            reason=what + known,
            remediation="local-ai install --gpu-driver auto (then reboot and run local-ai "
            "install again)",
        )
    if min_model_bytes and vram is not None and vram < min_model_bytes:
        return GpuAssessment(
            **common,
            status="low-vram",
            supported=False,
            reason=f"{_gib(vram)} of VRAM is less than the smallest catalog model needs "
            f"({_gib(min_model_bytes)}): inference stays on CPU",
        )
    if cc is not None and cc < CUDA13_MIN_CC:
        return GpuAssessment(
            **common,
            status="ready",
            supported=True,
            reason=f"driver loaded; compute capability {cc_text(cc)} < 7.5: CUDA 13 builds "
            "(llama.cpp CUDA) do not run, Ollama CUDA and the Vulkan backend do",
        )
    return GpuAssessment(**common, status="ready", supported=True, reason="driver loaded")


def _assess_in_kernel(
    base: dict[str, Any],
    vendor: str,
    entry: Mapping[str, Any],
    vram: int | None,
    reboot_pending: bool,
) -> GpuAssessment:
    expected = ("amdgpu",) if vendor == "amd" else ("i915", "xe")
    driver = base["driver"]
    gfx = entry.get("gfx_target")
    common: dict[str, Any] = {**base, "vram_bytes": vram, "architecture": gfx}
    if driver in expected:
        detail = "in-kernel driver loaded: Vulkan backend ready"
        if vendor == "amd":
            detail += "; ROCm userspace is optional (advisory, see gpu-stacks.md §2)"
        return GpuAssessment(**common, status="ready", supported=True, reason=detail)
    if driver == "vfio-pci":
        return GpuAssessment(
            **common,
            status="vfio",
            supported=None,
            reason="bound to vfio-pci: reserved for a virtual machine",
        )
    if reboot_pending:
        return GpuAssessment(
            **common,
            status="reboot-required",
            supported=True,
            reason="firmware installed, reboot required",
        )
    firmware = "firmware-amd-graphics" if vendor == "amd" else "firmware-misc-nonfree"
    return GpuAssessment(
        **common,
        status="no-driver",
        supported=None,
        reason=(
            f"no driver bound ({' or '.join(expected)} is part of the kernel: firmware "
            "missing, kernel too old for this GPU, or the driver is blacklisted)"
            if driver is None
            else f"bound to {driver} instead of {' or '.join(expected)}"
        ),
        remediation=f"install the GPU firmware (linux-firmware; Debian: {firmware}) and check "
        f"'dmesg | grep -i {expected[0]}'",
    )


def assess_inventory(
    inventory: Mapping[str, Any] | None,
    *,
    min_model_bytes: int | None = None,
    reboot_pending: bool = False,
) -> list[GpuAssessment]:
    return [
        assess_gpu(e, min_model_bytes=min_model_bytes, reboot_pending=reboot_pending)
        for e in gpu_entries(inventory)
    ]


__all__ = [
    "CUDA13_MIN_CC",
    "INFERENCE_MIN_CC",
    "RUNTIME_MIN_CC",
    "GpuAssessment",
    "NvidiaGeneration",
    "assess_gpu",
    "assess_inventory",
    "chip_compute_capability",
    "gpu_entries",
    "marketing_name",
    "nvidia_generation",
]
