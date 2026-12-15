"""Non-GPU accelerator strategies: NPU, TPU, LPU, DPU and generic PCI accelerators.

Strategies run by ``priority`` (first claim wins): GPUs (10-30), NPU, TPU, LPU, DPU, and
:class:`GenericAcceleratorProbe` last (1000).
"""

from __future__ import annotations

from collections.abc import Sequence

from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import Accelerator, AcceleratorKind
from local_ai_infra.hardware.pci import (
    BLUEFIELD_DEVICES,
    CLASS_ACCELERATOR,
    CORAL_PCI_DEVICE,
    CORAL_USB_IDS_UNVERIFIED,
    INTEL_IPU_DEVICES,
    VENDOR_AMD_CPU,
    VENDOR_GROQ,
    VENDOR_GUC,
    VENDOR_HABANA,
    VENDOR_HAILO,
    VENDOR_INTEL,
    VENDOR_MELLANOX,
    VENDOR_PENSANDO,
    VENDOR_TENSTORRENT,
    PciDevice,
    describe,
)
from local_ai_infra.hardware.probes import (
    AcceleratorProbe,
    ProbeInput,
    all_accessible,
    dev_glob,
    driver_notes,
    register,
)

ACCEL_CLASS = "/sys/class/accel"
NPU_DRIVERS = frozenset({"intel_vpu", "amdxdna"})
# AMD XDNA NPUs, vendor 0x1022: 1502 "Phoenix/Hawk Point Neural Processing Unit",
# 17f0 "Strix/Krackan/Krackan2/Strix Halo Neural Processing Unit" (pci-ids 2026.12.14).
AMD_NPU_DEVICES = frozenset({0x1502, 0x17F0})


def accel_nodes(env: ProbeEnv) -> dict[str, tuple[str, str | None]]:
    """``/dev/accel/accelN`` -> (PCI address or device name, driver) from /sys/class/accel."""
    nodes: dict[str, tuple[str, str | None]] = {}
    for name in env.listdir(ACCEL_CLASS):
        if not name.startswith("accel"):
            continue
        target = env.link_name(f"{ACCEL_CLASS}/{name}/device") or "?"
        driver = env.link_name(f"{ACCEL_CLASS}/{name}/device/driver")
        nodes[f"/dev/accel/{name}"] = (target, driver)
    return nodes


def nodes_for(env: ProbeEnv, address: str) -> tuple[str, ...]:
    return tuple(node for node, (target, _) in accel_nodes(env).items() if target == address)


# -- NPU ---------------------------------------------------------------------------------------
@register
class NpuProbe(AcceleratorProbe):
    """Intel NPU (``intel_vpu``) and AMD XDNA (``amdxdna``) on the DRM accel subsystem."""

    name = "npu"
    priority = 40

    def claims(self, dev: PciDevice) -> bool:
        if dev.driver in NPU_DRIVERS:
            return True
        if dev.vendor == VENDOR_AMD_CPU and dev.device in AMD_NPU_DEVICES:
            return True
        return dev.vendor == VENDOR_INTEL and dev.base_class == CLASS_ACCELERATOR

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        env = data.env
        out: list[Accelerator] = []
        for dev in devices:
            intel = dev.vendor == VENDOR_INTEL
            expected = "intel_vpu" if intel else "amdxdna"
            vendor, model = describe(data.pci_ids, dev, "Intel" if intel else "AMD")
            nodes = nodes_for(env, dev.address)
            notes = driver_notes(dev, (expected,))
            if intel:
                apis: tuple[str, ...] = ("openvino", "level-zero") if dev.driver else ()
                notes.append(
                    "usable through OpenVINO (NPU plugin, user-space driver "
                    "intel/linux-npu-driver); small/quantized models, limited context"
                )
            else:
                apis = ("xrt",) if dev.driver else ()
                notes.append("AMD XDNA: no LLM runtime managed by local-ai targets it yet")
            if dev.driver and not nodes:
                notes.append("no /dev/accel node for this device")
            out.append(
                Accelerator(
                    kind=AcceleratorKind.NPU,
                    vendor=vendor,
                    model=model,
                    pci_address=dev.address,
                    pci_id=dev.pci_id,
                    driver=dev.driver,
                    compute_api=apis,
                    shared_memory=True,
                    segment="client",
                    device_nodes=nodes,
                    device_nodes_accessible=all_accessible(env, nodes),
                    usable_for_inference=intel and dev.driver == "intel_vpu" and bool(nodes),
                    notes=tuple(notes),
                )
            )
        return out


# -- TPU ---------------------------------------------------------------------------------------
CLOUD_TPU_NOTE = "Cloud TPUs are a Google Cloud service, not local hardware"


@register
class CoralTpuProbe(AcceleratorProbe):
    """Google Coral Edge TPU: PCIe/M.2 (``apex`` driver from ``gasket-dkms``) and USB."""

    name = "coral-tpu"
    priority = 50

    def claims(self, dev: PciDevice) -> bool:
        return dev.vendor == VENDOR_GUC and dev.device == CORAL_PCI_DEVICE

    @staticmethod
    def _note() -> tuple[str, ...]:
        return (
            "Edge TPU runs compiled TensorFlow Lite models (~8 MB on-chip SRAM): "
            "not usable for LLM inference",
            CLOUD_TPU_NOTE,
        )

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        env = data.env
        nodes = dev_glob(env, "apex_")
        out: list[Accelerator] = []
        for dev in devices:
            vendor, model = describe(data.pci_ids, dev, "Global Unichip Corp.")
            notes = [*driver_notes(dev, ("apex",)), *self._note()]
            out.append(
                Accelerator(
                    kind=AcceleratorKind.TPU,
                    vendor=f"Google Coral ({vendor})",
                    model=model,
                    pci_address=dev.address,
                    pci_id=dev.pci_id,
                    driver=dev.driver,
                    compute_api=("tflite-edgetpu",) if dev.driver == "apex" else (),
                    device_nodes=nodes,
                    device_nodes_accessible=all_accessible(env, nodes),
                    usable_for_inference=False,
                    notes=tuple(notes),
                )
            )
        return out

    def beyond_pci(self, data: ProbeInput, found: Sequence[Accelerator]) -> list[Accelerator]:
        env = data.env
        out: list[Accelerator] = []
        has_pci = any(a.kind is AcceleratorKind.TPU and a.pci_address for a in found)
        nodes = dev_glob(env, "apex_")
        if nodes and not has_pci:
            out.append(
                Accelerator(
                    kind=AcceleratorKind.TPU,
                    vendor="Google Coral",
                    model="Edge TPU (apex device)",
                    device_nodes=nodes,
                    device_nodes_accessible=all_accessible(env, nodes),
                    source="device-nodes",
                    notes=self._note(),
                )
            )
        usb = "/sys/bus/usb/devices"
        for name in env.listdir(usb):
            vid = env.read_int(f"{usb}/{name}/idVendor", 16)
            pid = env.read_int(f"{usb}/{name}/idProduct", 16)
            if vid is None or pid is None or (vid, pid) not in CORAL_USB_IDS_UNVERIFIED:
                continue
            out.append(
                Accelerator(
                    kind=AcceleratorKind.TPU,
                    vendor="Google Coral",
                    model="USB Accelerator (Edge TPU)",
                    pci_id=f"usb {vid:04x}:{pid:04x}",
                    source="usb",
                    notes=(
                        f"identified by USB id {vid:04x}:{pid:04x} (community-documented, not "
                        "verified on an official source)",
                        *self._note(),
                    ),
                )
            )
        return out


# -- LPU ---------------------------------------------------------------------------------------
@register
class GroqLpuProbe(AcceleratorProbe):
    name = "groq-lpu"
    priority = 60

    def claims(self, dev: PciDevice) -> bool:
        return dev.vendor == VENDOR_GROQ

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        out: list[Accelerator] = []
        for dev in devices:
            vendor, model = describe(data.pci_ids, dev, "Groq")
            out.append(
                Accelerator(
                    kind=AcceleratorKind.LPU,
                    vendor=vendor,
                    model=model,
                    pci_address=dev.address,
                    pci_id=dev.pci_id,
                    driver=dev.driver,
                    usable_for_inference=False,
                    notes=(
                        "Groq LPUs are mainly consumed as a cloud service; no open local "
                        "runtime is integrated by local-ai",
                    ),
                )
            )
        return out


# -- DPU ---------------------------------------------------------------------------------------
@register
class DpuProbe(AcceleratorProbe):
    """NVIDIA BlueField, AMD Pensando and Intel IPU: one record per PCI slot."""

    name = "dpu"
    priority = 70

    def claims(self, dev: PciDevice) -> bool:
        return (
            (dev.vendor == VENDOR_MELLANOX and dev.device in BLUEFIELD_DEVICES)
            or dev.vendor == VENDOR_PENSANDO
            or (dev.vendor == VENDOR_INTEL and dev.device in INTEL_IPU_DEVICES)
        )

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        slots: dict[str, list[PciDevice]] = {}
        for dev in devices:
            slots.setdefault(dev.address.rsplit(".", 1)[0], []).append(dev)
        out: list[Accelerator] = []
        for functions in slots.values():
            first = functions[0]
            family = {
                VENDOR_MELLANOX: "NVIDIA BlueField",
                VENDOR_PENSANDO: "AMD Pensando",
                VENDOR_INTEL: "Intel IPU",
            }[first.vendor]
            vendor, model = describe(data.pci_ids, first, family)
            drivers = sorted({d.driver for d in functions if d.driver})
            out.append(
                Accelerator(
                    kind=AcceleratorKind.DPU,
                    vendor=vendor,
                    model=f"{family}: {model}",
                    pci_address=first.address,
                    pci_id=first.pci_id,
                    driver=", ".join(drivers) or None,
                    usable_for_inference=False,
                    notes=(
                        f"network offload, not used for inference ({len(functions)} PCI "
                        "function(s))",
                    ),
                )
            )
        return out


# -- other AI accelerators -------------------------------------------------------------------
_KNOWN_OTHER = {
    VENDOR_HABANA: "Intel Gaudi (Habana Labs)",
    VENDOR_TENSTORRENT: "Tenstorrent",
    VENDOR_HAILO: "Hailo",
}


@register
class GenericAcceleratorProbe(AcceleratorProbe):
    """Known AI accelerators without integration, and any other PCI class 0x12 device."""

    name = "generic-accelerator"
    priority = 1000

    def claims(self, dev: PciDevice) -> bool:
        return dev.vendor in _KNOWN_OTHER or dev.base_class == CLASS_ACCELERATOR

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        out: list[Accelerator] = []
        for dev in devices:
            known = _KNOWN_OTHER.get(dev.vendor)
            vendor, model = describe(data.pci_ids, dev, known or "unknown vendor")
            note = (
                f"{known} accelerator: no runtime integrated by local-ai"
                if known
                else "unknown accelerator (PCI class 0x12): not used for inference"
            )
            nodes = nodes_for(data.env, dev.address)
            out.append(
                Accelerator(
                    kind=AcceleratorKind.OTHER,
                    vendor=vendor,
                    model=model,
                    pci_address=dev.address,
                    pci_id=dev.pci_id,
                    driver=dev.driver,
                    device_nodes=nodes,
                    device_nodes_accessible=all_accessible(data.env, nodes),
                    usable_for_inference=False,
                    notes=(note,),
                )
            )
        return out

    def beyond_pci(self, data: ProbeInput, found: Sequence[Accelerator]) -> list[Accelerator]:
        """Accel devices not on PCI (platform NPUs on ARM SoCs, for example).

        Reported here, by the last strategy, so every PCI strategy had its chance first.
        """
        known = {a.pci_address for a in found}
        pci = {d.address for d in data.all_pci}
        out: list[Accelerator] = []
        for node, (target, driver) in accel_nodes(data.env).items():
            if target in known or target in pci:
                continue
            out.append(
                Accelerator(
                    kind=AcceleratorKind.NPU,
                    vendor="unknown",
                    model=f"accel device {target}",
                    driver=driver,
                    device_nodes=(node,),
                    device_nodes_accessible=all_accessible(data.env, (node,)),
                    source="accel-class",
                    notes=(
                        "non-PCI accelerator exposed through the DRM accel subsystem; "
                        "no runtime integrated",
                    ),
                )
            )
        return out
