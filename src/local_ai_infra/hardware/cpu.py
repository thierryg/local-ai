"""CPU probe: architecture, topology, instruction sets, NUMA, caches, virtualization.

Sources: ``/proc/cpuinfo``, ``/sys/devices/system/cpu``, ``/sys/devices/system/node``,
``/proc/sys/kernel/arch``, ``/sys/hypervisor``, container marker files and, when installed,
``systemd-detect-virt``.
"""

from __future__ import annotations

import platform
import re

from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import CacheInfo, CpuInfo

CPU_SYS = "/sys/devices/system/cpu"
NODE_SYS = "/sys/devices/system/node"

X86_FLAGS = frozenset(
    {
        "sse4_2",
        "fma",
        "f16c",
        "avx",
        "avx2",
        "avx_vnni",
        "avx512f",
        "avx512bw",
        "avx512vl",
        "avx512_vnni",
        "avx512_bf16",
        "avx512_fp16",
        "amx_tile",
        "amx_bf16",
        "amx_int8",
        "hypervisor",
    }
)
ARM_FLAGS = frozenset({"asimd", "asimddp", "fphp", "asimdhp", "sve", "sve2", "i8mm", "bf16", "sme"})
INTERESTING_FLAGS = X86_FLAGS | ARM_FLAGS

# "CPU implementer" codes (Linux arch/arm64/include/asm/cputype.h, ARM_CPU_IMP_*).
ARM_IMPLEMENTERS = {
    0x41: "ARM",
    0x42: "Broadcom",
    0x43: "Cavium",
    0x46: "Fujitsu",
    0x48: "HiSilicon",
    0x4E: "NVIDIA",
    0x50: "APM",
    0x51: "Qualcomm",
    0x61: "Apple",
    0xC0: "Ampere",
}


def _cpuinfo_blocks(text: str) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        key, found, value = line.partition(":")
        if found:
            current.setdefault(key.strip(), value.strip())
    if current:
        blocks.append(current)
    return blocks


def _parse_cpulist(text: str | None) -> list[int]:
    cpus: list[int] = []
    for raw in (text or "").split(","):
        part = raw.strip()
        if not part:
            continue
        lo, _, hi = part.partition("-")
        try:
            cpus.extend(range(int(lo), int(hi or lo) + 1))
        except ValueError:
            continue
    return cpus


def _arch(env: ProbeEnv, blocks: list[dict[str, str]]) -> str | None:
    arch = env.read_str("/proc/sys/kernel/arch")
    if arch:
        return arch
    first = blocks[0] if blocks else {}
    if "flags" in first:
        return "x86_64" if " lm " in f" {first['flags']} " else "i686"
    if first.get("CPU architecture") == "8":
        return "aarch64"
    if env.live:
        return platform.machine() or None
    return None


def _topology(env: ProbeEnv, unknown: dict[str, str]) -> tuple[int | None, int | None, int | None]:
    """(sockets, physical cores, threads) from sysfs topology."""
    online = _parse_cpulist(env.read_str(f"{CPU_SYS}/online"))
    if not online:
        online = [int(n[3:]) for n in env.listdir(CPU_SYS) if re.fullmatch(r"cpu\d+", n)]
    if not online:
        unknown["topology"] = f"{CPU_SYS} not readable"
        return None, None, None
    packages: set[int] = set()
    cores: set[tuple[int, int]] = set()
    for cpu in online:
        topo = f"{CPU_SYS}/cpu{cpu}/topology"
        pkg = env.read_int(f"{topo}/physical_package_id")
        core = env.read_int(f"{topo}/core_id")
        if pkg is None or core is None:
            continue
        packages.add(pkg)
        cores.add((pkg, core))
    if not cores:
        unknown["physical_cores"] = "topology/core_id not exposed"
        return None, None, len(online)
    return len(packages), len(cores), len(online)


def _caches(env: ProbeEnv) -> tuple[CacheInfo, ...]:
    base = f"{CPU_SYS}/cpu0/cache"
    caches: list[CacheInfo] = []
    for index in env.listdir(base):
        if not index.startswith("index"):
            continue
        level = env.read_int(f"{base}/{index}/level")
        ctype = env.read_str(f"{base}/{index}/type")
        size = env.read_str(f"{base}/{index}/size")
        if level is None or ctype is None or size is None:
            continue
        caches.append(CacheInfo(level, ctype, size))
    return tuple(sorted(caches, key=lambda c: (c.level, c.type)))


def _max_freq(env: ProbeEnv, block: dict[str, str]) -> float | None:
    khz = env.read_int(f"{CPU_SYS}/cpu0/cpufreq/cpuinfo_max_freq")
    if khz:
        return round(khz / 1000.0, 1)
    try:
        return round(float(block["cpu MHz"]), 1)
    except (KeyError, ValueError):
        return None


def _virtualization(env: ProbeEnv, flags: set[str]) -> tuple[str | None, str | None]:
    """(hypervisor, container); ``None`` means bare metal / not containerized."""
    hypervisor: str | None = None
    container: str | None = None
    if env.has_program("systemd-detect-virt"):
        vm = env.run(["systemd-detect-virt", "--vm"])
        if vm is not None and vm.ok and vm.stdout.strip() not in ("", "none"):
            hypervisor = vm.stdout.strip()
        ct = env.run(["systemd-detect-virt", "--container"])
        if ct is not None and ct.ok and ct.stdout.strip() not in ("", "none"):
            container = ct.stdout.strip()
    if hypervisor is None:
        hv_type = env.read_str("/sys/hypervisor/type")
        if hv_type:
            hypervisor = hv_type
        elif "hypervisor" in flags:
            hypervisor = "unknown hypervisor (cpuid hypervisor flag set)"
    if container is None:
        if env.exists("/.dockerenv"):
            container = "docker"
        elif env.exists("/run/.containerenv"):
            container = "podman"
        else:
            marker = env.read_str("/run/systemd/container")
            if marker:
                container = marker
    return hypervisor, container


def probe_cpu(env: ProbeEnv) -> CpuInfo:
    unknown: dict[str, str] = {}
    text = env.read("/proc/cpuinfo")
    blocks = _cpuinfo_blocks(text) if text else []
    if not blocks:
        unknown["cpuinfo"] = "/proc/cpuinfo not readable"
    first = blocks[0] if blocks else {}
    arch = _arch(env, blocks)
    if arch is None:
        unknown["arch"] = "neither /proc/sys/kernel/arch nor /proc/cpuinfo identify it"

    raw_flags = set((first.get("flags") or first.get("Features") or "").split())
    flags = raw_flags & INTERESTING_FLAGS
    if not raw_flags:
        unknown["flags"] = "no flags/Features line in /proc/cpuinfo"

    vendor = first.get("vendor_id")
    if vendor is None and "CPU implementer" in first:
        try:
            code = int(first["CPU implementer"], 16)
        except ValueError:
            code = -1
        vendor = ARM_IMPLEMENTERS.get(code, f"implementer {first['CPU implementer']}")
    if vendor is None:
        unknown["vendor"] = "not reported by /proc/cpuinfo"

    model = first.get("model name")
    if model is None:
        dt_model = env.read_str("/sys/firmware/devicetree/base/model")
        if dt_model:
            model = dt_model.rstrip("\x00")
        elif "CPU part" in first:
            model = f"part {first['CPU part']}"
        else:
            unknown["model"] = "not reported by /proc/cpuinfo"

    sockets, cores, threads = _topology(env, unknown)
    if threads is None and blocks:
        threads = len(blocks)

    freq = _max_freq(env, first)
    if freq is None:
        unknown["max_freq_mhz"] = "cpufreq not exposed (virtual machine or container?)"

    nodes = [n for n in env.listdir(NODE_SYS) if re.fullmatch(r"node\d+", n)]
    numa = len(nodes) or None
    if numa is None:
        unknown["numa_nodes"] = f"{NODE_SYS} not present (kernel without NUMA?)"

    caches = _caches(env)
    if not caches:
        unknown["caches"] = f"{CPU_SYS}/cpu0/cache not exposed"

    hypervisor, container = _virtualization(env, raw_flags)
    return CpuInfo(
        arch=arch,
        vendor=vendor,
        model=model,
        sockets=sockets,
        physical_cores=cores,
        threads=threads,
        max_freq_mhz=freq,
        flags=frozenset(flags),
        numa_nodes=numa,
        caches=caches,
        hypervisor=hypervisor,
        container=container,
        unknown=unknown,
    )
