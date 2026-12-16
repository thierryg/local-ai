"""GPU strategies: NVIDIA, AMD and Intel (research: docs/research/gpu-stacks.md §1-§5).

Detection layers, each only adding information: PCI sysfs -> DRM/vendor device nodes ->
loaded kernel module -> vendor library (NVML / AMD SMI, live host only) -> vendor CLI
(``nvidia-smi``). No layer needs root.
"""

from __future__ import annotations

import contextlib
import importlib
import re
from collections.abc import Sequence
from types import ModuleType
from typing import Any

from local_ai_infra.hardware.gpu_support import INFERENCE_MIN_CC, parse_cc
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import MIB, Accelerator, AcceleratorKind
from local_ai_infra.hardware.pci import (
    VENDOR_AMD,
    VENDOR_INTEL,
    VENDOR_NVIDIA,
    PciDevice,
    describe,
    normalize_address,
)
from local_ai_infra.hardware.probes import (
    AcceleratorProbe,
    ProbeInput,
    all_accessible,
    dev_glob,
    driver_notes,
    drm_nodes,
    existing,
    module_version,
    register,
)

# CUDA <-> driver branch (CUDA 13.5 U1 release notes, Table 2; gpu-stacks.md §1.1,
# verified 2026-12-15). Used only when NVML is unavailable, to state the *maximum* CUDA
# version a driver branch supports.
CUDA_BY_DRIVER_BRANCH: tuple[tuple[int, str], ...] = (
    (620, "13.5"),
    (615, "13.4"),
    (610, "13.3"),
    (595, "13.2"),
    (590, "13.1"),
    (580, "13.0"),
    (525, "12.x"),
)
# Compute capability floor of the CUDA 13 stack: Turing (gpu-stacks.md §1.2, 2026-12-15).
CUDA13_MIN_COMPUTE_CAPABILITY = (7, 5)

# LLVM targets officially supported by ROCm 10.2.0 (gpu-stacks.md §2.2, verified 2026-12-15).
ROCM_SUPPORTED_GFX: frozenset[str] = frozenset(
    {
        "gfx950",
        "gfx942",
        "gfx90a",
        "gfx908",
        "gfx1201",
        "gfx1200",
        "gfx1100",
        "gfx1101",
        "gfx1102",
        "gfx1030",
        "gfx1151",
        "gfx1150",
        "gfx1152",
        "gfx1153",
        "gfx1103",
    }
)
AMD_INSTINCT_GFX: frozenset[str] = frozenset({"gfx950", "gfx942", "gfx90a", "gfx908"})
AMD_APU_GFX: frozenset[str] = frozenset({"gfx1151", "gfx1150", "gfx1152", "gfx1153", "gfx1103"})

KFD_NODES = "/sys/class/kfd/kfd/topology/nodes"


def import_optional(module: str) -> ModuleType | None:
    """Import an optional vendor binding; ``None`` when not installed or broken."""
    try:
        return importlib.import_module(module)
    except ImportError:
        return None
    except OSError:  # binding present but its shared library is missing
        return None


def cuda_for_driver(version: str | None) -> str | None:
    if not version:
        return None
    try:
        major = int(version.split(".")[0])
    except ValueError:
        return None
    for branch, cuda in CUDA_BY_DRIVER_BRANCH:
        if major >= branch:
            return cuda
    return None


# -- NVIDIA ----------------------------------------------------------------------------------
def _nvml_devices(nvml: Any) -> dict[str, dict[str, str | int]]:
    """Query NVML (``nvidia-ml-py``). Keys: normalized PCI address."""
    result: dict[str, dict[str, str | int]] = {}
    errors: tuple[type[BaseException], ...] = (getattr(nvml, "NVMLError", OSError), OSError)
    try:
        nvml.nvmlInit()
    except errors:
        return result
    try:
        driver = _text(nvml.nvmlSystemGetDriverVersion())
        cuda_raw = int(nvml.nvmlSystemGetCudaDriverVersion())
        cuda = f"{cuda_raw // 1000}.{(cuda_raw % 1000) // 10}"
        for index in range(int(nvml.nvmlDeviceGetCount())):
            handle = nvml.nvmlDeviceGetHandleByIndex(index)
            bus = normalize_address(_text(nvml.nvmlDeviceGetPciInfo(handle).busId))
            major, minor = nvml.nvmlDeviceGetCudaComputeCapability(handle)
            result[bus] = {
                "name": _text(nvml.nvmlDeviceGetName(handle)),
                "memory": int(nvml.nvmlDeviceGetMemoryInfo(handle).total),
                "driver": driver,
                "cuda": cuda,
                "cc": f"{major}.{minor}",
                "source": "nvml",
            }
    except errors:
        return result
    finally:
        with contextlib.suppress(*errors):  # shutdown failure after a query is harmless
            nvml.nvmlShutdown()
    return result


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


NVIDIA_SMI_FIELDS = "pci.bus_id,name,memory.total,driver_version,compute_cap"


def _nvidia_smi_devices(env: ProbeEnv) -> dict[str, dict[str, str | int]]:
    result: dict[str, dict[str, str | int]] = {}
    for fields in (NVIDIA_SMI_FIELDS, NVIDIA_SMI_FIELDS.rsplit(",", 1)[0]):
        res = env.run(["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"])
        if res is None:
            return result
        if res.ok:
            break
    else:
        return result
    for line in res.stdout.splitlines():
        cols = [c.strip() for c in line.split(",")]
        if len(cols) < 4:
            continue
        entry: dict[str, str | int] = {"name": cols[1], "driver": cols[3], "source": "nvidia-smi"}
        with contextlib.suppress(ValueError):  # "[N/A]" on some vGPUs: memory stays unknown
            entry["memory"] = int(float(cols[2]) * MIB)
        if len(cols) > 4 and re.fullmatch(r"\d+\.\d+", cols[4]):
            entry["cc"] = cols[4]
        result[normalize_address(cols[0])] = entry
    return result


@register
class NvidiaGpuProbe(AcceleratorProbe):
    name = "nvidia-gpu"
    priority = 10

    def claims(self, dev: PciDevice) -> bool:
        return dev.vendor == VENDOR_NVIDIA and dev.is_display

    def _vendor_data(self, env: ProbeEnv) -> dict[str, dict[str, str | int]]:
        if env.live:
            nvml = import_optional("pynvml")
            if nvml is not None:
                data = _nvml_devices(nvml)
                if data:
                    return data
        return _nvidia_smi_devices(env)

    def _nodes(self, env: ProbeEnv) -> tuple[str, ...]:
        return tuple(
            n for n in dev_glob(env, "nvidia") if re.fullmatch(r"/dev/nvidia(ctl|\d+|-uvm)", n)
        )

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        env = data.env
        loaded = module_version(env, "nvidia")
        vendor_data = self._vendor_data(env) if loaded else {}
        nodes = self._nodes(env)
        has_ctl = "/dev/nvidiactl" in nodes and any(re.search(r"\d$", n) for n in nodes)
        out: list[Accelerator] = []
        for dev in devices:
            vendor, model = describe(data.pci_ids, dev, "NVIDIA")
            info = vendor_data.get(dev.address, {})
            notes = driver_notes(dev, ("nvidia",))
            if dev.driver == "nouveau":
                notes.append(
                    "nouveau conflicts with the NVIDIA driver: CUDA unavailable "
                    "(Vulkan through NVK may work)"
                )
            driver_version = str(info["driver"]) if "driver" in info else None
            if driver_version is None and loaded not in (None, "loaded"):
                driver_version = loaded
            if loaded and not info:
                notes.append("NVML and nvidia-smi unavailable: VRAM and compute capability unknown")
            bound = dev.driver == "nvidia"
            if bound and not has_ctl:
                notes.append("/dev/nvidiactl or /dev/nvidiaN missing (driver not initialized?)")
            apis: tuple[str, ...] = ()
            if bound:
                apis = ("cuda", "vulkan")
            elif dev.driver == "nouveau":
                apis = ("vulkan",)
            cuda = str(info["cuda"]) if "cuda" in info else cuda_for_driver(driver_version)
            cc = parse_cc(str(info["cc"])) if "cc" in info else None
            too_old = cc is not None and cc < INFERENCE_MIN_CC
            if too_old:
                notes.append(
                    f"compute capability {info['cc']}: not supported by current CUDA "
                    "runtimes; inference stays on CPU"
                )
            out.append(
                Accelerator(
                    kind=AcceleratorKind.GPU,
                    vendor=vendor,
                    model=str(info.get("name") or model),
                    pci_address=dev.address,
                    pci_id=dev.pci_id,
                    driver=dev.driver,
                    driver_version=driver_version,
                    memory_bytes=int(info["memory"]) if "memory" in info else None,
                    compute_api=apis,
                    compute_capability=str(info["cc"]) if "cc" in info else None,
                    cuda_version=cuda,
                    device_nodes=nodes if bound else drm_nodes(env, dev),
                    device_nodes_accessible=all_accessible(env, nodes) if bound else None,
                    usable_for_inference=bound and has_ctl and not too_old,
                    source=str(info.get("source", "sysfs")),
                    notes=tuple(notes),
                )
            )
        return out

    def beyond_pci(self, data: ProbeInput, found: Sequence[Accelerator]) -> list[Accelerator]:
        if any(a.vendor.startswith("NVIDIA") and a.kind is AcceleratorKind.GPU for a in found):
            return []
        nodes = self._nodes(data.env)
        if "/dev/nvidiactl" not in nodes or not any(re.search(r"\d$", n) for n in nodes):
            return []
        return [
            Accelerator(
                kind=AcceleratorKind.GPU,
                vendor="NVIDIA",
                model="NVIDIA GPU (device nodes only)",
                compute_api=("cuda",),
                device_nodes=nodes,
                device_nodes_accessible=all_accessible(data.env, nodes),
                usable_for_inference=True,
                source="device-nodes",
                notes=(
                    "GPU visible via device nodes, PCI not visible (container with CDI or "
                    "--gpus injection?)",
                ),
            )
        ]


# -- AMD ---------------------------------------------------------------------------------------
def gfx_from_version(value: int) -> str | None:
    """KFD ``gfx_target_version`` (``110000``) -> LLVM target (``gfx1100``)."""
    if value <= 0:
        return None
    major, minor, step = value // 10000, (value // 100) % 100, value % 100
    return f"gfx{major}{minor:x}{step:x}"


def kfd_targets(env: ProbeEnv) -> dict[str, str]:
    """PCI address -> gfx target from the KFD topology (GPU nodes only)."""
    targets: dict[str, str] = {}
    for node in env.listdir(KFD_NODES):
        text = env.read(f"{KFD_NODES}/{node}/properties")
        if not text:
            continue
        props: dict[str, int] = {}
        for line in text.splitlines():
            key, _, value = line.partition(" ")
            try:
                props[key] = int(value.strip())
            except ValueError:
                continue
        gfx = gfx_from_version(props.get("gfx_target_version", 0))
        if gfx is None:
            continue
        loc = props.get("location_id", 0)
        address = (
            f"{props.get('domain', 0):04x}:{loc >> 8:02x}:{(loc >> 3) & 0x1F:02x}.{loc & 0x7:x}"
        )
        targets[address] = gfx
    return targets


def _amdsmi_vram(env: ProbeEnv) -> dict[str, int]:
    """PCI address -> VRAM bytes via the ``amdsmi`` Python module (live host only).

    API names per the AMD SMI Python documentation (not re-verified 2026-12-15); any
    failure falls back to sysfs, which needs no ROCm at all.
    """
    if not env.live:
        return {}
    smi = import_optional("amdsmi")
    if smi is None:
        return {}
    errors: tuple[type[BaseException], ...] = (
        getattr(smi, "AmdSmiException", OSError),
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
    )
    result: dict[str, int] = {}
    try:
        smi.amdsmi_init()
        for handle in smi.amdsmi_get_processor_handles():
            bdf = normalize_address(str(smi.amdsmi_get_gpu_device_bdf(handle)))
            result[bdf] = int(smi.amdsmi_get_gpu_vram_info(handle)["vram_size"]) * MIB
        smi.amdsmi_shut_down()
    except errors:
        return {}
    return result


@register
class AmdGpuProbe(AcceleratorProbe):
    name = "amd-gpu"
    priority = 20

    def claims(self, dev: PciDevice) -> bool:
        return dev.vendor == VENDOR_AMD and dev.is_display

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        env = data.env
        loaded = module_version(env, "amdgpu")
        targets = kfd_targets(env)
        smi_vram = _amdsmi_vram(env)
        kfd = existing(env, ["/dev/kfd"])
        out: list[Accelerator] = []
        for dev in devices:
            vendor, model = describe(data.pci_ids, dev, "AMD")
            notes = driver_notes(dev, ("amdgpu",))
            bound = dev.driver == "amdgpu"
            gfx = targets.get(dev.address)
            if gfx is None and len(devices) == 1 and len(targets) == 1:
                gfx = next(iter(targets.values()))
            vram = smi_vram.get(dev.address) or env.read_int(dev.sysfs / "mem_info_vram_total")
            source = "amdsmi" if dev.address in smi_vram else "sysfs"
            segment: str | None = None
            shared = False
            if gfx in AMD_INSTINCT_GFX:
                segment = "datacenter"
            elif gfx in AMD_APU_GFX:
                segment, shared = "integrated", True
                notes.append("APU: VRAM carve-out shown; the GPU can also use system RAM (GTT)")
            elif gfx is not None:
                segment = "consumer"
            if bound and gfx is None:
                notes.append(
                    "gfx target unknown (/sys/class/kfd not exposed): ROCm support unverified"
                )
            rocm_ok = bound and gfx in ROCM_SUPPORTED_GFX and bool(kfd)
            if bound and gfx is not None and gfx not in ROCM_SUPPORTED_GFX:
                notes.append(f"{gfx} is not in the ROCm 10.2 support matrix: prefer Vulkan")
            nodes = (*kfd, *existing(env, drm_nodes(env, dev))) if bound else ()
            apis = (("rocm", "hip") if rocm_ok else ()) + (("vulkan",) if bound else ())
            out.append(
                Accelerator(
                    kind=AcceleratorKind.GPU,
                    vendor=vendor,
                    model=model,
                    pci_address=dev.address,
                    pci_id=dev.pci_id,
                    driver=dev.driver,
                    driver_version=loaded if loaded != "loaded" else None,
                    memory_bytes=vram,
                    shared_memory=shared,
                    compute_api=apis,
                    gfx_target=gfx,
                    segment=segment,
                    device_nodes=nodes,
                    device_nodes_accessible=all_accessible(env, nodes),
                    usable_for_inference=bound
                    and any(n.startswith("/dev/dri/renderD") for n in nodes),
                    source=source,
                    notes=tuple(notes),
                )
            )
        return out


# -- Intel -------------------------------------------------------------------------------------
@register
class IntelGpuProbe(AcceleratorProbe):
    name = "intel-gpu"
    priority = 30

    def claims(self, dev: PciDevice) -> bool:
        return dev.vendor == VENDOR_INTEL and dev.is_display

    def probe(self, data: ProbeInput, devices: Sequence[PciDevice]) -> list[Accelerator]:
        env = data.env
        out: list[Accelerator] = []
        for dev in devices:
            vendor, model = describe(data.pci_ids, dev, "Intel")
            notes = driver_notes(dev, ("i915", "xe"))
            bound = dev.driver in ("i915", "xe")
            # Integrated Intel graphics sits at 00:02.0 on every client platform.
            integrated = dev.address.endswith("00:02.0")
            if integrated:
                notes.append("integrated GPU: shares system RAM; modest LLM throughput")
            else:
                notes.append("dedicated VRAM size is not exposed by sysfs without vendor tools")
            nodes = existing(env, drm_nodes(env, dev)) if bound else ()
            apis = ("sycl", "level-zero", "opencl", "vulkan", "openvino") if bound else ()
            out.append(
                Accelerator(
                    kind=AcceleratorKind.GPU,
                    vendor=vendor,
                    model=model,
                    pci_address=dev.address,
                    pci_id=dev.pci_id,
                    driver=dev.driver,
                    driver_version=None,
                    memory_bytes=None,
                    shared_memory=integrated,
                    compute_api=apis,
                    segment="integrated" if integrated else "discrete",
                    device_nodes=nodes,
                    device_nodes_accessible=all_accessible(env, nodes),
                    usable_for_inference=bound and any("renderD" in n for n in nodes),
                    notes=tuple(notes),
                )
            )
        return out
