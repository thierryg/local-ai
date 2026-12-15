"""Optimization strategy, registry and shared helpers.

Each host optimization is one :class:`Optimization` subclass (Strategy). Instances are bound
to the :class:`~local_ai_infra.tuning.facts.HostFacts` and settings they were evaluated
against, so ``plan()``, ``apply(ctx, tx)``, ``verify(ctx)`` and ``current_state(ctx)`` all
reason about the same snapshot. The :data:`REGISTRY` refuses any strategy flagged as
weakening security: such tuning is documented as excluded, never offered.

Every change goes through the operation's :class:`~local_ai_infra.core.transaction.Transaction`
and lands in a file named by local-ai (``90-local-ai*``/``90-tuning.conf``); distribution-owned
files are never edited. Several optimizations may share one drop-in: each owns a delimited
block (:class:`BlockFile`), so they can be applied and reverted independently.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.settings import Settings
from local_ai_infra.tuning.facts import HostFacts


class Category(StrEnum):
    OS_KERNEL = "os-kernel"
    MEMORY = "memory"
    CPU = "cpu"
    GPU = "gpu"
    STORAGE = "storage"
    NETWORK = "network"
    RUNTIME = "runtime"
    MODEL = "model"


class Risk(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


RISK_ORDER = {Risk.LOW: 0, Risk.MEDIUM: 1, Risk.HIGH: 2}

PROFILES: Mapping[str, Risk] = {"safe": Risk.LOW, "balanced": Risk.MEDIUM, "max": Risk.HIGH}
"""Highest risk selected by default in each profile. ``max`` still never includes
security-weakening tuning: it is not in the registry at all."""


@dataclass(frozen=True)
class Applicability:
    ok: bool
    reason: str


@dataclass(frozen=True)
class Impact:
    """Qualitative expected effect. Never a number unless a source is cited."""

    summary: str
    metric: str
    """Which observable metric it affects (TTFT, tokens/s, load time, tail latency...)."""


@dataclass(frozen=True)
class CurrentState:
    applied: bool | None
    """``True`` already in effect, ``False`` not in effect, ``None`` cannot tell."""
    detail: str


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


class Optimization(ABC):
    """One tuning action (or piece of advice) for an inference host."""

    id: ClassVar[str]
    category: ClassVar[Category]
    title: ClassVar[str]
    rationale: ClassVar[str]
    impact: ClassVar[Impact]
    base_risk: ClassVar[Risk] = Risk.LOW
    reversibility: ClassVar[str] = "fully reversible (local-ai tune revert)"
    requires_root: ClassVar[bool] = True
    requires_reboot: ClassVar[bool] = False
    persistence: ClassVar[str] = "none"
    source: ClassVar[str]
    """Official documentation supporting the change, with the verification date."""
    advisory: ClassVar[bool] = False
    """Advice only: shown in the plan, never applied automatically."""
    weakens_security: ClassVar[bool] = False

    def __init__(self, facts: HostFacts, settings: Settings) -> None:
        self.facts = facts
        self.settings = settings

    # -- evaluation ------------------------------------------------------------------------
    @abstractmethod
    def applies_when(self, facts: HostFacts) -> Applicability:
        """Whether this optimization is relevant on ``facts`` (with the reason)."""

    @property
    def risk(self) -> Risk:
        """Risk on this host (may be raised by facts, e.g. a laptop on battery)."""
        return self.base_risk

    @abstractmethod
    def plan(self) -> list[str]:
        """Exact files, directives and commands (or advice lines for advisory items)."""

    def current_state(self, ctx: AppContext) -> CurrentState:
        """Read-only detection of whether the optimization is already in effect."""
        return CurrentState(None, "advice only" if self.advisory else "not detectable")

    # -- changes ---------------------------------------------------------------------------
    def apply(self, ctx: AppContext, tx: Transaction) -> Mapping[str, str]:
        """Apply through ``tx``; return previous live values needed by :meth:`revert`."""
        raise ConfigError(f"{self.id} is advice only and cannot be applied")

    def revert(self, ctx: AppContext, tx: Transaction, previous: Mapping[str, str]) -> None:
        """Remove our persistence and restore ``previous`` live values (through ``tx``)."""
        del ctx, tx, previous  # advice items have nothing to revert

    def verify(self, ctx: AppContext) -> CheckResult:
        state = self.current_state(ctx)
        return CheckResult(self.id, state.applied is True, state.detail)


# -- registry -------------------------------------------------------------------------------


@dataclass
class OptimizationRegistry:
    """Ordered id -> strategy class. Registration order is the evaluation order (Chain)."""

    classes: dict[str, type[Optimization]] = field(default_factory=dict)

    def register(self, cls: type[Optimization]) -> type[Optimization]:
        if cls.weakens_security:
            raise ConfigError(f"{cls.id}: security-weakening tuning is never offered")
        if cls.id in self.classes:
            raise ConfigError(f"duplicate optimization id {cls.id}")
        self.classes[cls.id] = cls
        return cls

    def ids(self) -> list[str]:
        return list(self.classes)

    def get(self, opt_id: str) -> type[Optimization] | None:
        return self.classes.get(opt_id)

    def __iter__(self) -> Any:
        return iter(self.classes.values())


REGISTRY = OptimizationRegistry()


def register(cls: type[Optimization]) -> type[Optimization]:
    return REGISTRY.register(cls)


@dataclass(frozen=True)
class Excluded:
    """Tuning deliberately never offered (documented in performance-tuning.md)."""

    id: str
    title: str
    reason: str


EXCLUDED: tuple[Excluded, ...] = (
    Excluded(
        "kernel.mitigations-off",
        "Disable CPU vulnerability mitigations (mitigations=off)",
        "re-exposes Spectre/Meltdown-class side channels; the host serves untrusted prompts "
        "and stores API tokens",
    ),
    Excluded(
        "security.selinux-apparmor-off",
        "Disable or set SELinux/AppArmor permissive",
        "removes mandatory access control around runtimes that parse untrusted model files "
        "(ai-security.md §7.5)",
    ),
    Excluded(
        "systemd.relax-hardening",
        "Relax runtime unit sandboxing (ProtectSystem, SystemCallFilter, DevicePolicy...)",
        "tuning drop-ins only add resource/scheduling directives; sandboxing from "
        "ai-security.md §7.5 is never weakened",
    ),
    Excluded(
        "runtime.run-as-root",
        "Run inference runtimes as root (e.g. to lock memory without limits)",
        "runtimes run as the unprivileged service account; LimitMEMLOCK is raised instead",
    ),
    Excluded(
        "kernel.iommu-off",
        "Disable the IOMMU for lower DMA overhead",
        "removes DMA isolation between devices and the host",
    ),
    Excluded(
        "network.expose-runtime",
        "Bind runtimes on all interfaces to skip the API front",
        "runtimes are loopback-only by design (decision D-02)",
    ),
    Excluded(
        "kernel.perf-paranoid",
        "Lower kernel.perf_event_paranoid / kptr_restrict for profiling",
        "widens kernel information exposure; profiling is an operator action, not tuning",
    ),
)

NOT_IMPLEMENTED: tuple[Excluded, ...] = (
    Excluded(
        "memory.hugepages-explicit",
        "Reserve explicit HugePages (vm.nr_hugepages)",
        "unverified: none of llama.cpp, vLLM or Ollama documents using hugetlbfs pages",
    ),
    Excluded(
        "memory.max-map-count",
        "Raise vm.max_map_count",
        "unverified: no supported runtime documents a requirement (kernel default 65530)",
    ),
    Excluded(
        "gpu.intel-level-zero-env",
        "Intel Level Zero / SYCL environment tuning",
        "unverified: no Level Zero variable is documented by the runtimes for performance",
    ),
    Excluded(
        "gpu.rocm-hsa-env",
        "ROCm HSA_* environment tuning",
        "unverified: no HSA variable is documented by the runtimes for performance",
    ),
    Excluded(
        "gpu.nvidia-clocks-power",
        "Automated NVIDIA application clocks / power limit changes",
        "hardware-specific, can void thermal margins; kept as advice (gpu.power-limit)",
    ),
    Excluded(
        "cpu.epp-direct",
        "Write energy_performance_preference directly",
        "redundant: with intel_pstate+HWP the performance policy forces EPP 0 (kernel docs)",
    ),
)


# -- shared drop-in files ------------------------------------------------------------------

_BLOCK_START = "# >>> local-ai tune: "
_BLOCK_END = "# <<< local-ai tune: "
_BLOCK_RE = re.compile(
    r"^# >>> local-ai tune: (?P<id>[a-z0-9.-]+)\n(?P<body>.*?)^# <<< local-ai tune: (?P=id)\n",
    re.MULTILINE | re.DOTALL,
)


@dataclass(frozen=True)
class BlockFile:
    """A drop-in owned by local-ai holding one delimited block per optimization."""

    path: Path
    preamble: str
    """Header lines (comment, ``[Service]``...) written once at the top."""
    mode: int = 0o644

    def blocks(self) -> dict[str, list[str]]:
        if not self.path.exists():
            return {}
        text = self.path.read_text(encoding="utf-8", errors="replace")
        return {m.group("id"): m.group("body").splitlines() for m in _BLOCK_RE.finditer(text)}

    def render(self, blocks: Mapping[str, Sequence[str]]) -> str:
        out = [self.preamble.rstrip("\n")]
        for block_id in sorted(blocks):
            out.append(f"{_BLOCK_START}{block_id}")
            out.extend(blocks[block_id])
            out.append(f"{_BLOCK_END}{block_id}")
        return "\n".join(out) + "\n"

    def has_block(self, block_id: str, lines: Sequence[str] | None = None) -> bool:
        current = self.blocks().get(block_id)
        if current is None:
            return False
        return lines is None or list(current) == list(lines)

    def upsert(self, tx: Transaction, block_id: str, lines: Sequence[str]) -> bool:
        blocks = self.blocks()
        blocks[block_id] = list(lines)
        return tx.write_file(self.path, self.render(blocks).encode(), mode=self.mode)

    def drop(self, tx: Transaction, block_id: str) -> bool:
        blocks = self.blocks()
        if block_id not in blocks:
            return False
        del blocks[block_id]
        if not blocks:
            return tx.remove_file(self.path)
        return tx.write_file(self.path, self.render(blocks).encode(), mode=self.mode)


def sysctl_file(ctx: AppContext) -> BlockFile:
    return BlockFile(
        ctx.paths.host("/etc/sysctl.d/90-local-ai.conf"),
        "# Managed by local-ai (local-ai tune). Remove with: local-ai tune revert\n"
        "# Reference: https://docs.kernel.org/admin-guide/sysctl/vm.html\n",
    )


def unit_dropin(ctx: AppContext, unit: str) -> BlockFile:
    return BlockFile(
        ctx.paths.systemd_units / f"{unit}.d" / "90-tuning.conf",
        f"# Managed by local-ai (local-ai tune) for {unit}. Remove with: local-ai tune revert\n"
        "# Resource/scheduling directives only: the unit's sandboxing is never relaxed\n"
        "# (docs/research/ai-security.md section 7.5).\n"
        "[Service]\n",
    )


def udev_rules_file(ctx: AppContext) -> BlockFile:
    return BlockFile(
        ctx.paths.host("/etc/udev/rules.d/90-local-ai-io.rules"),
        "# Managed by local-ai (local-ai tune). Remove with: local-ai tune revert\n"
        "# Syntax: udev(7) (ATTR{key}= writes a sysfs attribute).\n",
    )


def read_host(ctx: AppContext, absolute: str) -> str | None:
    try:
        return ctx.paths.host(absolute).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def gib(value: int | None) -> str:
    return "?" if value is None else f"{value / 1024**3:.1f} GiB"
