"""Advice-only items: shown in ``local-ai tune plan``, never applied automatically.

They cover settings that are either already right by default, too workload-specific, or
too risky to automate (fstab, GPU power limits, SMT). Each says what to check and how.
"""

from __future__ import annotations

from typing import ClassVar

from local_ai_infra.core.context import AppContext
from local_ai_infra.tuning.base import (
    Applicability,
    Category,
    CurrentState,
    Impact,
    Optimization,
    Risk,
    register,
)
from local_ai_infra.tuning.facts import GIB, HostFacts


class Advice(Optimization):
    advisory = True
    requires_root = False
    reversibility = "n/a (advice only)"
    persistence = "none (operator decision)"
    lines: ClassVar[tuple[str, ...]] = ()

    def plan(self) -> list[str]:
        return list(self.lines)


@register
class TransparentHugePages(Advice):
    id = "memory.thp-mode"
    category = Category.MEMORY
    title = "Transparent Huge Pages: keep 'madvise' (or the distribution default)"
    rationale = (
        "None of llama.cpp, vLLM or Ollama documents a THP requirement. The kernel docs note "
        "that 'always' can waste memory (a touched byte may allocate a 2 MiB page) and that "
        "'madvise' lets applications opt in. local-ai therefore reports the mode only."
    )
    impact = Impact("none unless changed; 'always' may raise memory use", "RSS, TTFT")
    source = "kernel admin-guide/mm/transhuge (read 2026-12-15)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        mode = facts.state.thp_mode
        if mode is None:
            return Applicability(False, "THP mode not readable")
        return Applicability(True, f"current mode: {mode}")

    def plan(self) -> list[str]:
        mode = self.facts.state.thp_mode
        lines = [f"current: /sys/kernel/mm/transparent_hugepage/enabled = [{mode}]"]
        if mode == "always":
            lines.append(
                "consider 'madvise' if memory is tight (kernel docs: 'always' may "
                "allocate a full huge page for a touched byte); not changed"
            )
        else:
            lines.append("no change recommended")
        return lines


@register
class Overcommit(Advice):
    id = "memory.overcommit"
    category = Category.MEMORY
    title = "vm.overcommit_memory: keep the default heuristic (0)"
    rationale = (
        "Runtimes map multi-GiB model files and reserve large virtual ranges. Mode 2 "
        "('never overcommit') may refuse such allocations; mode 1 hides real exhaustion. "
        "local-ai never changes it."
    )
    impact = Impact("prevents allocation failures at model load", "model load success")
    source = "kernel vm sysctl docs, overcommit_memory modes 0/1/2 (read 2026-12-15)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        value = facts.state.sysctl.get("vm.overcommit_memory")
        if value is None:
            return Applicability(False, "vm.overcommit_memory not readable")
        if value == "0":
            return Applicability(False, "default heuristic (0): nothing to advise")
        return Applicability(True, f"vm.overcommit_memory = {value}")

    def plan(self) -> list[str]:
        value = self.facts.state.sysctl.get("vm.overcommit_memory")
        return [
            f"current vm.overcommit_memory = {value}: review why it differs from 0 "
            "(model loads may fail in mode 2); not changed"
        ]


@register
class SwapAdvice(Advice):
    id = "memory.swap-zram"
    category = Category.MEMORY
    title = "Swap / zram sizing advice"
    rationale = (
        "Swap does not make a model faster; it only avoids OOM kills of other processes. On "
        "small-RAM machines a compressed RAM swap (zram) is preferable to disk swap; model "
        "weights themselves should never live in swap."
    )
    impact = Impact("host stability under memory pressure", "OOM events")
    source = "operational advice (no automated change)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        mem = facts.effective_memory
        if mem is None or facts.swap_total is None:
            return Applicability(False, "RAM or swap size unknown")
        if mem < 16 * GIB or facts.swap_total == 0:
            return Applicability(
                True, f"RAM {mem / GIB:.1f} GiB, swap {facts.swap_total / GIB:.1f} GiB"
            )
        return Applicability(False, "RAM >= 16 GiB with swap: nothing to advise")

    def plan(self) -> list[str]:
        return [
            "keep a small swap or zram device for the OS (distribution tooling, e.g. "
            "zram-generator); size models to fit RAM/VRAM instead of relying on swap"
        ]


@register
class LowRamAdvice(Advice):
    id = "model.low-ram"
    category = Category.MODEL
    title = "Low-memory host: favor small models and 4-bit quantizations"
    rationale = (
        "Below 16 GiB of RAM and without a discrete GPU, only small models (a few billion "
        "parameters) at 4-bit quantization leave room for the OS and the KV cache."
    )
    impact = Impact("avoids swapping and OOM kills", "tokens/s, stability")
    source = "docs/research/models.md section 5 (memory formulas)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        mem = facts.effective_memory
        if mem is None:
            return Applicability(False, "RAM size unknown")
        if mem < 16 * GIB and not facts.discrete_gpus:
            return Applicability(True, f"{mem / GIB:.1f} GiB RAM, no discrete GPU")
        return Applicability(False, "enough memory or a discrete GPU")

    def plan(self) -> list[str]:
        return [
            "see 'local-ai tune runtime-profile' for per-model quantization and context "
            "caps computed for this host (estimates)"
        ]


@register
class FileDescriptors(Advice):
    id = "limits.nofile"
    category = Category.OS_KERNEL
    title = "File-descriptor limit of runtime units (LimitNOFILE=8192 kept)"
    rationale = (
        "Runtime units set LimitNOFILE=8192 as part of the DoS limits of ai-security.md "
        "section 7.5. Runtimes bind loopback only and sit behind the API front, so 8192 is "
        "ample; raising it would weaken a security limit for no inference gain."
    )
    impact = Impact("none", "n/a")
    source = "docs/research/ai-security.md section 7.5"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if not self.settings.runtimes.llama_cpp.enabled:
            return Applicability(False, "no local-ai managed runtime unit")
        return Applicability(True, "llama.cpp unit managed by local-ai")

    def plan(self) -> list[str]:
        return ["no change: LimitNOFILE=8192 in local-ai-llama.service is intentional"]


@register
class IrqBalance(Advice):
    id = "cpu.irqbalance"
    category = Category.CPU
    title = "IRQ balancing on multi-node hosts"
    rationale = (
        "On multi-NUMA hosts, keep the distribution's irqbalance service running so device "
        "interrupts (NVMe, NIC, GPU) are spread; do not pin IRQs manually unless measured."
    )
    impact = Impact("avoids one core saturated by interrupts", "tail latency")
    source = "operational advice (no automated change)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if (facts.numa_nodes or 1) < 2:
            return Applicability(False, "single NUMA node")
        return Applicability(True, f"{facts.numa_nodes} NUMA nodes")

    def plan(self) -> list[str]:
        return ["check: systemctl is-active irqbalance  (keep enabled; not changed)"]


@register
class SmtAdvice(Advice):
    id = "cpu.smt"
    category = Category.CPU
    title = "SMT (hyper-threading): leave enabled, use physical-core thread counts"
    rationale = (
        "Token generation on CPU is memory-bandwidth bound; llama.cpp threads are set to the "
        "number of physical cores by the runtime profile, so disabling SMT is unnecessary. "
        "SMT on/off is a firmware/security decision, never changed by local-ai."
    )
    impact = Impact("none (thread count handles it)", "tokens/s on CPU")
    source = "llama.cpp server README -t/--threads (read 2026-12-15)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if facts.threads and facts.physical_cores and facts.threads > facts.physical_cores:
            return Applicability(True, f"{facts.physical_cores} cores / {facts.threads} threads")
        return Applicability(False, "SMT not detected")

    def plan(self) -> list[str]:
        return [
            f"runtime profile uses --threads {self.facts.physical_cores} "
            "(physical cores); no change to SMT"
        ]


@register
class NvidiaPowerLimit(Advice):
    id = "gpu.power-limit"
    category = Category.GPU
    title = "NVIDIA power limit / application clocks (advice only)"
    base_risk = Risk.HIGH
    rationale = (
        "Raising power limits or locking clocks is hardware-specific and can exceed thermal "
        "or PSU margins; lowering them trades speed for efficiency. local-ai only shows how "
        "to inspect them."
    )
    impact = Impact("hardware-dependent", "tokens/s, power draw")
    source = "NVIDIA nvidia-smi documentation (no automated change)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if not facts.nvidia_gpus:
            return Applicability(False, "no NVIDIA GPU")
        return Applicability(True, f"{len(facts.nvidia_gpus)} NVIDIA GPU(s)")

    def plan(self) -> list[str]:
        return ["inspect: nvidia-smi -q -d POWER,CLOCK  (no automated change)"]


@register
class NvidiaEccMig(Advice):
    id = "gpu.ecc-mig-mps"
    category = Category.GPU
    title = "Datacenter NVIDIA GPUs: ECC state, MIG and MPS"
    rationale = (
        "ECC errors explain unstable results; MIG partitions a GPU into isolated instances "
        "(each sees a fraction of the memory) and MPS shares one GPU between processes. "
        "Both change what a runtime can allocate; they are capacity-planning decisions."
    )
    impact = Impact("isolation vs. per-model memory", "VRAM per runtime, concurrency")
    source = "docs/research/gpu-stacks.md section 1.4 (NVML exposes ECC and MIG state)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        dc = [g for g in facts.nvidia_gpus if g.segment == "datacenter"]
        if not dc:
            return Applicability(False, "no datacenter NVIDIA GPU")
        return Applicability(True, f"{len(dc)} datacenter GPU(s)")

    def plan(self) -> list[str]:
        return [
            "inspect: nvidia-smi -q -d ECC ; nvidia-smi -L (MIG instances)",
            "keep MIG disabled for single large models; consider it only for isolation",
        ]


@register
class PcieLink(Advice):
    id = "gpu.pcie-link"
    category = Category.GPU
    title = "GPU PCIe link width/speed check"
    rationale = (
        "A GPU in a slot wired with fewer lanes than it supports (or a riser running at a "
        "lower generation) slows model loading and multi-GPU transfers. Link speed may also "
        "drop at idle through power management, so re-check under load."
    )
    impact = Impact("detects degraded links", "model load time, multi-GPU throughput")
    source = "docs/research/gpu-stacks.md section 5 (current_link_speed/width in sysfs)"

    def _degraded(self) -> list[str]:
        out = []
        for addr, (cur_s, max_s, cur_w, max_w) in self.facts.state.pcie_links.items():
            if "Unknown" in (cur_s + max_s) or not cur_w.isdigit() or cur_w == "0":
                continue
            if cur_w != max_w or cur_s != max_s:
                out.append(f"{addr}: x{cur_w} {cur_s} (max x{max_w} {max_s})")
        return out

    def applies_when(self, facts: HostFacts) -> Applicability:
        if not facts.discrete_gpus:
            return Applicability(False, "no discrete GPU")
        if not facts.state.pcie_links:
            return Applicability(False, "PCIe link attributes not readable")
        degraded = self._degraded()
        if not degraded:
            return Applicability(False, "all GPU links at maximum width/speed")
        return Applicability(True, "; ".join(degraded))

    def plan(self) -> list[str]:
        return [
            f"link below maximum: {d} (re-check under load; check slot/riser)"
            for d in self._degraded()
        ]


@register
class AmdPowerProfile(Advice):
    id = "gpu.amd-power-profile"
    category = Category.GPU
    title = "AMD GPU power profile (advice only)"
    rationale = (
        "amdgpu exposes power profiles (compute, 3D...) through amd-smi/rocm-smi. Their "
        "effect on LLM inference is not documented by the runtimes, so local-ai does not "
        "change them (unverified)."
    )
    impact = Impact("unverified", "tokens/s")
    source = "docs/research/gpu-stacks.md section 2.4 (amd-smi); effect unverified"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if not [g for g in facts.gpus if g.vendor == "amd" and g.discrete]:
            return Applicability(False, "no discrete AMD GPU")
        return Applicability(True, "discrete AMD GPU present")

    def plan(self) -> list[str]:
        return ["inspect: amd-smi metric --power ; measure before/after any manual change"]


@register
class ModelStoreLocation(Advice):
    id = "storage.model-store"
    category = Category.STORAGE
    title = "Keep the model store on the fastest local NVMe"
    rationale = (
        "Model load time is dominated by sequential reads of multi-GiB files when the page "
        "cache is cold. Rotational or network storage makes (re)loads slow."
    )
    impact = Impact("faster cold loads and router model switches", "model load time")
    source = "operational advice; storage facts from the inventory"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if facts.model_store is None:
            return Applicability(False, "model store location unknown")
        fstype = facts.model_store_fstype or ""
        if fstype in ("nfs", "nfs4", "cifs", "smb3", "fuse.sshfs", "ceph", "glusterfs"):
            return Applicability(True, f"model store on network filesystem ({fstype})")
        device = facts.model_store_device or ""
        if device.startswith(("dm-", "md")):
            return Applicability(
                False,
                f"model store on {device} (device-mapper/RAID): underlying disks not resolved",
            )
        disk = facts.disk(facts.model_store_device)
        if disk is None:
            return Applicability(False, "model store device unknown (LVM/dm or not probed)")
        if disk.rotational:
            return Applicability(True, f"model store on rotational disk {disk.name}")
        if not disk.nvme and any(d.nvme for d in facts.disks):
            return Applicability(True, f"model store on {disk.name} while NVMe is present")
        return Applicability(False, f"model store on {disk.name} (fast local device)")

    def plan(self) -> list[str]:
        return [
            "move /var/lib/local-ai/models to a local NVMe filesystem (bind mount or "
            "dedicated mount); not changed automatically"
        ]


@register
class Noatime(Advice):
    id = "storage.noatime"
    category = Category.STORAGE
    title = "Mount the model store with noatime (advice only)"
    rationale = (
        "With relatime (the usual default) access-time writes are already rare; noatime "
        "removes them entirely. local-ai never edits /etc/fstab."
    )
    impact = Impact("marginal", "metadata writes")
    source = "mount(8) atime options; fstab is never edited by local-ai"

    def applies_when(self, facts: HostFacts) -> Applicability:
        opts = facts.model_store_mount_options
        if not opts:
            return Applicability(False, "mount options of the model store unknown")
        if "noatime" in opts:
            return Applicability(False, "already noatime")
        return Applicability(True, f"mount options: {','.join(opts)}")

    def plan(self) -> list[str]:
        return ["optionally add 'noatime' to the model store mount in /etc/fstab (manual)"]


@register
class ReadAhead(Advice):
    id = "storage.readahead"
    category = Category.STORAGE
    title = "Read-ahead for model loading"
    rationale = (
        "read_ahead_kb bounds the read-ahead of buffered sequential reads. tuned's "
        "throughput profiles raise it to 4096 KiB; on hosts without tuned, measure model "
        "load time before changing it (blockdev --setra, or a udev rule)."
    )
    impact = Impact("possibly faster cold loads on slow storage", "model load time")
    source = "sysfs-block ABI queue/read_ahead_kb; tuned throughput-performance readahead"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if not facts.disks:
            return Applicability(False, "block devices unknown")
        if facts.state.tuned_available:
            return Applicability(False, "tuned profile manages read-ahead")
        return Applicability(True, f"{len(facts.disks)} block device(s)")

    def plan(self) -> list[str]:
        return [
            "inspect: cat /sys/block/<disk>/queue/read_ahead_kb ; change only if model "
            "load time measurably improves"
        ]


@register
class PageCacheWarmup(Advice):
    id = "storage.page-cache-warmup"
    category = Category.STORAGE
    title = "Warm the page cache before first requests (optional command)"
    rationale = (
        "Reading a model file once sequentially puts it in the page cache, so the first "
        "load after boot reads from RAM. Useful when RAM exceeds the model size."
    )
    impact = Impact("faster first load after boot", "model load time, first TTFT")
    source = "operational advice; 'local-ai tune warmup' reads files sequentially"

    def applies_when(self, facts: HostFacts) -> Applicability:
        mem = facts.effective_memory
        if mem is None:
            return Applicability(False, "RAM size unknown")
        if mem < 16 * GIB:
            return Applicability(False, "little RAM: warming would evict other data")
        return Applicability(True, f"{mem / GIB:.0f} GiB RAM")

    def plan(self) -> list[str]:
        return ["run when needed: local-ai tune warmup [--path DIR]  (read-only)"]


@register
class ListenBacklog(Advice):
    id = "network.listen-backlog"
    category = Category.NETWORK
    title = "Listen backlog for the LAN-exposed API front"
    rationale = (
        "Only relevant when the API front is exposed on the LAN. net.core.somaxconn "
        "defaults to 4096 since Linux 5.4, which is ample for an inference API whose "
        "concurrency is bounded by the runtime's slots; no change unless it was lowered."
    )
    impact = Impact("avoids dropped connections under bursts", "connection errors")
    source = "kernel networking/ip-sysctl: somaxconn 'Defaults to 4096' (was 128 before 5.4)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if not self.settings.server.allow_lan:
            return Applicability(False, "API not exposed on the LAN")
        value = facts.state.sysctl.get("net.core.somaxconn")
        if value is None:
            return Applicability(False, "net.core.somaxconn not readable")
        return Applicability(True, f"net.core.somaxconn = {value}")

    def plan(self) -> list[str]:
        value = self.facts.state.sysctl.get("net.core.somaxconn") or "?"
        if value.isdigit() and int(value) < 4096:
            return [f"net.core.somaxconn = {value} (< kernel default 4096): check who lowered it"]
        return [f"net.core.somaxconn = {value}: no change needed"]


@register
class NumaRuntime(Advice):
    id = "cpu.numa-runtime"
    category = Category.CPU
    title = "NUMA-aware llama.cpp threading (runtime profile)"
    rationale = (
        "On multi-node hosts the runtime profile passes '--numa distribute' (spread threads "
        "across nodes) unless cpu.numa-pin is applied, in which case '--numa numactl' and "
        "one thread per core of the pinned node are used."
    )
    impact = Impact("better memory locality for CPU inference", "tokens/s on CPU")
    source = "llama.cpp server README --numa (read 2026-12-15)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if (facts.numa_nodes or 1) < 2:
            return Applicability(False, "single NUMA node")
        return Applicability(True, f"{facts.numa_nodes} NUMA nodes")

    def plan(self) -> list[str]:
        return ["see: local-ai tune runtime-profile --runtime llama.cpp"]

    def current_state(self, ctx: AppContext) -> CurrentState:
        return CurrentState(None, "applied through the runtime profile")
