"""Accelerator probe strategies and their registry.

Each strategy *claims* the PCI functions it understands (first match wins, in registration
order) and turns them into :class:`Accelerator` records. Strategies may also report devices
that are not visible on PCI (``beyond_pci``): GPUs injected into a container through device
nodes, USB Edge TPUs, platform NPUs.
"""

from __future__ import annotations

import dataclasses
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import Accelerator, PcieLink
from local_ai_infra.hardware.pci import PciDevice, PciIdDatabase


@dataclass(frozen=True)
class ProbeInput:
    env: ProbeEnv
    pci_ids: PciIdDatabase
    all_pci: tuple[PciDevice, ...]


class AcceleratorProbe(ABC):
    """Strategy for one vendor or device family."""

    name: str = "probe"
    priority: int = 500
    """Lower runs first; the first strategy that claims a PCI function owns it."""

    @abstractmethod
    def claims(self, dev: PciDevice) -> bool:
        """True when this strategy handles the PCI function."""

    @abstractmethod
    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        """Describe the claimed PCI functions."""

    def beyond_pci(self, data: ProbeInput, found: Sequence[Accelerator]) -> list[Accelerator]:
        """Devices not visible on PCI (default: none)."""
        return []


_REGISTRY: list[AcceleratorProbe] = []


P = TypeVar("P", bound=AcceleratorProbe)


def register(cls: type[P]) -> type[P]:
    """Class decorator: add one instance of the strategy to the registry."""
    _REGISTRY.append(cls())
    return cls


def registered_probes() -> tuple[AcceleratorProbe, ...]:
    """Registered strategies sorted by ``priority`` (import order does not matter)."""
    return tuple(sorted(_REGISTRY, key=lambda p: p.priority))


def run_probes(
    data: ProbeInput,
    probes: Sequence[AcceleratorProbe] | None = None,
    *,
    on_probe: Callable[[str], None] | None = None,
) -> list[Accelerator]:
    probes = registered_probes() if probes is None else probes
    remaining = list(data.all_pci)
    found: list[Accelerator] = []
    for strategy in probes:
        if on_probe is not None:
            on_probe(strategy.name)
        mine = [d for d in remaining if strategy.claims(d)]
        remaining = [d for d in remaining if d not in mine]
        if mine:
            by_address = {d.address: d for d in mine}
            for acc in strategy.probe(data, mine):
                dev = by_address.get(acc.pci_address or "")
                link = pcie_link(data.env, dev) if dev is not None else None
                found.append(dataclasses.replace(acc, pcie=link) if link else acc)
        found.extend(strategy.beyond_pci(data, found))
    return found


def pcie_link(env: ProbeEnv, dev: PciDevice) -> PcieLink | None:
    """Link speed/width; ``None`` for integrated devices (``Unknown``, width 0 or 255)."""

    def width(name: str) -> int | None:
        value = env.read_int(dev.sysfs / name)
        return value if value is not None and 0 < value < 255 else None

    def speed(name: str) -> str | None:
        value = env.read_str(dev.sysfs / name)
        return value if value and value[0].isdigit() else None

    link = PcieLink(
        speed("current_link_speed"),
        speed("max_link_speed"),
        width("current_link_width"),
        width("max_link_width"),
    )
    if link == PcieLink():
        return None
    return link


# -- helpers shared by strategies --------------------------------------------------------------
def drm_nodes(env: ProbeEnv, dev: PciDevice) -> tuple[str, ...]:
    """``/dev/dri/card*`` and ``/dev/dri/renderD*`` belonging to one PCI function."""
    names = env.listdir(dev.sysfs / "drm")
    return tuple(f"/dev/dri/{n}" for n in names if n.startswith(("card", "renderD")))


def existing(env: ProbeEnv, nodes: Sequence[str]) -> tuple[str, ...]:
    return tuple(n for n in nodes if env.exists(n))


def all_accessible(env: ProbeEnv, nodes: Sequence[str]) -> bool | None:
    if not nodes:
        return None
    return all(env.accessible(n) for n in nodes)


def dev_glob(env: ProbeEnv, prefix: str, directory: str = "/dev") -> tuple[str, ...]:
    return tuple(f"{directory}/{n}" for n in env.listdir(directory) if n.startswith(prefix))


def module_version(env: ProbeEnv, module: str) -> str | None:
    """Version of a loaded kernel module (``loaded`` when it has no version file)."""
    if not env.exists(f"/sys/module/{module}"):
        return None
    return env.read_str(f"/sys/module/{module}/version") or "loaded"


def driver_notes(dev: PciDevice, expected: Sequence[str]) -> list[str]:
    if dev.driver is None:
        return [f"no kernel driver bound (expected: {', '.join(expected)})"]
    if dev.driver == "vfio-pci":
        return ["bound to vfio-pci: reserved for PCI passthrough to a virtual machine"]
    if dev.driver not in expected:
        return [f"bound to '{dev.driver}' instead of {', '.join(expected)}"]
    return []
