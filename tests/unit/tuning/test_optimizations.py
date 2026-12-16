"""applies_when per fixture, profile selection, security exclusions."""

from __future__ import annotations

import io

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.settings import Settings
from local_ai_infra.tuning import EXCLUDED, REGISTRY, evaluate, select_optimizations
from local_ai_infra.tuning.base import (
    Applicability,
    Category,
    Impact,
    Optimization,
    OptimizationRegistry,
)
from local_ai_infra.tuning.facts import HostFacts
from tests.unit.tuning.fixtures import BUILDERS, STATES, facts

ACTIONABLE = {
    # fixture: set of actionable ids that must apply
    "cpu_avx512_numa2": {
        "memory.swappiness",
        "memory.memlock-llama",
        "cpu.numa-pin",
        "cpu.tuned-profile",
        "storage.nvme-scheduler-none",
    },
    "rtx_24gb": {"memory.swappiness", "cpu.governor-performance", "gpu.nvidia-persistenced"},
    "dc_4x_h100": {"cpu.numa-pin", "cpu.tuned-profile", "gpu.nvidia-persistenced"},
    "amd_radeon": {"memory.swappiness"},
    "intel_arc_npu": {"memory.swappiness", "cpu.governor-performance"},
    "laptop_low_ram": {"cpu.governor-performance"},
    "vm_no_hugepages": {"memory.swappiness", "memory.memlock-llama"},
}


def _actionable(proposals: list) -> set[str]:  # type: ignore[type-arg]
    return {p.optimization_id for p in proposals if not p.advisory}


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_applies_when_matrix(app_ctx: AppContext, name: str) -> None:
    result = evaluate(app_ctx, None, Settings(), facts=facts(name))
    assert _actionable(result.proposals) == ACTIONABLE[name]
    for skipped in result.skipped:
        assert skipped.reason  # every non-proposed item says why


def test_missing_facts_mean_not_proposed(app_ctx: AppContext) -> None:
    result = evaluate(app_ctx, None, Settings(), facts=HostFacts.from_inventory_dict({}))
    assert _actionable(result.proposals) == set()
    reasons = {s.optimization_id: s.reason for s in result.skipped}
    assert "unknown" in reasons["memory.swappiness"]


def test_persistenced_needs_a_loaded_nvidia_driver(app_ctx: AppContext) -> None:
    """An NVIDIA card without a working driver (e.g. a Kepler GPU the current drivers no
    longer support): nvidia-persistenced cannot start, so it must not be proposed."""
    inventory = BUILDERS["rtx_24gb"]()
    for acc in inventory["accelerators"]:
        if acc.get("kind") == "gpu" and str(acc.get("pci_id", "")).startswith("10de:"):
            acc["driver"] = None
            acc["usable_for_inference"] = False
    host = HostFacts.from_inventory_dict(inventory).with_state(STATES["rtx_24gb"])
    result = evaluate(app_ctx, None, Settings(), facts=host)
    assert "gpu.nvidia-persistenced" not in _actionable(result.proposals)
    reasons = {s.optimization_id: s.reason for s in result.skipped}
    assert "driver not loaded" in reasons["gpu.nvidia-persistenced"]


def test_risk_raised_on_battery(app_ctx: AppContext) -> None:
    result = evaluate(app_ctx, None, Settings(), facts=facts("laptop_low_ram"))
    gov = next(p for p in result.proposals if p.optimization_id == "cpu.governor-performance")
    assert gov.risk == "medium"
    assert gov.default_selected is False


def test_tuned_target_profile(app_ctx: AppContext) -> None:
    cpu = evaluate(app_ctx, None, Settings(), facts=facts("cpu_avx512_numa2"))
    tuned = next(p for p in cpu.proposals if p.optimization_id == "cpu.tuned-profile")
    assert tuned.plan_lines == (
        "run: tuned-adm profile throughput-performance  (undo: tuned-adm profile balanced)",
    )


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        ("safe", {"memory.swappiness", "cpu.tuned-profile", "storage.nvme-scheduler-none"}),
        (
            "balanced",
            {
                "memory.swappiness",
                "cpu.tuned-profile",
                "storage.nvme-scheduler-none",
                "memory.memlock-llama",
                "cpu.numa-pin",
            },
        ),
        (
            "max",
            {
                "memory.swappiness",
                "cpu.tuned-profile",
                "storage.nvme-scheduler-none",
                "memory.memlock-llama",
                "cpu.numa-pin",
            },
        ),
    ],
)
def test_profile_defaults(app_ctx: AppContext, profile: str, expected: set[str]) -> None:
    result = evaluate(app_ctx, None, Settings(), facts=facts("cpu_avx512_numa2"))
    chosen = select_optimizations(app_ctx, result.proposals, profile=profile)
    assert {p.optimization_id for p in chosen} == expected
    assert not any(p.advisory for p in chosen)


def test_include_exclude(app_ctx: AppContext) -> None:
    result = evaluate(app_ctx, None, Settings(), facts=facts("cpu_avx512_numa2"))
    chosen = select_optimizations(
        app_ctx,
        result.proposals,
        include=["cpu.numa-pin"],
        exclude=["memory.swappiness"],
        profile="safe",
    )
    assert {p.optimization_id for p in chosen} == {
        "cpu.numa-pin",
        "cpu.tuned-profile",
        "storage.nvme-scheduler-none",
    }
    with pytest.raises(UsageError):
        select_optimizations(app_ctx, result.proposals, include=["nope"])
    with pytest.raises(UsageError):
        select_optimizations(app_ctx, result.proposals, include=["memory.thp-mode"])
    with pytest.raises(UsageError):
        select_optimizations(app_ctx, result.proposals, profile="yolo")


def test_interactive_checklist(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    result = evaluate(app_ctx, None, Settings(), facts=facts("rtx_24gb"))
    app_ctx.interactive = True
    actionable = [p for p in result.proposals if not p.advisory]
    monkeypatch.setattr("sys.stdin", io.StringIO("1\n\n"))
    chosen = select_optimizations(app_ctx, result.proposals, profile="safe")
    defaults = {p.optimization_id for p in actionable if p.default_selected}
    assert {p.optimization_id for p in chosen} == defaults ^ {actionable[0].optimization_id}
    monkeypatch.setattr("sys.stdin", io.StringIO("n\na\n"))
    chosen = select_optimizations(app_ctx, result.proposals, profile="safe")
    assert {p.optimization_id for p in chosen} == defaults


def test_security_weakening_never_registered() -> None:
    excluded = {e.id for e in EXCLUDED}
    assert excluded.isdisjoint(REGISTRY.ids())
    assert not any(cls.weakens_security for cls in REGISTRY)
    for cls in REGISTRY:
        text = (cls.title + cls.rationale).lower()
        assert "mitigations=off" not in text or cls.advisory

    class Bad(Optimization):
        id = "kernel.mitigations-off"
        category = Category.OS_KERNEL
        title = "bad"
        rationale = "bad"
        impact = Impact("x", "y")
        source = "none"
        weakens_security = True

        def applies_when(self, facts: HostFacts) -> Applicability:
            return Applicability(True, "")

        def plan(self) -> list[str]:
            return []

    with pytest.raises(ConfigError):
        OptimizationRegistry().register(Bad)


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_max_profile_never_includes_security_items(app_ctx: AppContext, name: str) -> None:
    result = evaluate(app_ctx, None, Settings(), facts=facts(name))
    chosen = select_optimizations(app_ctx, result.proposals, profile="max")
    assert {p.optimization_id for p in chosen}.isdisjoint({e.id for e in EXCLUDED})


def test_every_optimization_documents_source_and_impact() -> None:
    for cls in REGISTRY:
        assert cls.source, cls.id
        assert cls.impact.metric, cls.id
        assert cls.category in Category
