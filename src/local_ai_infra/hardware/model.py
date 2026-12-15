"""Immutable data model of the hardware inventory.

Every section is a frozen dataclass. A value that could not be determined is ``None`` and
its field name is listed in the section's ``unknown`` mapping together with the reason
(``{"freq_mhz": "cpufreq not exposed (virtual machine?)"}``), so operators always learn
*why* a fact is missing instead of seeing a silent blank.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import Any

GIB = 1024**3
MIB = 1024**2


class AcceleratorKind(StrEnum):
    """Processor families reported by the inventory."""

    CPU = "cpu"
    GPU = "gpu"
    NPU = "npu"
    """Neural processing unit integrated in client SoCs (Intel VPU, AMD XDNA)."""
    TPU = "tpu"
    """Local tensor processing unit (Google Coral Edge TPU). Cloud TPUs are not local."""
    LPU = "lpu"
    """Groq language processing unit (PCIe GroqCard)."""
    DPU = "dpu"
    """Data processing unit / SmartNIC / IPU: network offload, not used for inference."""
    OTHER = "other"


def to_jsonable(value: Any) -> Any:
    """Convert dataclasses, enums, tuples and mappings into JSON-friendly values."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [to_jsonable(v) for v in value]
        return sorted(items) if isinstance(value, (set, frozenset)) else items
    return value


class _Serializable:
    def to_dict(self) -> dict[str, Any]:
        data = to_jsonable(self)
        if not isinstance(data, dict):  # pragma: no cover - dataclasses always map to dicts
            raise TypeError(f"{type(self).__name__} is not a dataclass")
        return data


@dataclass(frozen=True)
class CacheInfo(_Serializable):
    level: int
    type: str
    size: str


@dataclass(frozen=True)
class CpuInfo(_Serializable):
    arch: str | None = None
    vendor: str | None = None
    model: str | None = None
    sockets: int | None = None
    physical_cores: int | None = None
    threads: int | None = None
    max_freq_mhz: float | None = None
    flags: frozenset[str] = frozenset()
    """Inference-relevant instruction-set flags only (see ``cpu.INTERESTING_FLAGS``)."""
    numa_nodes: int | None = None
    caches: tuple[CacheInfo, ...] = ()
    hypervisor: str | None = None
    """``None`` when bare metal or unknown (see ``unknown``)."""
    container: str | None = None
    unknown: Mapping[str, str] = field(default_factory=dict)

    def has(self, *flags: str) -> bool:
        return all(f in self.flags for f in flags)


@dataclass(frozen=True)
class PressureInfo(_Serializable):
    """Linux PSI averages over 60 seconds (percent of wall time)."""

    some_avg60: float | None = None
    full_avg60: float | None = None


@dataclass(frozen=True)
class DimmInfo(_Serializable):
    """One populated memory slot (``dmidecode -t memory``; serial numbers never kept)."""

    locator: str
    size: str
    type: str | None = None
    speed: str | None = None
    configured_speed: str | None = None
    manufacturer: str | None = None
    part_number: str | None = None


@dataclass(frozen=True)
class MemoryInfo(_Serializable):
    total_bytes: int | None = None
    available_bytes: int | None = None
    swap_total_bytes: int | None = None
    swap_free_bytes: int | None = None
    hugepages_total: int | None = None
    hugepages_free: int | None = None
    hugepage_size_bytes: int | None = None
    cgroup_version: str | None = None
    """``v2``, ``hybrid``, ``v1`` or ``None``."""
    cgroup_memory_max_bytes: int | None = None
    """Most restrictive ``memory.max`` of the current cgroup chain; ``None`` = unlimited."""
    pressure: Mapping[str, PressureInfo] = field(default_factory=dict)
    unknown: Mapping[str, str] = field(default_factory=dict)
    dimms: tuple[DimmInfo, ...] = ()
    dimm_source: str | None = None
    """``dmidecode``, ``requires root`` or ``unavailable: ...``."""
    ecc: str | None = None
    """ECC as reported by EDAC (and by dmidecode when root)."""
    memory_speed_mts: int | None = None
    """Highest configured DIMM speed (MT/s), root only."""

    @property
    def effective_total_bytes(self) -> int | None:
        """RAM usable by this process tree: total RAM capped by the cgroup limit."""
        if self.total_bytes is None:
            return self.cgroup_memory_max_bytes
        if self.cgroup_memory_max_bytes is None:
            return self.total_bytes
        return min(self.total_bytes, self.cgroup_memory_max_bytes)


@dataclass(frozen=True)
class PcieLink(_Serializable):
    """PCIe link state of a device (``/sys/bus/pci/devices/*/{current,max}_link_*``)."""

    current_speed: str | None = None
    max_speed: str | None = None
    current_width: int | None = None
    max_width: int | None = None

    @property
    def width_degraded(self) -> bool:
        return bool(self.current_width and self.max_width and self.current_width < self.max_width)

    @property
    def speed_degraded(self) -> bool:
        cur, top = _gts(self.current_speed), _gts(self.max_speed)
        return cur is not None and top is not None and cur < top


def _gts(text: str | None) -> float | None:
    try:
        return float(text.split()[0]) if text else None
    except (ValueError, IndexError):
        return None


@dataclass(frozen=True)
class Accelerator(_Serializable):
    kind: AcceleratorKind
    vendor: str
    model: str
    pci_address: str | None = None
    pci_id: str | None = None
    """``vendor:device`` in lowercase hex, e.g. ``10de:2684``."""
    driver: str | None = None
    driver_version: str | None = None
    memory_bytes: int | None = None
    shared_memory: bool = False
    """True for integrated GPUs/APUs that use system RAM."""
    compute_api: tuple[str, ...] = ()
    compute_capability: str | None = None
    """NVIDIA compute capability (``8.6``)."""
    cuda_version: str | None = None
    gfx_target: str | None = None
    """AMD LLVM target (``gfx1100``)."""
    segment: str | None = None
    """``datacenter``, ``consumer``, ``integrated``, ``client``... when known."""
    device_nodes: tuple[str, ...] = ()
    device_nodes_accessible: bool | None = None
    usable_for_inference: bool = False
    source: str = "sysfs"
    notes: tuple[str, ...] = ()
    pcie: PcieLink | None = None


@dataclass(frozen=True)
class MountInfo(_Serializable):
    mountpoint: str
    device: str
    fstype: str
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class BlockDevice(_Serializable):
    name: str
    size_bytes: int | None = None
    rotational: bool | None = None
    nvme: bool = False
    model: str | None = None
    nr_requests: int | None = None
    scheduler: str | None = None
    health: str | None = None
    """``passed``/``failed``/``requires root``/``unavailable: ...``."""
    health_details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StorageInfo(_Serializable):
    model_store: str | None = None
    """Host-absolute path of the model store (or its nearest existing parent)."""
    model_store_mount: MountInfo | None = None
    model_store_free_bytes: int | None = None
    model_store_total_bytes: int | None = None
    model_store_device: str | None = None
    model_store_disks: tuple[str, ...] = ()
    """Physical disks under the store device (through LVM/LUKS/RAID)."""
    mounts: tuple[MountInfo, ...] = ()
    block_devices: tuple[BlockDevice, ...] = ()
    unknown: Mapping[str, str] = field(default_factory=dict)

    @property
    def model_store_rotational(self) -> bool | None:
        names = set(self.model_store_disks)
        if not names and self.model_store_device:
            names = {self.model_store_device}
        flags = [d.rotational for d in self.block_devices if d.name in names]
        if not flags or any(f is None for f in flags):
            return None
        return any(flags)


@dataclass(frozen=True)
class NetInterface(_Serializable):
    name: str
    operstate: str | None = None
    mtu: int | None = None
    speed_mbps: int | None = None
    driver: str | None = None
    virtual: bool = False
    addresses: tuple[str, ...] = ()


@dataclass(frozen=True)
class NetworkInfo(_Serializable):
    interfaces: tuple[NetInterface, ...] = ()
    default_route_ipv4: str | None = None
    """``<interface> via <gateway>``."""
    default_route_ipv6: str | None = None
    unknown: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SoftwareInfo(_Serializable):
    python_version: str
    kernel: str | None = None
    libc: str | None = None
    """``glibc``, ``musl`` or ``None``."""
    libc_version: str | None = None
    systemd: bool = False
    container_engines: Mapping[str, str] = field(default_factory=dict)
    """Engine name -> binary path."""
    selinux: str | None = None
    """``enforcing``, ``permissive``, ``disabled``."""
    apparmor: str | None = None
    """``enabled`` or ``disabled``."""
    secure_boot: str | None = None
    """``enabled``, ``disabled``, ``not supported (legacy BIOS)``."""
    kernel_modules: Mapping[str, str] = field(default_factory=dict)
    """Inference-relevant loaded modules -> version (or ``loaded``)."""
    unknown: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PlatformInfo(_Serializable):
    hostname: str | None = None
    machine_id_sha256: str | None = None
    """First 16 hex digits of sha256(/etc/machine-id): the raw id is never reported."""
    dmi: Mapping[str, str] = field(default_factory=dict)
    serials: Mapping[str, str] = field(default_factory=dict)
    """Masked serials (``****1234``) or ``requires root``."""
    chassis: str | None = None
    virtualization: str | None = None
    container: str | None = None
    firmware: str | None = None
    """``UEFI`` or ``BIOS``."""
    secure_boot: str | None = None
    tpm: tuple[str, ...] = ()
    uptime_seconds: int | None = None
    boot_time: str | None = None
    unknown: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class OsInfo(_Serializable):
    os_release: Mapping[str, str] = field(default_factory=dict)
    distribution_tier: str | None = None
    distribution_family: str | None = None
    kernel_release: str | None = None
    kernel_version: str | None = None
    kernel_cmdline: str | None = None
    """``/proc/cmdline`` with credential-like values redacted."""
    arch: str | None = None
    init_system: str | None = None
    systemd_version: str | None = None
    default_target: str | None = None
    libc: str | None = None
    libc_version: str | None = None
    python_versions: Mapping[str, str] = field(default_factory=dict)
    package_manager: str | None = None
    timezone: str | None = None
    locale: str | None = None
    time_sync: Mapping[str, str] = field(default_factory=dict)
    selinux: str | None = None
    apparmor: str | None = None
    apparmor_profiles: int | None = None
    firewall: tuple[str, ...] = ()
    ai_modules: Mapping[str, str] = field(default_factory=dict)
    sysctls: Mapping[str, str] = field(default_factory=dict)
    cgroup_version: str | None = None
    ulimits: Mapping[str, str] = field(default_factory=dict)
    unknown: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ConfigInfo(_Serializable):
    config_file: str | None = None
    config_sha256: str | None = None
    config_mtime: str | None = None
    settings: Mapping[str, Any] = field(default_factory=dict)
    models_installed: int | None = None
    catalog_age_days: float | None = None
    journal_entries: int = 0
    last_operation: str | None = None
    managed_files: int | None = None
    runtimes: Mapping[str, str] = field(default_factory=dict)
    """Runtime -> target of ``/opt/local-ai/<runtime>/current``."""
    units: Mapping[str, str] = field(default_factory=dict)
    """``local-ai*.service`` -> ``systemctl is-enabled`` state (or ``present``)."""
    unknown: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Inventory(_Serializable):
    cpu: CpuInfo
    memory: MemoryInfo
    accelerators: tuple[Accelerator, ...]
    storage: StorageInfo
    network: NetworkInfo
    software: SoftwareInfo
    collected_at: str = ""
    """UTC ISO-8601 timestamp."""
    platform: PlatformInfo = field(default_factory=PlatformInfo)
    os: OsInfo = field(default_factory=OsInfo)
    config: ConfigInfo = field(default_factory=ConfigInfo)

    def of_kind(self, kind: AcceleratorKind) -> tuple[Accelerator, ...]:
        return tuple(a for a in self.accelerators if a.kind is kind)

    @property
    def gpus(self) -> tuple[Accelerator, ...]:
        return self.of_kind(AcceleratorKind.GPU)

    def section(self, name: str) -> dict[str, Any] | list[Any]:
        """JSON form of one section (``cpu``, ``memory``, ``accelerators``...)."""
        if name == "accelerators":
            return [a.to_dict() for a in self.accelerators]
        if name not in SECTIONS:
            raise KeyError(f"unknown inventory section: {name}")
        value: _Serializable = getattr(self, name)
        return value.to_dict()


SECTIONS: tuple[str, ...] = (
    "platform",
    "os",
    "cpu",
    "memory",
    "accelerators",
    "storage",
    "network",
    "software",
    "config",
)
