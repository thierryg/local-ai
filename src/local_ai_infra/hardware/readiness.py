"""Readiness assessment: does this host meet the prerequisites, and what should change?

Each check returns PASS, WARN, FAIL or INFO with a remediation. The overall verdict is
NOT_READY when any check fails (exit code PRECHECK=4), READY_WITH_WARNINGS when any check
warns (DEGRADED=14), READY otherwise (OK=0). Thresholds and their rationale are documented
in docs/administration/hardware-inventory.md.
"""

from __future__ import annotations

import errno
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from local_ai_infra.core.errors import ExitCode
from local_ai_infra.distributions.detect import Distribution, Tier
from local_ai_infra.hardware.gpu import CUDA13_MIN_COMPUTE_CAPABILITY, ROCM_SUPPORTED_GFX
from local_ai_infra.hardware.gpu_support import INFERENCE_MIN_CC, GpuAssessment, assess_gpu
from local_ai_infra.hardware.model import (
    GIB,
    AcceleratorKind,
    Inventory,
    PcieLink,
    to_jsonable,
)
from local_ai_infra.hardware.recommend import Recommendation, recommend
from local_ai_infra.settings import Settings

# -- thresholds (rationale in docs/administration/hardware-inventory.md) ------------------
RAM_FAIL_GIB = 8
RAM_WARN_GIB = 16
AVAILABLE_WARN_GIB = 4
MEMORY_PSI_WARN = 10.0
NVIDIA_CUDA13_MIN_DRIVER = 580  # gpu-stacks.md §6 (2026-12-15)
NVIDIA_CUDA12_MIN_DRIVER = 525
SUPPORTED_ARCHES = ("x86_64", "aarch64")
NETWORK_FS = frozenset({"nfs", "nfs4", "cifs", "smb3", "sshfs", "fuse.sshfs", "9p"})


class Status(StrEnum):
    PASS = "pass"  # noqa: S105 - status name, not a credential
    WARN = "warn"
    FAIL = "fail"
    INFO = "info"


class Verdict(StrEnum):
    READY = "ready"
    READY_WITH_WARNINGS = "ready_with_warnings"
    NOT_READY = "not_ready"


@dataclass(frozen=True)
class Check:
    id: str
    title: str
    status: Status
    detail: str
    remediation: str | None = None


PortState = str  # "free" | "in use" | "privileged"
PortChecker = Callable[[str, int], PortState]


def bind_test(host: str, port: int) -> PortState:
    """Try to bind ``host:port`` (and release it at once). Read-only for the host."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except PermissionError:
            return "privileged"
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return "in use"
            raise
    return "free"


@dataclass(frozen=True)
class ReadinessReport:
    checks: tuple[Check, ...]
    recommendation: Recommendation
    distribution: dict[str, Any] | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def verdict(self) -> Verdict:
        statuses = {c.status for c in self.checks}
        if Status.FAIL in statuses:
            return Verdict.NOT_READY
        if Status.WARN in statuses:
            return Verdict.READY_WITH_WARNINGS
        return Verdict.READY

    @property
    def exit_code(self) -> ExitCode:
        return {
            Verdict.READY: ExitCode.OK,
            Verdict.READY_WITH_WARNINGS: ExitCode.DEGRADED,
            Verdict.NOT_READY: ExitCode.PRECHECK,
        }[self.verdict]

    def by_id(self, check_id: str) -> Check | None:
        return next((c for c in self.checks if c.id == check_id), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.verdict is not Verdict.NOT_READY,
            "verdict": self.verdict.value,
            "exit_code": int(self.exit_code),
            "distribution": self.distribution,
            "summary": self.summary,
            "checks": [to_jsonable(c) for c in self.checks],
            "recommendation": to_jsonable(self.recommendation),
        }


def _gib(value: int | None) -> str:
    return "unknown" if value is None else f"{value / GIB:.1f} GiB"


# -- individual checks ------------------------------------------------------------------------
def _distro(distro: Distribution | None) -> Check:
    title = "Distribution support tier"
    if distro is None:
        return Check(
            "distro.tier",
            title,
            Status.FAIL,
            "os-release(5) not found",
            "install a supported distribution (see supported-distributions.md)",
        )
    detail = f"{distro.pretty_name}: {distro.tier.value}"
    if distro.tier is Tier.TIER1:
        return Check("distro.tier", title, Status.PASS, detail)
    if distro.tier is Tier.TIER2:
        return Check(
            "distro.tier",
            title,
            Status.WARN,
            detail + " (best effort)",
            "Tier 1 (tested in CI): Ubuntu 24.04/26.04, Debian 13, RHEL/Rocky 9/10",
        )
    return Check(
        "distro.tier",
        title,
        Status.FAIL,
        detail + " (installation refused)",
        "Tier 3 is detection-only (--allow-unsupported to force); use a Tier 1/2 release",
    )


def _arch(inv: Inventory) -> Check:
    arch = inv.cpu.arch
    if arch in SUPPORTED_ARCHES:
        return Check("cpu.arch", "CPU architecture", Status.PASS, str(arch))
    return Check(
        "cpu.arch",
        "CPU architecture",
        Status.FAIL,
        f"{arch or 'unknown'}",
        "local-ai targets x86_64 and aarch64 only",
    )


def _isa(inv: Inventory) -> Check:
    cpu = inv.cpu
    title = "CPU instruction set"
    if cpu.arch == "aarch64":
        extras = [f for f in ("sve", "sve2", "i8mm", "bf16", "asimddp") if cpu.has(f)]
        if cpu.has("asimd"):
            return Check(
                "cpu.isa",
                title,
                Status.PASS,
                "NEON (asimd)" + (f" + {', '.join(extras)}" if extras else ""),
            )
        return Check(
            "cpu.isa",
            title,
            Status.WARN,
            "NEON (asimd) not reported",
            "llama.cpp CPU inference will be slow",
        )
    if not cpu.flags and "flags" in cpu.unknown:
        return Check(
            "cpu.isa",
            title,
            Status.WARN,
            "CPU flags unknown",
            "cannot confirm AVX2; check /proc/cpuinfo",
        )
    bonus = [
        f
        for f in (
            "avx512f",
            "avx512_vnni",
            "avx512_bf16",
            "amx_tile",
            "amx_bf16",
            "amx_int8",
            "avx_vnni",
        )
        if cpu.has(f)
    ]
    suffix = f" + {', '.join(bonus)}" if bonus else ""
    if cpu.has("avx2"):
        return Check("cpu.isa", title, Status.PASS, "AVX2" + suffix)
    if cpu.has("avx"):
        return Check(
            "cpu.isa",
            title,
            Status.WARN,
            "AVX without AVX2",
            "llama.cpp CPU inference will be markedly slower; prefer a GPU backend",
        )
    detail = "no AVX"
    if cpu.hypervisor:
        detail += " (the hypervisor may mask CPU flags: set the VM CPU model to 'host')"
    return Check(
        "cpu.isa",
        title,
        Status.WARN,
        detail,
        "AVX2 is the recommended minimum for llama.cpp CPU performance",
    )


def _ram(inv: Inventory) -> list[Check]:
    mem = inv.memory
    checks: list[Check] = []
    total = mem.effective_total_bytes
    limited = (
        mem.cgroup_memory_max_bytes is not None
        and mem.total_bytes is not None
        and mem.cgroup_memory_max_bytes < mem.total_bytes
    )
    detail = f"{_gib(total)}" + (" (cgroup memory.max limit)" if limited else "")
    title = "System memory"
    if total is None:
        checks.append(
            Check("memory.total", title, Status.WARN, "unknown", "cannot read /proc/meminfo")
        )
    elif total < RAM_FAIL_GIB * GIB:
        checks.append(
            Check(
                "memory.total",
                title,
                Status.FAIL,
                detail,
                f"at least {RAM_FAIL_GIB} GiB RAM required, {RAM_WARN_GIB} GiB recommended",
            )
        )
    elif total < RAM_WARN_GIB * GIB:
        checks.append(
            Check(
                "memory.total",
                title,
                Status.WARN,
                detail,
                f"{RAM_WARN_GIB} GiB or more recommended (7-8B models + OS)",
            )
        )
    else:
        checks.append(Check("memory.total", title, Status.PASS, detail))
    if mem.available_bytes is not None and mem.available_bytes < AVAILABLE_WARN_GIB * GIB:
        checks.append(
            Check(
                "memory.available",
                "Available memory",
                Status.WARN,
                _gib(mem.available_bytes),
                "free memory before loading models (stop other workloads)",
            )
        )
    psi = mem.pressure.get("memory")
    if psi is not None and psi.some_avg60 is not None and psi.some_avg60 >= MEMORY_PSI_WARN:
        checks.append(
            Check(
                "memory.pressure",
                "Memory pressure (PSI)",
                Status.WARN,
                f"some avg60={psi.some_avg60:.1f}%",
                "the host is already memory-starved",
            )
        )
    ue = re.search(r"uncorrected=(\d+)", mem.ecc or "")
    if ue and int(ue.group(1)) > 0:
        checks.append(
            Check(
                "memory.ecc",
                "Memory errors (EDAC)",
                Status.WARN,
                f"{ue.group(1)} uncorrected memory error(s) since boot",
                "check the kernel log (EDAC) and replace the faulty DIMM",
            )
        )
    if not mem.swap_total_bytes:
        checks.append(
            Check(
                "memory.swap",
                "Swap",
                Status.INFO,
                "no swap configured",
                "optional: a small swap lets the kernel evict cold pages before "
                "the OOM killer acts",
            )
        )
    else:
        checks.append(Check("memory.swap", "Swap", Status.PASS, _gib(mem.swap_total_bytes)))
    return checks


def _cgroup(inv: Inventory) -> Check:
    version = inv.memory.cgroup_version
    if version == "v2":
        return Check("cgroup.version", "cgroup v2", Status.PASS, "unified hierarchy")
    return Check(
        "cgroup.version",
        "cgroup v2",
        Status.WARN,
        version or "unknown",
        "service resource limits (MemoryMax=) need cgroup v2: boot with "
        "systemd.unified_cgroup_hierarchy=1",
    )


def _disk(inv: Inventory, settings: Settings) -> list[Check]:
    st = inv.storage
    minimum = settings.models.min_free_disk_gib
    free = st.model_store_free_bytes
    title = f"Free space for the model store ({st.model_store})"
    checks: list[Check] = []
    if free is None:
        checks.append(
            Check(
                "storage.free",
                title,
                Status.WARN,
                "unknown",
                st.unknown.get("model_store_free_bytes", "statvfs failed"),
            )
        )
    elif free < minimum * GIB:
        checks.append(
            Check(
                "storage.free",
                title,
                Status.FAIL,
                _gib(free),
                f"at least models.min_free_disk_gib={minimum:g} GiB required",
            )
        )
    elif free < 2 * minimum * GIB:
        checks.append(
            Check(
                "storage.free",
                title,
                Status.WARN,
                _gib(free),
                "room for only a few models; a 70B Q4 model alone is ~40 GiB",
            )
        )
    else:
        checks.append(Check("storage.free", title, Status.PASS, _gib(free)))
    mount = st.model_store_mount
    if mount is not None and mount.fstype in NETWORK_FS:
        checks.append(
            Check(
                "storage.media",
                "Model store medium",
                Status.WARN,
                f"network filesystem ({mount.fstype})",
                "model loading over the network is slow; prefer local NVMe",
            )
        )
    elif st.model_store_rotational:
        checks.append(
            Check(
                "storage.media",
                "Model store medium",
                Status.WARN,
                f"rotational disk ({st.model_store_device})",
                "model loading from HDD is slow; prefer SSD/NVMe",
            )
        )
    elif st.model_store_device:
        checks.append(
            Check(
                "storage.media",
                "Model store medium",
                Status.PASS,
                f"{st.model_store_device} (solid state)",
            )
        )
    failing = [b.name for b in st.block_devices if b.health == "failed"]
    if failing:
        checks.append(
            Check(
                "storage.health",
                "Disk health (SMART)",
                Status.FAIL,
                f"SMART reports failure on {', '.join(failing)}",
                "replace the disk before storing models on it",
            )
        )
    return checks


def _gpus(inv: Inventory) -> list[Check]:
    checks: list[Check] = []
    gpus = inv.gpus
    if not gpus:
        checks.append(
            Check(
                "gpu.present",
                "GPU",
                Status.INFO,
                "no GPU detected",
                "CPU-only inference (llama.cpp); a GPU raises throughput markedly",
            )
        )
        return checks
    checks.append(
        Check(
            "gpu.present",
            "GPU",
            Status.PASS,
            "; ".join(f"{g.model} [{g.pci_address or 'device nodes'}]" for g in gpus),
        )
    )
    for g in gpus:
        ref = g.pci_address or g.model
        support = assess_gpu(g.to_dict())
        if g.driver is None and g.pci_address:
            checks.append(
                Check(
                    f"gpu.driver.{ref}",
                    f"GPU driver ({g.model})",
                    Status.WARN,
                    "no kernel driver bound"
                    + (f"; {support.reason}" if support.status == "unsupported" else ""),
                    _driver_hint(support),
                )
            )
        elif g.driver in ("nouveau", "vfio-pci"):
            checks.append(
                Check(
                    f"gpu.driver.{ref}",
                    f"GPU driver ({g.model})",
                    Status.WARN,
                    f"bound to {g.driver}",
                    "install the NVIDIA open kernel modules and blacklist nouveau"
                    if g.driver == "nouveau"
                    else "device is reserved for VM passthrough",
                )
            )
        elif g.driver or not g.pci_address:
            version = f" {g.driver_version}" if g.driver_version else ""
            checks.append(
                Check(
                    f"gpu.driver.{ref}",
                    f"GPU driver ({g.model})",
                    Status.PASS,
                    f"{g.driver or 'device nodes'}{version}",
                )
            )
        if g.driver in ("nvidia", "amdgpu", "i915", "xe") or not g.pci_address:
            if not g.device_nodes:
                checks.append(
                    Check(
                        f"gpu.nodes.{ref}",
                        f"GPU device nodes ({g.model})",
                        Status.WARN,
                        "device nodes missing",
                        "load the driver (modprobe) or reboot after installing it",
                    )
                )
            elif g.device_nodes_accessible is False:
                checks.append(
                    Check(
                        f"gpu.nodes.{ref}",
                        f"GPU device nodes ({g.model})",
                        Status.WARN,
                        "not accessible to the current user",
                        "the service account must be in the 'render' (and "
                        "'video') group; the installer handles it",
                    )
                )
            else:
                checks.append(
                    Check(
                        f"gpu.nodes.{ref}",
                        f"GPU device nodes ({g.model})",
                        Status.PASS,
                        ", ".join(g.device_nodes),
                    )
                )
        if g.pcie is not None:
            checks.append(_pcie(g.model, ref, g.pcie))
        if g.vendor.startswith("NVIDIA") and g.driver != "nouveau":
            checks.extend(
                _nvidia(g.model, ref, g.compute_capability, g.driver_version, support=support)
            )
        if g.gfx_target is not None or (
            g.vendor.startswith(("AMD", "Advanced Micro")) and g.driver == "amdgpu"
        ):
            checks.append(_amd_gfx(g.model, ref, g.gfx_target))
    return checks


def _pcie(model: str, ref: str, link: PcieLink) -> Check:
    title = f"PCIe link ({model})"
    detail = (
        f"x{link.current_width or '?'} of x{link.max_width or '?'}, "
        f"{link.current_speed or '?'} of {link.max_speed or '?'}"
    )
    if link.width_degraded:
        return Check(
            f"pcie.{ref}",
            title,
            Status.WARN,
            detail + " (link width degraded)",
            "reseat the card in a full-width (x16) slot, check BIOS bifurcation and "
            "risers; laptops and some boards wire GPUs at reduced width by design. "
            "Matters mostly for model loading and multi-GPU traffic",
        )
    if link.speed_degraded:
        return Check(
            f"pcie.{ref}",
            title,
            Status.INFO,
            detail,
            "speed below the maximum is normal at idle (PCIe power management); "
            "re-check under load (nvidia-smi -q -d PCIE / lspci -vv)",
        )
    return Check(f"pcie.{ref}", title, Status.PASS, detail)


def _driver_hint(support: GpuAssessment) -> str:
    """Remediation of a GPU without a kernel driver (names the real install flags)."""
    if support.status == "unsupported":
        branch = support.legacy_branch
        legacy = (
            f"; for monitoring/Vulkan only: local-ai install --gpu-driver "
            f"nvidia-driver-{branch}-server"
            if branch in (390, 470)
            else ""
        )
        return "no driver needed for inference (it stays on CPU)" + legacy
    if support.vendor == "nvidia":
        return (
            "install the NVIDIA driver: local-ai install --gpu-driver auto (then reboot and "
            "run 'local-ai install' again to switch the runtimes to the GPU)"
        )
    return support.remediation or "check the in-kernel driver and its firmware"


def _nvidia(
    model: str,
    ref: str,
    cc: str | None,
    driver: str | None,
    *,
    support: GpuAssessment | None = None,
) -> list[Check]:
    checks: list[Check] = []
    title = f"NVIDIA compute capability ({model})"
    floor = ".".join(str(x) for x in CUDA13_MIN_COMPUTE_CAPABILITY)
    inferred = support.compute_capability if support is not None and cc is None else None
    if inferred is not None and support is not None:
        arch = support.architecture or "unknown architecture"
        major, _, minor = inferred.partition(".")
        value = (int(major), int(minor or 0))
        if value < INFERENCE_MIN_CC:
            remediation = _driver_hint(support)
        elif value < CUDA13_MIN_COMPUTE_CAPABILITY:
            remediation = (
                "pre-Turing: driver branch 580 with CUDA 12 / Ollama, or the Vulkan backend; "
                "local-ai install --gpu-driver auto"
            )
        else:
            remediation = "install the driver to confirm: local-ai install --gpu-driver auto"
        detail = f"{inferred} ({arch}, inferred from the PCI id, no driver)"
        if value < INFERENCE_MIN_CC:
            detail += (
                f": not supported by current CUDA runtimes (>= "
                f"{INFERENCE_MIN_CC[0]}.{INFERENCE_MIN_CC[1]} needed); inference stays on CPU"
            )
        checks.append(Check(f"nvidia.cc.{ref}", title, Status.WARN, detail, remediation))
    elif cc is None:
        checks.append(
            Check(
                f"nvidia.cc.{ref}",
                title,
                Status.WARN,
                "unknown",
                "install the driver (nvidia-smi/NVML) to confirm CUDA 13 support",
            )
        )
    else:
        major, _, minor = cc.partition(".")
        value = (int(major), int(minor or 0))
        if value < INFERENCE_MIN_CC:
            checks.append(
                Check(
                    f"nvidia.cc.{ref}",
                    title,
                    Status.WARN,
                    f"{cc}: not supported by current CUDA runtimes (>= "
                    f"{INFERENCE_MIN_CC[0]}.{INFERENCE_MIN_CC[1]} needed)",
                    "inference stays on CPU; the GPU is usable for monitoring/Vulkan only",
                )
            )
        elif value >= CUDA13_MIN_COMPUTE_CAPABILITY:
            checks.append(
                Check(
                    f"nvidia.cc.{ref}", title, Status.PASS, f"{cc} (>= {floor}: CUDA 13 supported)"
                )
            )
        else:
            checks.append(
                Check(
                    f"nvidia.cc.{ref}",
                    title,
                    Status.WARN,
                    f"{cc} (< {floor}: pre-Turing)",
                    "CUDA 13 dropped pre-Turing GPUs: pin driver branch 580 with "
                    "CUDA 12, or use the Vulkan backend",
                )
            )
    if driver:
        try:
            major_drv = int(driver.split(".")[0])
        except ValueError:
            return checks
        title = f"NVIDIA driver branch ({model})"
        if major_drv >= NVIDIA_CUDA13_MIN_DRIVER:
            checks.append(
                Check(f"nvidia.driver.{ref}", title, Status.PASS, f"{driver} (CUDA 13.x capable)")
            )
        elif major_drv >= NVIDIA_CUDA12_MIN_DRIVER:
            checks.append(
                Check(
                    f"nvidia.driver.{ref}",
                    title,
                    Status.WARN,
                    f"{driver} (CUDA 12.x only)",
                    f"upgrade to branch >= {NVIDIA_CUDA13_MIN_DRIVER} for CUDA 13",
                )
            )
        else:
            checks.append(
                Check(
                    f"nvidia.driver.{ref}",
                    title,
                    Status.FAIL,
                    f"{driver} (too old for CUDA 12/13)",
                    f"upgrade to branch >= {NVIDIA_CUDA13_MIN_DRIVER}",
                )
            )
    return checks


def _amd_gfx(model: str, ref: str, gfx: str | None) -> Check:
    title = f"AMD ROCm target ({model})"
    if gfx is None:
        return Check(
            f"amd.gfx.{ref}",
            title,
            Status.WARN,
            "gfx target unknown (unverified)",
            "install ROCm/amdgpu so /sys/class/kfd exposes the target, or use Vulkan",
        )
    if gfx in ROCM_SUPPORTED_GFX:
        return Check(f"amd.gfx.{ref}", title, Status.PASS, f"{gfx} (ROCm 10.2 support matrix)")
    return Check(
        f"amd.gfx.{ref}",
        title,
        Status.WARN,
        f"{gfx} (not in the ROCm 10.2 matrix)",
        "use the llama.cpp Vulkan backend (community ROCm builds are unsupported)",
    )


def _other_accelerators(inv: Inventory) -> list[Check]:
    checks: list[Check] = []
    for acc in inv.accelerators:
        if acc.kind in (AcceleratorKind.CPU, AcceleratorKind.GPU):
            continue
        status = Status.PASS if acc.usable_for_inference else Status.INFO
        detail = f"{acc.model}: {acc.notes[0] if acc.notes else ''}".rstrip(": ")
        checks.append(
            Check(
                f"{acc.kind.value}.{acc.pci_address or acc.model}",
                f"{acc.kind.value.upper()} ({acc.vendor})",
                status,
                detail,
            )
        )
    return checks


def _secure_boot(inv: Inventory) -> Check:
    sb = inv.software.secure_boot
    title = "Secure Boot"
    if sb != "enabled":
        return Check("secureboot", title, Status.INFO, sb or "unknown")
    modules = inv.software.kernel_modules
    needed: set[str] = set()
    if any(g.vendor.startswith("NVIDIA") for g in inv.gpus) and "nvidia" not in modules:
        needed.add("nvidia")
    if inv.of_kind(AcceleratorKind.TPU) and "apex" not in modules:
        needed.add("gasket/apex")
    if needed:
        return Check(
            "secureboot",
            title,
            Status.WARN,
            f"enabled; unsigned out-of-tree modules ({', '.join(sorted(needed))}) will be refused",
            "use signed/precompiled driver packages or enroll a MOK key before "
            "building DKMS modules",
        )
    return Check(
        "secureboot",
        title,
        Status.PASS,
        "enabled; required kernel modules are already loaded (signed)",
    )


def _software(inv: Inventory, settings: Settings) -> list[Check]:
    sw = inv.software
    checks: list[Check] = []
    major, minor = (int(x) for x in sw.python_version.split(".")[:2])
    checks.append(
        Check(
            "python",
            "Python",
            Status.PASS if (major, minor) >= (3, 11) else Status.FAIL,
            sw.python_version,
            None if (major, minor) >= (3, 11) else "Python >= 3.11 required",
        )
    )
    if sw.systemd:
        checks.append(Check("systemd", "systemd", Status.PASS, "running as init"))
    else:
        checks.append(
            Check(
                "systemd",
                "systemd",
                Status.FAIL,
                "not running as init",
                "services are managed as systemd units: a systemd host is required"
                + (" (containers: run local-ai on the host)" if inv.cpu.container else ""),
            )
        )
    needs_container = settings.runtimes.vllm.enabled or settings.runtimes.default == "vllm"
    if sw.container_engines:
        checks.append(
            Check(
                "container.engine",
                "Container engine",
                Status.PASS,
                ", ".join(sorted(sw.container_engines)),
            )
        )
    else:
        checks.append(
            Check(
                "container.engine",
                "Container engine",
                Status.WARN if needs_container else Status.INFO,
                "neither docker nor podman found",
                "install podman (or docker): the vLLM container method needs one",
            )
        )
    if sw.libc == "musl":
        checks.append(
            Check(
                "libc",
                "C library",
                Status.WARN,
                "musl",
                "CUDA, ROCm and vLLM are glibc-only: CPU or Vulkan backends only",
            )
        )
    else:
        checks.append(
            Check(
                "libc",
                "C library",
                Status.PASS if sw.libc else Status.INFO,
                f"{sw.libc or 'unknown'} {sw.libc_version or ''}".strip(),
            )
        )
    mac = []
    if sw.selinux and sw.selinux != "disabled":
        mac.append(f"SELinux {sw.selinux}")
    if sw.apparmor == "enabled":
        mac.append("AppArmor enabled")
    checks.append(
        Check(
            "mac",
            "Mandatory access control",
            Status.INFO,
            ", ".join(mac) or "none active",
            "the installer ships matching policies/labels for its services" if mac else None,
        )
    )
    if inv.cpu.hypervisor or inv.cpu.container:
        where = ", ".join(x for x in (inv.cpu.hypervisor, inv.cpu.container) if x)
        checks.append(
            Check(
                "virtualization",
                "Virtualization",
                Status.INFO,
                where,
                "GPU access needs PCI passthrough (VM) or device injection (container)",
            )
        )
    return checks


def _ports(settings: Settings, checker: PortChecker) -> list[Check]:
    wanted: dict[int, str] = {settings.server.api_port: "API front (server.api_port)"}
    if settings.monitoring.enabled:
        wanted.setdefault(settings.monitoring.agent_port, "metrics agent")
    runtimes = settings.runtimes
    for name, rt in (
        ("llama.cpp", runtimes.llama_cpp),
        ("vLLM", runtimes.vllm),
        ("Ollama", runtimes.ollama),
    ):
        if rt.enabled:
            wanted.setdefault(rt.port, name)
    checks: list[Check] = []
    for port, owner in sorted(wanted.items()):
        try:
            state = checker("127.0.0.1", port)
        except OSError as exc:
            state = f"unknown ({exc.strerror})"
        cid, title = f"port.{port}", f"Port {port} ({owner})"
        if state == "free":
            checks.append(Check(cid, title, Status.PASS, "free on 127.0.0.1"))
        elif state == "in use":
            checks.append(
                Check(
                    cid,
                    title,
                    Status.WARN,
                    "already in use on 127.0.0.1",
                    "fine if it is the local-ai service itself; otherwise change "
                    "the port in /etc/local-ai/config.yaml",
                )
            )
        else:
            checks.append(Check(cid, title, Status.INFO, state))
    return checks


def evaluate_readiness(
    inventory: Inventory,
    settings: Settings,
    distro: Distribution | None,
    *,
    port_checker: PortChecker | None = None,
) -> ReadinessReport:
    """Evaluate prerequisites and recommend a runtime. Pure except for the port bind test."""
    inv = inventory
    checks: list[Check] = [_distro(distro), _arch(inv), _isa(inv)]
    checks += _ram(inv)
    checks.append(_cgroup(inv))
    checks += _disk(inv, settings)
    checks += _gpus(inv)
    checks += _other_accelerators(inv)
    checks.append(_secure_boot(inv))
    checks += _software(inv, settings)
    checks += _ports(settings, port_checker or bind_test)
    rec = recommend(inv, settings)
    summary = {
        "cpu": f"{inv.cpu.model or 'unknown'} ({inv.cpu.physical_cores or '?'}C/"
        f"{inv.cpu.threads or '?'}T, {inv.cpu.arch or '?'})",
        "memory": _gib(inv.memory.effective_total_bytes),
        "accelerators": [
            f"{a.kind.value}: {a.model}"
            for a in inv.accelerators
            if a.kind is not AcceleratorKind.CPU
        ],
    }
    return ReadinessReport(
        checks=tuple(checks),
        recommendation=rec,
        distribution=None if distro is None else to_jsonable(distro),
        summary=summary,
    )
