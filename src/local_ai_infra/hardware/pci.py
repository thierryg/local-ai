"""PCI enumeration from sysfs and the vendor/device ids the inventory relies on.

Every hard-coded id below was checked against the pci-ids database
(https://pci-ids.ucw.cz/v2.2/pci.ids, version 2026.12.14, read 2026-12-15) unless a comment
says otherwise. Names shown to operators come from the host's ``pci.ids`` file at runtime;
the constants only decide *how* a device is classified.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from local_ai_infra.hardware.hostfs import ProbeEnv

PCI_DEVICES = "/sys/bus/pci/devices"

# -- vendors (pci-ids 2026.12.14, verified 2026-12-15) ------------------------------------
VENDOR_NVIDIA = 0x10DE  # "NVIDIA Corporation"
VENDOR_AMD = 0x1002  # "Advanced Micro Devices, Inc. [AMD/ATI]"
VENDOR_AMD_CPU = 0x1022  # "Advanced Micro Devices, Inc. [AMD]" (XDNA NPU on some parts)
VENDOR_INTEL = 0x8086  # "Intel Corporation"
VENDOR_MELLANOX = 0x15B3  # "Mellanox Technologies" (NVIDIA networking, BlueField)
VENDOR_PENSANDO = 0x1DD8  # "AMD Pensando Systems"
VENDOR_GUC = 0x1AC1  # "Global Unichip Corp." (Coral Edge TPU PCIe)
VENDOR_GROQ = 0x1DE0  # "Groq" (device 0000 "TSP [GroqChip]")
VENDOR_HABANA = 0x1DA3  # "Habana Labs Ltd."
VENDOR_TENSTORRENT = 0x1E52  # "Tenstorrent Inc"
VENDOR_HAILO = 0x1E60  # "Hailo Technologies Ltd."

# Coral Edge TPU (M.2 / Mini PCIe): 1ac1:089a "Coral Edge TPU" in pci-ids 2026.12.14 and
# "Device 1ac1:089a" in the official guide https://coral.ai/docs/m2/get-started/ (read
# 2026-12-15).
CORAL_PCI_DEVICE = 0x089A
# Coral USB Accelerator: ids commonly reported as 1a6e:089a (before firmware load) and
# 18d1:9302 (after). NOT listed in usb.ids 2026.11.25 nor on the official Coral pages we
# could read on 2026-12-15 -> reported with an "unverified id" note.
CORAL_USB_IDS_UNVERIFIED: frozenset[tuple[int, int]] = frozenset(
    {(0x1A6E, 0x089A), (0x18D1, 0x9302)}
)

# NVIDIA BlueField DPU functions (vendor 0x15b3). Names in pci-ids 2026.12.14 all contain
# "BlueField": a2d0-a2df (SoC / integrated ConnectX), a2e2 (BlueField-5 integrated NIC),
# c2d1-c2d7 (management / communication channel).
BLUEFIELD_DEVICES: frozenset[int] = frozenset(
    {*range(0xA2D0, 0xA2E0), 0xA2E2, *range(0xC2D1, 0xC2D8)}
)
# Intel IPU (E2000 family) "Infrastructure Data Path Function" (pci-ids 2026.12.14).
INTEL_IPU_DEVICES: frozenset[int] = frozenset({0x11DF, 0x1452, 0x145C})

# -- class codes (PCI-SIG; pci-ids "C" section) --------------------------------------------
CLASS_DISPLAY = 0x03  # 0300 VGA, 0302 3D controller, 0380 other display
CLASS_NETWORK = 0x02
CLASS_ACCELERATOR = 0x12  # "Processing accelerators"


@dataclass(frozen=True)
class PciDevice:
    address: str
    """Domain-qualified address in lowercase, e.g. ``0000:01:00.0``."""
    vendor: int
    device: int
    class_code: int
    """24-bit class code (``0x030000``)."""
    driver: str | None
    sysfs: Path
    numa_node: int | None = None

    @property
    def base_class(self) -> int:
        return self.class_code >> 16

    @property
    def sub_class(self) -> int:
        return (self.class_code >> 8) & 0xFF

    @property
    def pci_id(self) -> str:
        return f"{self.vendor:04x}:{self.device:04x}"

    @property
    def is_display(self) -> bool:
        return self.base_class == CLASS_DISPLAY


def enumerate_pci(env: ProbeEnv) -> list[PciDevice]:
    devices: list[PciDevice] = []
    for name in env.listdir(PCI_DEVICES):
        base = f"{PCI_DEVICES}/{name}"
        vendor = env.read_int(f"{base}/vendor", 16)
        device = env.read_int(f"{base}/device", 16)
        klass = env.read_int(f"{base}/class", 16)
        if vendor is None or device is None or klass is None:
            continue
        numa = env.read_int(f"{base}/numa_node")
        devices.append(
            PciDevice(
                address=name.lower(),
                vendor=vendor,
                device=device,
                class_code=klass,
                driver=env.link_name(f"{base}/driver"),
                sysfs=env.path(base),
                numa_node=numa if numa is not None and numa >= 0 else None,
            )
        )
    return devices


def normalize_address(address: str) -> str:
    """``00000000:02:00.0`` (nvidia-smi) -> ``0000:02:00.0`` (sysfs)."""
    address = address.strip().lower()
    match = re.fullmatch(r"(?:([0-9a-f]+):)?([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])", address)
    if not match:
        return address
    domain = int(match.group(1) or "0", 16)
    return f"{domain:04x}:{match.group(2)}:{match.group(3)}.{match.group(4)}"


# -- name database ---------------------------------------------------------------------------
PCI_IDS_CANDIDATES = ("/usr/share/misc/pci.ids", "/usr/share/hwdata/pci.ids", "/usr/share/pci.ids")


class PciIdDatabase:
    """Vendor/device names from the host's ``pci.ids`` (empty when not installed)."""

    def __init__(self, vendors: dict[int, str], devices: dict[tuple[int, int], str]) -> None:
        self.vendors = vendors
        self.devices = devices

    @classmethod
    def parse(cls, text: str) -> PciIdDatabase:
        vendors: dict[int, str] = {}
        devices: dict[tuple[int, int], str] = {}
        vendor: int | None = None
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            if line.startswith("C "):
                break  # class section follows the vendor list
            if not line.startswith("\t"):
                head, _, name = line.partition("  ")
                try:
                    vendor = int(head, 16)
                except ValueError:
                    vendor = None
                    continue
                vendors[vendor] = name.strip()
            elif vendor is not None and not line.startswith("\t\t"):
                head, _, name = line.strip().partition("  ")
                try:
                    devices[(vendor, int(head, 16))] = name.strip()
                except ValueError:
                    continue
        return cls(vendors, devices)

    def vendor_name(self, vendor: int) -> str | None:
        return self.vendors.get(vendor)

    def device_name(self, vendor: int, device: int) -> str | None:
        return self.devices.get((vendor, device))


@lru_cache(maxsize=8)
def _load_db(path: Path, mtime_ns: int) -> PciIdDatabase:
    return PciIdDatabase.parse(path.read_text(encoding="utf-8", errors="replace"))


def load_pci_ids(env: ProbeEnv) -> PciIdDatabase:
    for candidate in PCI_IDS_CANDIDATES:
        path = env.path(candidate)
        try:
            return _load_db(path, path.stat().st_mtime_ns)
        except OSError:
            continue
    return PciIdDatabase({}, {})


def describe(db: PciIdDatabase, dev: PciDevice, fallback_vendor: str) -> tuple[str, str]:
    """(vendor name, model name) for display, never empty."""
    vendor = db.vendor_name(dev.vendor) or fallback_vendor
    model = db.device_name(dev.vendor, dev.device) or f"{fallback_vendor} device {dev.pci_id}"
    return vendor, model
