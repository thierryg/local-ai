"""Platform probe: identity, DMI/SMBIOS, firmware, TPM, uptime.

Privacy rules: ``/etc/machine-id`` is reported only as a truncated SHA-256; serial numbers
and the product UUID are read only when the file is readable without privilege escalation
(usually root-only, mode 0400) and are then masked except their last four characters.
"""

from __future__ import annotations

import hashlib
import time

from local_ai_infra.hardware.cpu import probe_cpu
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import CpuInfo, PlatformInfo
from local_ai_infra.hardware.software import secure_boot_state

DMI = "/sys/class/dmi/id"
DMI_FIELDS = (
    "sys_vendor",
    "product_name",
    "product_version",
    "product_family",
    "board_vendor",
    "board_name",
    "board_version",
    "bios_vendor",
    "bios_version",
    "bios_date",
)
DMI_SECRET_FIELDS = ("product_serial", "board_serial", "chassis_serial", "product_uuid")
_PLACEHOLDERS = {
    "",
    "to be filled by o.e.m.",
    "default string",
    "not specified",
    "none",
    "system serial number",
    "0",
    "n/a",
}

# SMBIOS chassis types (DMTF DSP0134, table "System Enclosure or Chassis Types").
CHASSIS_TYPES = {
    1: "Other",
    2: "Unknown",
    3: "Desktop",
    4: "Low Profile Desktop",
    5: "Pizza Box",
    6: "Mini Tower",
    7: "Tower",
    8: "Portable",
    9: "Laptop",
    10: "Notebook",
    11: "Hand Held",
    12: "Docking Station",
    13: "All in One",
    14: "Sub Notebook",
    15: "Space-saving",
    16: "Lunch Box",
    17: "Main Server Chassis",
    18: "Expansion Chassis",
    19: "SubChassis",
    20: "Bus Expansion Chassis",
    21: "Peripheral Chassis",
    22: "RAID Chassis",
    23: "Rack Mount Chassis",
    24: "Sealed-case PC",
    25: "Multi-system chassis",
    26: "Compact PCI",
    27: "Advanced TCA",
    28: "Blade",
    29: "Blade Enclosure",
    30: "Tablet",
    31: "Convertible",
    32: "Detachable",
    33: "IoT Gateway",
    34: "Embedded PC",
    35: "Mini PC",
    36: "Stick PC",
}


def mask(value: str) -> str:
    """``ABCDEF1234`` -> ``****1234`` (short values are fully masked)."""
    return "****" + value[-4:] if len(value) > 6 else "****"


def _machine_id(env: ProbeEnv) -> str | None:
    raw = env.read_str("/etc/machine-id") or env.read_str("/var/lib/dbus/machine-id")
    if not raw:
        return None
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _tpm(env: ProbeEnv) -> tuple[str, ...]:
    devices: list[str] = []
    for name in env.listdir("/sys/class/tpm"):
        if not name.startswith("tpm"):
            continue
        major = env.read_str(f"/sys/class/tpm/{name}/tpm_version_major")
        devices.append(f"{name} (TPM {major}.0)" if major else name)
    return tuple(devices)


def _boot(env: ProbeEnv) -> tuple[int | None, str | None]:
    uptime: int | None = None
    text = env.read_str("/proc/uptime")
    if text:
        try:
            uptime = int(float(text.split()[0]))
        except (ValueError, IndexError):
            uptime = None
    boot: str | None = None
    for line in (env.read("/proc/stat") or "").splitlines():
        if line.startswith("btime "):
            try:
                boot = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(line.split()[1])))
            except (ValueError, IndexError):
                boot = None
    return uptime, boot


def probe_platform(env: ProbeEnv, cpu: CpuInfo | None = None) -> PlatformInfo:
    unknown: dict[str, str] = {}
    cpu = cpu or probe_cpu(env)
    hostname = env.read_str("/proc/sys/kernel/hostname")
    if hostname is None:
        unknown["hostname"] = "/proc/sys/kernel/hostname not readable"
    machine_id = _machine_id(env)
    if machine_id is None:
        unknown["machine_id_sha256"] = "/etc/machine-id missing"
    dmi: dict[str, str] = {}
    for name in DMI_FIELDS:
        value = env.read_str(f"{DMI}/{name}")
        if value and value.lower() not in _PLACEHOLDERS:
            dmi[name] = value
    if not dmi:
        unknown["dmi"] = f"{DMI} not available (no SMBIOS: ARM board or container?)"
    serials: dict[str, str] = {}
    for name in DMI_SECRET_FIELDS:
        if not env.exists(f"{DMI}/{name}"):
            continue
        value = env.read_str(f"{DMI}/{name}")
        if value is None:
            serials[name] = "requires root"
        elif value.lower() not in _PLACEHOLDERS:
            serials[name] = mask(value)
    chassis_code = env.read_int(f"{DMI}/chassis_type")
    chassis = CHASSIS_TYPES.get(chassis_code, f"type {chassis_code}") if chassis_code else None
    firmware = "UEFI" if env.exists("/sys/firmware/efi") else "BIOS"
    uptime, boot = _boot(env)
    if uptime is None:
        unknown["uptime_seconds"] = "/proc/uptime not readable"
    return PlatformInfo(
        hostname=hostname,
        machine_id_sha256=machine_id,
        dmi=dmi,
        serials=serials,
        chassis=chassis,
        virtualization=cpu.hypervisor,
        container=cpu.container,
        firmware=firmware,
        secure_boot=secure_boot_state(env),
        tpm=_tpm(env),
        uptime_seconds=uptime,
        boot_time=boot,
        unknown=unknown,
    )
