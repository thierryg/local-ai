"""Host optimizations that change the system (all through the transaction, all reversible).

Sources were read on 2026-12-15; each class carries its own ``source``:

* Kernel sysctl ``vm`` docs: https://docs.kernel.org/admin-guide/sysctl/vm.html
* cpufreq: https://docs.kernel.org/admin-guide/pm/cpufreq.html,
  intel_pstate: https://docs.kernel.org/admin-guide/pm/intel_pstate.html
* tuned profiles: https://github.com/redhat-performance/tuned/tree/master/profiles
* systemd.exec(5): https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html
* udev(7): https://www.freedesktop.org/software/systemd/man/latest/udev.html
* sysfs-block ABI: Documentation/ABI/stable/sysfs-block (torvalds/linux master)
* NVIDIA persistence daemon: https://docs.nvidia.com/deploy/driver-persistence/persistence-daemon.html
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import ClassVar

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.tuning.base import (
    Applicability,
    BlockFile,
    Category,
    CurrentState,
    Impact,
    Optimization,
    Risk,
    read_host,
    register,
    sysctl_file,
    udev_rules_file,
    unit_dropin,
)
from local_ai_infra.tuning.facts import GIB, LLAMA_UNIT, HostFacts

# -- helpers -----------------------------------------------------------------------------------


def _systemd_ready(facts: HostFacts) -> Applicability | None:
    if facts.is_container:
        return Applicability(
            False,
            f"running inside a container ({facts.container}): "
            "host tuning belongs to the container host",
        )
    if facts.systemd is False or (facts.systemd is None and not facts.state.systemctl):
        return Applicability(False, "systemd not available (persistence needs systemd units)")
    return None


def _reload_sentinel(ctx: AppContext, tx: Transaction, restart: str | None = None) -> None:
    """Register (first) an undo that reloads systemd after our files were restored."""

    def undo() -> None:
        ctx.cmd.run(["systemctl", "daemon-reload"])
        if restart:
            ctx.cmd.run(["systemctl", "try-restart", restart], check=False)

    tx.on_rollback("reload systemd units" + (f" and restart {restart}" if restart else ""), undo)


def _try_restart_if_loaded(ctx: AppContext, tx: Transaction, unit: str) -> None:
    """``systemctl try-restart`` restarts a running unit, but fails (exit 5) when the unit does
    not exist yet: on a first install the optimizations are applied before the runtime unit
    is written, and the new drop-in is read when that unit first starts."""
    shown = ctx.cmd.run(
        ["systemctl", "show", "-p", "LoadState", "--value", unit], mutating=False, check=False
    )
    if shown.dry_run or shown.stdout.strip() == "loaded":
        tx.run(["systemctl", "try-restart", unit])
    else:
        ctx.console.info(f"{unit} not installed yet: the drop-in applies when it first starts")


def _sysfs_write_sentinel(ctx: AppContext, tx: Transaction, path: str, value: str) -> None:
    def undo() -> None:
        ctx.cmd.run(["tee", path], stdin=value + "\n")

    tx.on_rollback(f"restore {path} = {value}", undo)


# -- sysctl ------------------------------------------------------------------------------------


class SysctlOptimization(Optimization):
    """Set one sysctl persistently (``/etc/sysctl.d/90-local-ai.conf``) and live."""

    key: ClassVar[str]
    value: ClassVar[str]
    persistence = "/etc/sysctl.d/90-local-ai.conf (own block)"

    def _file(self, ctx: AppContext) -> BlockFile:
        return sysctl_file(ctx)

    def _line(self) -> str:
        return f"{self.key} = {self.value}"

    def plan(self) -> list[str]:
        return [
            f"write block '{self.id}' in /etc/sysctl.d/90-local-ai.conf: {self._line()}",
            f"run: sysctl -w {self.key}={self.value}  (undo: sysctl -w {self.key}=<previous>)",
        ]

    def _live(self, ctx: AppContext) -> str | None:
        return read_host(ctx, "/proc/sys/" + self.key.replace(".", "/"))

    def current_state(self, ctx: AppContext) -> CurrentState:
        live = self._live(ctx)
        persisted = self._file(ctx).has_block(self.id, [self._line()])
        if live is None:
            return CurrentState(None, f"{self.key} not readable")
        if live == self.value and persisted:
            return CurrentState(True, f"{self.key} = {live} (persisted)")
        if live == self.value:
            return CurrentState(False, f"{self.key} = {live} live but not persisted by local-ai")
        return CurrentState(False, f"{self.key} = {live} (target {self.value})")

    def apply(self, ctx: AppContext, tx: Transaction) -> Mapping[str, str]:
        previous = self._live(ctx)
        self._file(ctx).upsert(tx, self.id, [self._line()])
        undo = ["sysctl", "-w", f"{self.key}={previous}"] if previous is not None else None
        tx.run(["sysctl", "-w", f"{self.key}={self.value}"], undo=undo)
        return {self.key: previous} if previous is not None else {}

    def revert(self, ctx: AppContext, tx: Transaction, previous: Mapping[str, str]) -> None:
        self._file(ctx).drop(tx, self.id)
        old = previous.get(self.key)
        if old is not None and re.fullmatch(r"[0-9]+", old):
            tx.run(
                ["sysctl", "-w", f"{self.key}={old}"],
                undo=["sysctl", "-w", f"{self.key}={self.value}"],
            )


@register
class Swappiness(SysctlOptimization):
    id = "memory.swappiness"
    category = Category.MEMORY
    title = "Prefer keeping model and KV pages in RAM (vm.swappiness=10)"
    rationale = (
        "Inference hosts keep large resident working sets (weights mapped from the model "
        "store, KV cache, compute buffers). A lower swappiness makes the kernel reclaim page "
        "cache before swapping anonymous memory out, which avoids latency spikes when a "
        "swapped-out buffer is touched again. 10 is the value used by tuned's "
        "throughput-performance and accelerator-performance profiles."
    )
    impact = Impact(
        "fewer swap-ins under memory pressure; no effect when RAM is ample",
        "tail latency (TTFT p95/p99), major page faults",
    )
    base_risk = Risk.LOW
    source = (
        "kernel vm sysctl docs (range 0-200, default 60) + tuned profiles "
        "throughput-performance/accelerator-performance set vm.swappiness=10 (read 2026-12-15)"
    )
    key = "vm.swappiness"
    value = "10"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if facts.is_container:
            return Applicability(False, "inside a container: vm.* sysctls are host-wide")
        if facts.swap_total is None:
            return Applicability(False, "swap size unknown (memory section missing)")
        if facts.swap_total == 0:
            return Applicability(False, "no swap configured: swappiness has no effect")
        current = facts.state.sysctl.get(self.key)
        if current is not None and current.isdigit() and int(current) < int(self.value):
            return Applicability(
                False, f"{self.key} is {current} (< {self.value}): lowered deliberately, kept"
            )
        return Applicability(
            True,
            f"swap present ({facts.swap_total / GIB:.1f} GiB), {self.key}={current or 'unknown'}",
        )


# -- systemd drop-ins for the llama.cpp unit -------------------------------------------------


class LlamaDropInOptimization(Optimization):
    """Directives added to ``local-ai-llama.service.d/90-tuning.conf`` (own block)."""

    persistence = f"/etc/systemd/system/{LLAMA_UNIT}.d/90-tuning.conf (own block)"

    def directives(self) -> list[str]:
        raise NotImplementedError

    def _file(self, ctx: AppContext) -> BlockFile:
        return unit_dropin(ctx, LLAMA_UNIT)

    def _base_applicability(self, facts: HostFacts) -> Applicability | None:
        blocked = _systemd_ready(facts)
        if blocked:
            return blocked
        if not self.settings.runtimes.llama_cpp.enabled:
            return Applicability(False, "llama.cpp runtime not enabled in the configuration")
        return None

    def plan(self) -> list[str]:
        return [
            f"write block '{self.id}' in {self.persistence.split(' ')[0]}: "
            + "; ".join(self.directives()),
            "run: systemctl daemon-reload",
            f"run: systemctl try-restart {LLAMA_UNIT}  (restarts the runtime if running)",
        ]

    def current_state(self, ctx: AppContext) -> CurrentState:
        if self._file(ctx).has_block(self.id, self.directives()):
            return CurrentState(True, "drop-in present: " + "; ".join(self.directives()))
        return CurrentState(False, "drop-in block absent")

    def apply(self, ctx: AppContext, tx: Transaction) -> Mapping[str, str]:
        _reload_sentinel(ctx, tx, LLAMA_UNIT)
        if self._file(ctx).upsert(tx, self.id, self.directives()):
            tx.run(["systemctl", "daemon-reload"])
            _try_restart_if_loaded(ctx, tx, LLAMA_UNIT)
        return {}

    def revert(self, ctx: AppContext, tx: Transaction, previous: Mapping[str, str]) -> None:
        _reload_sentinel(ctx, tx, LLAMA_UNIT)
        if self._file(ctx).drop(tx, self.id):
            tx.run(["systemctl", "daemon-reload"])
            _try_restart_if_loaded(ctx, tx, LLAMA_UNIT)


@register
class MemlockLlama(LlamaDropInOptimization):
    id = "memory.memlock-llama"
    category = Category.MEMORY
    title = "Allow llama.cpp to lock model weights in RAM (LimitMEMLOCK=infinity)"
    rationale = (
        "llama-server can keep the model resident with '--load-mode mlock' (or 'mmap+mlock') "
        "so weights are never paged out or compressed. Locking needs a sufficient "
        "RLIMIT_MEMLOCK for the unprivileged service account; raising the limit in a drop-in "
        "is the only change (no capability is added, the unit's MemoryMax/cgroup limits "
        "still apply). The runtime profile adds the load mode when this is applied and the "
        "model weights fit in RAM with headroom."
    )
    impact = Impact(
        "stable latency on CPU/partial-offload hosts under memory pressure; "
        "locked RAM is unavailable to other processes",
        "tail latency, major page faults, model (re)load time",
    )
    base_risk = Risk.MEDIUM
    source = (
        "systemd.exec(5) LimitMEMLOCK= (ulimit -l, 'infinity' = no limit); llama.cpp "
        "tools/server/README.md --load-mode {auto,none,mmap,mlock,mmap+mlock,dio} "
        "(read 2026-12-15)"
    )

    def directives(self) -> list[str]:
        return ["LimitMEMLOCK=infinity"]

    def applies_when(self, facts: HostFacts) -> Applicability:
        blocked = self._base_applicability(facts)
        if blocked:
            return blocked
        mem = facts.effective_memory
        if mem is None:
            return Applicability(False, "RAM size unknown: cannot judge whether locking is safe")
        if mem < 16 * GIB:
            return Applicability(
                False,
                f"only {mem / GIB:.1f} GiB RAM: locking weights would starve the rest of the host",
            )
        if (
            facts.discrete_gpus
            and not facts.state.numa_pinned_node
            and all((g.memory_bytes or 0) >= 16 * GIB for g in facts.discrete_gpus)
        ):
            return Applicability(
                False,
                "models are expected to be fully offloaded to GPU "
                "memory: locking host RAM brings no benefit",
            )
        return Applicability(True, f"{mem / GIB:.0f} GiB RAM, llama.cpp may run (partly) on CPU")


@register
class NumaPin(LlamaDropInOptimization):
    id = "cpu.numa-pin"
    category = Category.CPU
    title = "Bind llama.cpp to one NUMA node (CPUAffinity + NUMAPolicy=bind)"
    rationale = (
        "On multi-socket / multi-node hosts, threads reading weights from a remote node's "
        "memory pay cross-node latency and bandwidth. Binding the runtime's CPUs and memory "
        "to one node keeps accesses local; the runtime profile then switches llama.cpp to "
        "'--numa numactl' with one thread per physical core of that node. Trade-off: only "
        "that node's cores and RAM are used, so it fits models that fit in one node's RAM."
    )
    impact = Impact(
        "local memory accesses for CPU inference; fewer usable cores",
        "tokens/s (generation), prompt processing speed",
    )
    base_risk = Risk.MEDIUM
    source = (
        "systemd.exec(5) CPUAffinity=, NUMAPolicy=bind, NUMAMask=; llama.cpp server README "
        "--numa {distribute,isolate,numactl} (read 2026-12-15)"
    )
    node: ClassVar[int] = 0

    def directives(self) -> list[str]:
        cpus = self.facts.state.numa_cpulists.get(self.node)
        lines = [f"CPUAffinity={cpus}"] if cpus else []
        return [*lines, "NUMAPolicy=bind", f"NUMAMask={self.node}"]

    def applies_when(self, facts: HostFacts) -> Applicability:
        blocked = self._base_applicability(facts)
        if blocked:
            return blocked
        if facts.numa_nodes is None:
            return Applicability(False, "NUMA topology unknown")
        if facts.numa_nodes < 2:
            return Applicability(False, "single NUMA node: nothing to pin")
        if self.node not in facts.state.numa_cpulists:
            return Applicability(False, f"cpulist of NUMA node {self.node} not readable")
        return Applicability(True, f"{facts.numa_nodes} NUMA nodes")


# -- CPU frequency -----------------------------------------------------------------------------


def _laptop_risk(facts: HostFacts, base: Risk) -> Risk:
    return Risk.MEDIUM if facts.state.battery and base is Risk.LOW else base


@register
class TunedProfile(Optimization):
    id = "cpu.tuned-profile"
    category = Category.CPU
    title = "Activate the tuned performance profile"
    rationale = (
        "tuned is the supported way to tune RHEL-family hosts (and is available elsewhere). "
        "'accelerator-performance' (GPU/NPU hosts) and 'throughput-performance' (CPU hosts) "
        "select the performance governor/energy bias, raise readahead and lower swappiness; "
        "accelerator-performance additionally disables high-latency CPU idle states."
    )
    impact = Impact(
        "higher sustained CPU clocks and lower wake-up latency; more power use",
        "tokens/s on CPU, prompt processing, TTFT",
    )
    base_risk = Risk.LOW
    persistence = "tuned active profile (managed by tuned-adm; no file edited by local-ai)"
    source = (
        "tuned profiles/accelerator-performance and throughput-performance tuned.conf "
        "(redhat-performance/tuned master, read 2026-12-15)"
    )

    @property
    def target(self) -> str:
        return (
            "accelerator-performance"
            if self.facts.usable_gpus or self.facts.npus
            else "throughput-performance"
        )

    @property
    def risk(self) -> Risk:
        return _laptop_risk(self.facts, self.base_risk)

    def applies_when(self, facts: HostFacts) -> Applicability:
        if facts.is_container:
            return Applicability(False, "inside a container")
        if not facts.state.tuned_available:
            return Applicability(
                False, "tuned not installed (cpu.governor-performance is used instead)"
            )
        if facts.is_virtual:
            return Applicability(
                False,
                "virtual machine: keep tuned's virtual-guest profile; "
                "CPU frequency is controlled by the hypervisor",
            )
        if facts.state.tuned_profile is None:
            return Applicability(False, "active tuned profile unknown (needed for revert)")
        return Applicability(True, f"tuned active profile is {facts.state.tuned_profile}")

    def plan(self) -> list[str]:
        prev = self.facts.state.tuned_profile or "<previous>"
        return [f"run: tuned-adm profile {self.target}  (undo: tuned-adm profile {prev})"]

    def current_state(self, ctx: AppContext) -> CurrentState:
        if ctx.cmd.which("tuned-adm") is None:
            return CurrentState(None, "tuned-adm not installed")
        try:
            result = ctx.cmd.run(["tuned-adm", "active"], mutating=False, check=False)
        except CommandError as exc:
            return CurrentState(None, exc.message)
        match = re.search(r"Current active profile:\s*(\S+)", result.stdout)
        active = match.group(1) if match else None
        return CurrentState(active == self.target, f"active tuned profile: {active or '?'}")

    def apply(self, ctx: AppContext, tx: Transaction) -> Mapping[str, str]:
        prev = self.facts.state.tuned_profile
        undo = ["tuned-adm", "profile", prev] if prev else None
        tx.run(["tuned-adm", "profile", self.target], undo=undo)
        return {"tuned_profile": prev} if prev else {}

    def revert(self, ctx: AppContext, tx: Transaction, previous: Mapping[str, str]) -> None:
        prev = previous.get("tuned_profile")
        if prev and re.fullmatch(r"[A-Za-z0-9_.-]+", prev):
            tx.run(["tuned-adm", "profile", prev], undo=["tuned-adm", "profile", self.target])


GOVERNOR_UNIT = "local-ai-cpu-performance.service"


@register
class GovernorPerformance(Optimization):
    id = "cpu.governor-performance"
    category = Category.CPU
    title = "Use the 'performance' cpufreq governor (cpupower, oneshot unit)"
    rationale = (
        "The performance governor requests the highest frequency within scaling_max_freq. "
        "With intel_pstate in active mode with HWP, it also forces the energy-performance "
        "preference to 0, so no separate EPP write is needed. Applied by a oneshot unit "
        "named by local-ai (cpupower frequency-set) because sysfs values do not persist."
    )
    impact = Impact(
        "higher sustained CPU clocks; more power and heat",
        "tokens/s on CPU, prompt processing, TTFT",
    )
    base_risk = Risk.LOW
    persistence = f"/etc/systemd/system/{GOVERNOR_UNIT} (enabled)"
    source = (
        "kernel cpufreq docs (performance governor, policyX/scaling_governor) and "
        "intel_pstate docs (HWP + performance forces EPP 0), read 2026-12-15"
    )

    @property
    def risk(self) -> Risk:
        return _laptop_risk(self.facts, self.base_risk)

    def applies_when(self, facts: HostFacts) -> Applicability:
        blocked = _systemd_ready(facts)
        if blocked:
            return blocked
        if facts.state.tuned_available:
            return Applicability(
                False,
                "tuned installed: cpu.tuned-profile manages the "
                "governor (two managers would fight)",
            )
        if not facts.state.governors:
            return Applicability(False, "cpufreq not exposed (virtual machine or fixed clock)")
        if "performance" not in facts.state.available_governors:
            return Applicability(False, "the 'performance' governor is not available")
        if not facts.state.cpupower_available:
            return Applicability(
                False, "cpupower not installed (package linux-tools/kernel-tools/cpupower)"
            )
        return Applicability(True, f"current governor: {facts.state.governors[0]}")

    def _unit_text(self, cpupower: str) -> str:
        return (
            "# Managed by local-ai (local-ai tune). Remove with: local-ai tune revert\n"
            "[Unit]\n"
            "Description=local-ai: cpufreq governor 'performance'\n"
            "Documentation=https://docs.kernel.org/admin-guide/pm/cpufreq.html\n"
            "ConditionPathExists=/sys/devices/system/cpu/cpufreq\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            "RemainAfterExit=yes\n"
            f"ExecStart={cpupower} frequency-set -g performance\n\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n"
        )

    def plan(self) -> list[str]:
        prev = self.facts.state.governors[0] if self.facts.state.governors else "<previous>"
        return [
            f"write /etc/systemd/system/{GOVERNOR_UNIT} "
            "(oneshot: cpupower frequency-set -g performance)",
            "run: systemctl daemon-reload",
            f"run: systemctl enable --now {GOVERNOR_UNIT}  (undo: disable --now + "
            f"cpupower frequency-set -g {prev})",
        ]

    def current_state(self, ctx: AppContext) -> CurrentState:
        unit = ctx.paths.systemd_units / GOVERNOR_UNIT
        govs = [
            read_host(ctx, f"/sys/devices/system/cpu/cpufreq/{p.name}/scaling_governor")
            for p in sorted(ctx.paths.host("/sys/devices/system/cpu/cpufreq").glob("policy*"))
        ]
        live = bool(govs) and all(g == "performance" for g in govs)
        detail = f"governors: {', '.join(sorted({g or '?' for g in govs})) or 'n/a'}"
        if live and unit.exists():
            return CurrentState(True, detail + " (persisted)")
        return CurrentState(False, detail + ("" if unit.exists() else "; unit absent"))

    def apply(self, ctx: AppContext, tx: Transaction) -> Mapping[str, str]:
        cpupower = ctx.cmd.which("cpupower") or "/usr/bin/cpupower"
        prev = self.facts.state.governors[0] if self.facts.state.governors else None
        _reload_sentinel(ctx, tx)
        tx.write_file(
            ctx.paths.systemd_units / GOVERNOR_UNIT, self._unit_text(cpupower).encode(), mode=0o644
        )
        tx.run(["systemctl", "daemon-reload"])
        if prev and re.fullmatch(r"[a-z0-9_]+", prev):

            def undo_governor() -> None:
                ctx.cmd.run([cpupower, "frequency-set", "-g", prev])

            tx.on_rollback(f"restore cpufreq governor {prev}", undo_governor)
        tx.run(
            ["systemctl", "enable", "--now", GOVERNOR_UNIT],
            undo=["systemctl", "disable", "--now", GOVERNOR_UNIT],
        )
        return {"governor": prev} if prev else {}

    def revert(self, ctx: AppContext, tx: Transaction, previous: Mapping[str, str]) -> None:
        unit = ctx.paths.systemd_units / GOVERNOR_UNIT
        _reload_sentinel(ctx, tx)
        if unit.exists():
            tx.run(
                ["systemctl", "disable", "--now", GOVERNOR_UNIT],
                undo=["systemctl", "enable", "--now", GOVERNOR_UNIT],
            )
            tx.remove_file(unit)
            tx.run(["systemctl", "daemon-reload"])
        prev = previous.get("governor")
        cpupower = ctx.cmd.which("cpupower")
        if prev and cpupower and re.fullmatch(r"[a-z0-9_]+", prev):
            tx.run(
                [cpupower, "frequency-set", "-g", prev],
                undo=[cpupower, "frequency-set", "-g", "performance"],
            )


# -- NVIDIA ----------------------------------------------------------------------------------

PERSISTENCED = "nvidia-persistenced.service"


@register
class NvidiaPersistenced(Optimization):
    id = "gpu.nvidia-persistenced"
    category = Category.GPU
    title = "Keep the NVIDIA driver initialized (nvidia-persistenced)"
    rationale = (
        "Without a persistence mechanism the driver tears down GPU state when the last "
        "client closes the device and re-initializes it on the next open. NVIDIA encourages "
        "the persistence daemon over the legacy 'nvidia-smi -pm 1' mode, which 'will be "
        "deprecated and removed'. Enabling the distribution's daemon unit is the only change."
    )
    impact = Impact(
        "no driver re-initialization when a runtime (re)starts or loads a model",
        "model load time, first-request latency after idle",
    )
    base_risk = Risk.LOW
    requires_root = True
    persistence = f"{PERSISTENCED} enabled (distribution unit, not edited)"
    source = "NVIDIA Driver Persistence docs, Persistence Daemon page (read 2026-12-15)"

    def applies_when(self, facts: HostFacts) -> Applicability:
        if not facts.nvidia_gpus:
            return Applicability(False, "no NVIDIA GPU")
        if not any(g.driver or g.usable for g in facts.nvidia_gpus):
            # The daemon fails to start without a loaded driver (seen on a Kepler card the
            # current drivers no longer support): enabling it would fail the transaction.
            return Applicability(False, "NVIDIA driver not loaded (no driver version reported)")
        blocked = _systemd_ready(facts)
        if blocked:
            return blocked
        if facts.state.persistenced_unit is None:
            return Applicability(False, f"state of {PERSISTENCED} unknown")
        if not facts.state.persistenced_unit:
            return Applicability(
                False,
                f"{PERSISTENCED} not installed (install the "
                "distribution's nvidia-persistenced package)",
            )
        state = "enabled" if facts.state.persistenced_enabled else "disabled"
        return Applicability(True, f"{len(facts.nvidia_gpus)} NVIDIA GPU(s), daemon {state}")

    def plan(self) -> list[str]:
        return [
            f"run: systemctl enable --now {PERSISTENCED}  "
            f"(undo: systemctl disable --now {PERSISTENCED})"
        ]

    def current_state(self, ctx: AppContext) -> CurrentState:
        if ctx.cmd.which("systemctl") is None:
            return CurrentState(None, "systemctl not available")
        try:
            enabled = ctx.cmd.run(
                ["systemctl", "is-enabled", PERSISTENCED], mutating=False, check=False
            )
            active = ctx.cmd.run(
                ["systemctl", "is-active", PERSISTENCED], mutating=False, check=False
            )
        except CommandError as exc:
            return CurrentState(None, exc.message)
        ok = enabled.ok and active.ok
        return CurrentState(
            ok, f"{PERSISTENCED}: {enabled.stdout.strip() or '?'}, {active.stdout.strip() or '?'}"
        )

    def apply(self, ctx: AppContext, tx: Transaction) -> Mapping[str, str]:
        was_enabled = bool(self.facts.state.persistenced_enabled)
        undo = None if was_enabled else ["systemctl", "disable", "--now", PERSISTENCED]
        tx.run(["systemctl", "enable", "--now", PERSISTENCED], undo=undo)
        return {"was_enabled": "yes" if was_enabled else "no"}

    def revert(self, ctx: AppContext, tx: Transaction, previous: Mapping[str, str]) -> None:
        if previous.get("was_enabled") == "no":
            tx.run(
                ["systemctl", "disable", "--now", PERSISTENCED],
                undo=["systemctl", "enable", "--now", PERSISTENCED],
            )


# -- storage -----------------------------------------------------------------------------------

NVME_RULE = (
    'ACTION=="add|change", SUBSYSTEM=="block", ENV{DEVTYPE}=="disk", '
    'KERNEL=="nvme[0-9]*n[0-9]*", ATTR{queue/scheduler}="none"'
)


@register
class NvmeSchedulerNone(Optimization):
    id = "storage.nvme-scheduler-none"
    category = Category.STORAGE
    title = "Use the 'none' I/O scheduler on NVMe devices (udev rule)"
    rationale = (
        "NVMe devices have deep hardware queues; the blk-mq 'none' scheduler places requests "
        "on the per-CPU software queues without reordering, avoiding scheduler overhead when "
        "streaming multi-GiB model files. Most distributions already default NVMe to 'none'; "
        "this is only proposed when a device uses another scheduler."
    )
    impact = Impact(
        "less CPU overhead per I/O when reading model files", "model load time (cold page cache)"
    )
    base_risk = Risk.LOW
    persistence = "/etc/udev/rules.d/90-local-ai-io.rules (own block)"
    source = (
        "sysfs-block ABI queue/scheduler (RW, active one in brackets); kernel blk-mq docs "
        "('none' = no reordering); udev(7) ATTR{key} assignment (read 2026-12-15)"
    )

    def _targets(self) -> list[tuple[str, str]]:
        return [
            (d.name, d.scheduler)
            for d in self.facts.disks
            if d.nvme and d.scheduler and d.scheduler != "none"
        ]

    def applies_when(self, facts: HostFacts) -> Applicability:
        if facts.is_container:
            return Applicability(False, "inside a container")
        nvme = [d for d in facts.disks if d.nvme]
        if not nvme:
            return Applicability(False, "no NVMe device detected")
        if all(d.scheduler is None for d in nvme):
            return Applicability(False, "NVMe scheduler unknown")
        targets = self._targets()
        if not targets:
            return Applicability(False, "NVMe devices already use 'none'")
        return Applicability(True, ", ".join(f"{n}: {s}" for n, s in targets))

    def plan(self) -> list[str]:
        lines = [
            f"write block '{self.id}' in /etc/udev/rules.d/90-local-ai-io.rules: {NVME_RULE}",
            "run: udevadm control --reload",
        ]
        lines += [
            f"run: udevadm trigger --action=change --subsystem-match=block "
            f"--sysname-match={name}  (undo: restore {sched})"
            for name, sched in self._targets()
        ]
        return lines

    def current_state(self, ctx: AppContext) -> CurrentState:
        persisted = udev_rules_file(ctx).has_block(self.id, [NVME_RULE])
        live: list[str] = []
        for disk in self.facts.disks:
            if disk.nvme:
                text = read_host(ctx, f"/sys/block/{disk.name}/queue/scheduler")
                live.append(f"{disk.name}: {text or '?'}")
        all_none = all("[none]" in item or item.endswith(": none") for item in live) and live
        detail = "; ".join(live) or "no NVMe device"
        return CurrentState(
            bool(all_none) and persisted, detail + ("" if persisted else "; rule absent")
        )

    def apply(self, ctx: AppContext, tx: Transaction) -> Mapping[str, str]:
        previous: dict[str, str] = {}

        def reload_rules() -> None:
            ctx.cmd.run(["udevadm", "control", "--reload"])

        tx.on_rollback("reload udev rules", reload_rules)
        udev_rules_file(ctx).upsert(tx, self.id, [NVME_RULE])
        tx.run(["udevadm", "control", "--reload"])
        for name, sched in self._targets():
            if not re.fullmatch(r"nvme[0-9]+n[0-9]+", name):
                continue
            _sysfs_write_sentinel(
                ctx, tx, str(ctx.paths.host(f"/sys/block/{name}/queue/scheduler")), sched
            )
            tx.run(
                [
                    "udevadm",
                    "trigger",
                    "--action=change",
                    "--subsystem-match=block",
                    f"--sysname-match={name}",
                ]
            )
            previous[name] = sched
        return previous

    def revert(self, ctx: AppContext, tx: Transaction, previous: Mapping[str, str]) -> None:
        if udev_rules_file(ctx).drop(tx, self.id):
            tx.run(["udevadm", "control", "--reload"], undo=["udevadm", "control", "--reload"])
        for name, sched in previous.items():
            if re.fullmatch(r"nvme[0-9]+n[0-9]+", name) and re.fullmatch(r"[a-z0-9_-]+", sched):
                path = str(ctx.paths.host(f"/sys/block/{name}/queue/scheduler"))
                tx.run(["tee", path], stdin=sched + "\n")
