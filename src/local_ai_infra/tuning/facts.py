"""Typed, read-only view of the host used by the optimization engine.

The engine never imports the hardware module: it consumes the plain dictionary produced by
``local_ai_infra.hardware.inventory.collect_inventory(ctx).to_dict()`` (shape verified
against ``hardware/model.py`` on 2026-12-15) and tolerates any missing key. A fact that
cannot be read is ``None`` and its reason is stored in :attr:`HostFacts.unknown`; an
optimization that needs it is then *not proposed* and says why.

:class:`HostState` adds the few live values the inventory does not carry (current sysctl
values, CPU governor, THP mode, tuned profile, persistence daemon state...). It is probed
read-only by :func:`probe_host_state` and is optional: facts built from a dictionary alone
simply report "current value unknown".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError, LocalAIError
from local_ai_infra.distributions.detect import detect_distribution

GIB = 1024**3
MIB = 1024**2

#: Systemd unit of the llama.cpp router managed by ``local_ai_infra.runtimes.llamacpp``.
LLAMA_UNIT = "local-ai-llama.service"


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


@dataclass(frozen=True)
class GpuFact:
    """One GPU of the inventory, reduced to what tuning needs."""

    vendor: str
    """``nvidia``, ``amd``, ``intel`` or ``other``."""
    model: str
    memory_bytes: int | None = None
    compute_capability: str | None = None
    shared_memory: bool = False
    usable: bool = False
    pci_address: str | None = None
    segment: str | None = None
    driver: str | None = None

    @property
    def discrete(self) -> bool:
        return not self.shared_memory and self.segment != "integrated"

    @property
    def cc(self) -> tuple[int, int] | None:
        if not self.compute_capability:
            return None
        match = re.match(r"^(\d+)\.(\d+)", self.compute_capability)
        return (int(match.group(1)), int(match.group(2))) if match else None


@dataclass(frozen=True)
class DiskFact:
    name: str
    nvme: bool = False
    rotational: bool | None = None
    scheduler: str | None = None
    size_bytes: int | None = None


@dataclass(frozen=True)
class HostState:
    """Live, read-only values not present in the inventory (all optional)."""

    sysctl: Mapping[str, str] = field(default_factory=dict)
    """``vm.swappiness`` -> ``"60"`` for the keys the engine cares about."""
    thp_mode: str | None = None
    """Bracketed value of ``/sys/kernel/mm/transparent_hugepage/enabled``."""
    governors: tuple[str, ...] = ()
    """Current ``scaling_governor`` of each cpufreq policy (empty: cpufreq not exposed)."""
    available_governors: tuple[str, ...] = ()
    tuned_available: bool = False
    tuned_profile: str | None = None
    cpupower_available: bool = False
    persistenced_unit: bool | None = None
    """``nvidia-persistenced.service`` exists (``None``: unknown, no systemctl)."""
    persistenced_enabled: bool | None = None
    battery: bool = False
    """A battery is present (laptop): performance governors cost battery and heat."""
    distro_family: str | None = None
    systemctl: bool = False
    llama_unit_present: bool = False
    numa_pinned_node: int | None = None
    """NUMA node our llama.cpp drop-in binds to (``cpu.numa-pin`` applied)."""
    memlock_unlimited: bool = False
    """Our llama.cpp drop-in raises ``LimitMEMLOCK`` (``memory.memlock-llama`` applied)."""
    pcie_links: Mapping[str, tuple[str, str, str, str]] = field(default_factory=dict)
    """PCI address -> (current speed, max speed, current width, max width)."""
    numa_cpulists: Mapping[int, str] = field(default_factory=dict)
    """NUMA node -> ``cpulist`` (``0-15,32-47``) from ``/sys/devices/system/node``."""


@dataclass(frozen=True)
class HostFacts:
    """Everything the optimizations and the runtime-profile calculator read."""

    arch: str | None = None
    cpu_vendor: str | None = None
    cpu_model: str | None = None
    sockets: int | None = None
    physical_cores: int | None = None
    threads: int | None = None
    numa_nodes: int | None = None
    cpu_flags: frozenset[str] = frozenset()
    hypervisor: str | None = None
    container: str | None = None
    memory_total: int | None = None
    memory_available: int | None = None
    cgroup_memory_max: int | None = None
    swap_total: int | None = None
    hugepages_total: int | None = None
    gpus: tuple[GpuFact, ...] = ()
    npus: int = 0
    model_store: str | None = None
    model_store_device: str | None = None
    model_store_fstype: str | None = None
    model_store_mount_options: tuple[str, ...] = ()
    disks: tuple[DiskFact, ...] = ()
    kernel: str | None = None
    systemd: bool | None = None
    selinux: str | None = None
    apparmor: str | None = None
    unknown: Mapping[str, str] = field(default_factory=dict)
    state: HostState = field(default_factory=HostState)

    # -- construction ----------------------------------------------------------------------
    @classmethod
    def from_inventory_dict(cls, data: Mapping[str, Any] | None) -> HostFacts:
        """Build facts from ``Inventory.to_dict()``; every key is optional."""
        data = data or {}
        unknown: dict[str, str] = {}
        cpu = _map(data.get("cpu"))
        mem = _map(data.get("memory"))
        storage = _map(data.get("storage"))
        software = _map(data.get("software"))
        if not cpu:
            unknown["cpu"] = "inventory has no cpu section"
        if not mem:
            unknown["memory"] = "inventory has no memory section"
        for key, reason in _map(cpu.get("unknown")).items():
            unknown[f"cpu.{key}"] = str(reason)
        for key, reason in _map(mem.get("unknown")).items():
            unknown[f"memory.{key}"] = str(reason)

        gpus: list[GpuFact] = []
        npus = 0
        if "accelerators" not in data:
            unknown["accelerators"] = "inventory has no accelerators section"
        for raw in _list(data.get("accelerators")):
            acc = _map(raw)
            kind = acc.get("kind")
            if kind == "npu":
                npus += 1
            if kind != "gpu":
                continue
            vendor_raw = str(acc.get("vendor") or "").lower()
            pci_id = str(acc.get("pci_id") or "")
            if "nvidia" in vendor_raw or pci_id.startswith("10de:"):
                vendor = "nvidia"
            elif (
                "amd" in vendor_raw or "advanced micro" in vendor_raw or pci_id.startswith("1002:")
            ):
                vendor = "amd"
            elif "intel" in vendor_raw or pci_id.startswith("8086:"):
                vendor = "intel"
            else:
                vendor = "other"
            gpus.append(
                GpuFact(
                    vendor=vendor,
                    model=str(acc.get("model") or "unknown GPU"),
                    memory_bytes=_int(acc.get("memory_bytes")),
                    compute_capability=_str(acc.get("compute_capability")),
                    shared_memory=bool(acc.get("shared_memory", False)),
                    usable=bool(acc.get("usable_for_inference", False)),
                    pci_address=_str(acc.get("pci_address")),
                    segment=_str(acc.get("segment")),
                    driver=_str(acc.get("driver")),
                )
            )

        mount = _map(storage.get("model_store_mount"))
        disks = tuple(
            DiskFact(
                name=str(_map(d).get("name")),
                nvme=bool(_map(d).get("nvme", False)),
                rotational=_map(d).get("rotational")
                if isinstance(_map(d).get("rotational"), bool)
                else None,
                scheduler=_str(_map(d).get("scheduler")),
                size_bytes=_int(_map(d).get("size_bytes")),
            )
            for d in _list(storage.get("block_devices"))
            if _map(d).get("name")
        )
        if not storage:
            unknown["storage"] = "inventory has no storage section"
        systemd = software.get("systemd")
        return cls(
            arch=_str(cpu.get("arch")),
            cpu_vendor=_str(cpu.get("vendor")),
            cpu_model=_str(cpu.get("model")),
            sockets=_int(cpu.get("sockets")),
            physical_cores=_int(cpu.get("physical_cores")),
            threads=_int(cpu.get("threads")),
            numa_nodes=_int(cpu.get("numa_nodes")),
            cpu_flags=frozenset(str(f) for f in _list(cpu.get("flags"))),
            hypervisor=_str(cpu.get("hypervisor")),
            container=_str(cpu.get("container")),
            memory_total=_int(mem.get("total_bytes")),
            memory_available=_int(mem.get("available_bytes")),
            cgroup_memory_max=_int(mem.get("cgroup_memory_max_bytes")),
            swap_total=_int(mem.get("swap_total_bytes")),
            hugepages_total=_int(mem.get("hugepages_total")),
            gpus=tuple(gpus),
            npus=npus,
            model_store=_str(storage.get("model_store")),
            model_store_device=_str(storage.get("model_store_device")),
            model_store_fstype=_str(mount.get("fstype")),
            model_store_mount_options=tuple(str(o) for o in _list(mount.get("options"))),
            disks=disks,
            kernel=_str(software.get("kernel")),
            systemd=systemd if isinstance(systemd, bool) else None,
            selinux=_str(software.get("selinux")),
            apparmor=_str(software.get("apparmor")),
            unknown=unknown,
        )

    def with_state(self, state: HostState) -> HostFacts:
        return replace(self, state=state)

    # -- derived facts ---------------------------------------------------------------------
    @property
    def effective_memory(self) -> int | None:
        """RAM usable by the runtimes: total RAM capped by the cgroup limit."""
        if self.memory_total is None:
            return self.cgroup_memory_max
        if self.cgroup_memory_max is None:
            return self.memory_total
        return min(self.memory_total, self.cgroup_memory_max)

    @property
    def usable_gpus(self) -> tuple[GpuFact, ...]:
        return tuple(g for g in self.gpus if g.usable)

    @property
    def discrete_gpus(self) -> tuple[GpuFact, ...]:
        """Usable GPUs with dedicated memory of known size."""
        return tuple(g for g in self.usable_gpus if g.discrete and g.memory_bytes)

    @property
    def nvidia_gpus(self) -> tuple[GpuFact, ...]:
        return tuple(g for g in self.gpus if g.vendor == "nvidia")

    @property
    def is_virtual(self) -> bool:
        return bool(self.hypervisor) or "hypervisor" in self.cpu_flags

    @property
    def is_container(self) -> bool:
        return bool(self.container)

    @property
    def cores_per_numa_node(self) -> int | None:
        if self.physical_cores is None:
            return None
        nodes = self.numa_nodes or 1
        return max(1, self.physical_cores // nodes)

    def disk(self, name: str | None) -> DiskFact | None:
        if name is None:
            return None
        for disk in self.disks:
            if disk.name == name:
                return disk
        return None


# -- live state probe (read-only) -----------------------------------------------------------

#: sysctl keys read by the engine (``/proc/sys`` paths derive from the dotted names).
WATCHED_SYSCTLS: tuple[str, ...] = (
    "vm.swappiness",
    "vm.overcommit_memory",
    "vm.max_map_count",
    "net.core.somaxconn",
)


def _read(ctx: AppContext, absolute: str) -> str | None:
    path = ctx.paths.host(absolute)
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _bracketed(text: str | None) -> str | None:
    if text is None:
        return None
    match = re.search(r"\[([^\]]+)\]", text)
    return match.group(1) if match else (text.split()[0] if text.split() else None)


def _distro_family(ctx: AppContext) -> str | None:
    try:
        return detect_distribution(ctx.paths.os_release).family.value
    except (OSError, ValueError, LocalAIError) as exc:
        ctx.console.debug(f"tuning: distribution unknown: {exc}")
        return None


def _run_out(ctx: AppContext, argv: list[str]) -> tuple[int, str] | None:
    try:
        result = ctx.cmd.run(argv, mutating=False, check=False, timeout=10)
    except CommandError as exc:
        ctx.console.debug(f"tuning: {' '.join(argv)}: {exc.message}")
        return None
    return result.returncode, result.stdout.strip()


def probe_host_state(  # noqa: PLR0915 - flat list of independent read-only probes
    ctx: AppContext, facts: HostFacts | None = None
) -> HostState:
    """Read the live values tuning needs. Never writes, never needs root."""
    sysctl: dict[str, str] = {}
    for key in WATCHED_SYSCTLS:
        value = _read(ctx, "/proc/sys/" + key.replace(".", "/"))
        if value is not None:
            sysctl[key] = value
    thp = _bracketed(_read(ctx, "/sys/kernel/mm/transparent_hugepage/enabled"))

    governors: list[str] = []
    available: tuple[str, ...] = ()
    cpufreq = ctx.paths.host("/sys/devices/system/cpu/cpufreq")
    if cpufreq.is_dir():
        for policy in sorted(cpufreq.glob("policy*")):
            gov = _read(ctx, f"/sys/devices/system/cpu/cpufreq/{policy.name}/scaling_governor")
            if gov:
                governors.append(gov)
            if not available:
                text = _read(
                    ctx,
                    f"/sys/devices/system/cpu/cpufreq/{policy.name}/scaling_available_governors",
                )
                available = tuple(text.split()) if text else ()

    tuned_available = ctx.cmd.which("tuned-adm") is not None
    tuned_profile = None
    if tuned_available:
        out = _run_out(ctx, ["tuned-adm", "active"])
        if out and out[0] == 0:
            match = re.search(r"Current active profile:\s*(\S+)", out[1])
            tuned_profile = match.group(1) if match else None

    systemctl = ctx.cmd.which("systemctl") is not None
    persistenced_unit: bool | None = None
    persistenced_enabled: bool | None = None
    nvidia = facts is None or bool(facts.nvidia_gpus)
    if systemctl and nvidia:
        out = _run_out(ctx, ["systemctl", "is-enabled", "nvidia-persistenced.service"])
        if out is not None:
            code, text = out
            persistenced_unit = text not in ("", "not-found") and "No such file" not in text
            persistenced_enabled = code == 0  # enabled, static, alias...: nothing to enable

    power = ctx.paths.host("/sys/class/power_supply")
    battery = power.is_dir() and any(p.name.startswith("BAT") for p in power.iterdir())

    units = ctx.paths.systemd_units
    dropin = units / f"{LLAMA_UNIT}.d" / "90-tuning.conf"
    numa_node: int | None = None
    memlock = False
    if dropin.exists():
        text = dropin.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"^NUMAMask=(\d+)\s*$", text, re.MULTILINE)
        numa_node = int(match.group(1)) if match else None
        memlock = bool(re.search(r"^LimitMEMLOCK=infinity\s*$", text, re.MULTILINE))

    links: dict[str, tuple[str, str, str, str]] = {}
    for gpu in facts.discrete_gpus if facts else ():
        if not gpu.pci_address:
            continue
        base = f"/sys/bus/pci/devices/{gpu.pci_address}"
        values = [
            _read(ctx, f"{base}/{name}")
            for name in (
                "current_link_speed",
                "max_link_speed",
                "current_link_width",
                "max_link_width",
            )
        ]
        if all(values):
            links[gpu.pci_address] = (
                str(values[0]),
                str(values[1]),
                str(values[2]),
                str(values[3]),
            )

    cpulists: dict[int, str] = {}
    nodes = ctx.paths.host("/sys/devices/system/node")
    if nodes.is_dir():
        for node in sorted(nodes.glob("node[0-9]*")):
            text = _read(ctx, f"/sys/devices/system/node/{node.name}/cpulist")
            if text and re.fullmatch(r"[0-9,-]+", text):
                cpulists[int(node.name[4:])] = text

    return HostState(
        numa_cpulists=cpulists,
        sysctl=sysctl,
        thp_mode=thp,
        governors=tuple(governors),
        available_governors=available,
        tuned_available=tuned_available,
        tuned_profile=tuned_profile,
        cpupower_available=ctx.cmd.which("cpupower") is not None,
        persistenced_unit=persistenced_unit,
        persistenced_enabled=persistenced_enabled,
        battery=battery,
        distro_family=_distro_family(ctx),
        systemctl=systemctl,
        llama_unit_present=(units / LLAMA_UNIT).exists(),
        numa_pinned_node=numa_node,
        memlock_unlimited=memlock,
        pcie_links=links,
    )
