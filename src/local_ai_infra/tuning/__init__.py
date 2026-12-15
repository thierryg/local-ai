"""Host and runtime tuning for local inference (``local-ai tune``).

Public API used by the installer::

    from local_ai_infra.tuning import (
        HostFacts, evaluate_optimizations, select_optimizations, apply_optimizations,
        verify_optimizations, recommend_runtime_profile,
    )

The engine consumes the hardware inventory as a plain dictionary
(``collect_inventory(ctx).to_dict()``) through :meth:`HostFacts.from_inventory_dict`; missing
facts make the corresponding optimization "not proposed" with a reason.
"""

from __future__ import annotations

from local_ai_infra.tuning.base import (
    EXCLUDED,
    NOT_IMPLEMENTED,
    PROFILES,
    REGISTRY,
    Category,
    CheckResult,
    Optimization,
    Risk,
)
from local_ai_infra.tuning.engine import (
    Evaluation,
    Proposal,
    Skipped,
    StatusRow,
    apply_optimizations,
    build_facts,
    evaluate,
    evaluate_optimizations,
    revert_optimizations,
    select_optimizations,
    tuning_status,
    verify_optimizations,
)
from local_ai_infra.tuning.facts import GpuFact, HostFacts, HostState, probe_host_state
from local_ai_infra.tuning.models import ModelSpec, resolve_models
from local_ai_infra.tuning.profile import ModelPlan, RuntimeProfile, recommend_runtime_profile

__all__ = [
    "EXCLUDED",
    "NOT_IMPLEMENTED",
    "PROFILES",
    "REGISTRY",
    "Category",
    "CheckResult",
    "Evaluation",
    "GpuFact",
    "HostFacts",
    "HostState",
    "ModelPlan",
    "ModelSpec",
    "Optimization",
    "Proposal",
    "Risk",
    "RuntimeProfile",
    "Skipped",
    "StatusRow",
    "apply_optimizations",
    "build_facts",
    "evaluate",
    "evaluate_optimizations",
    "probe_host_state",
    "recommend_runtime_profile",
    "resolve_models",
    "revert_optimizations",
    "select_optimizations",
    "tuning_status",
    "verify_optimizations",
]
