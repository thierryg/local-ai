"""Hardware inventory, readiness assessment and runtime recommendations (read-only).

Public API used by the installer::

    from local_ai_infra.hardware import collect_inventory, evaluate_readiness
    from local_ai_infra.hardware import Inventory, ReadinessReport, run_system_check
"""

from local_ai_infra.hardware.inventory import collect_inventory
from local_ai_infra.hardware.model import Accelerator, AcceleratorKind, Inventory
from local_ai_infra.hardware.readiness import (
    Check,
    ReadinessReport,
    Status,
    Verdict,
    evaluate_readiness,
)
from local_ai_infra.hardware.recommend import Recommendation, recommend
from local_ai_infra.hardware.report import run_system_check

__all__ = [
    "Accelerator",
    "AcceleratorKind",
    "Check",
    "Inventory",
    "ReadinessReport",
    "Recommendation",
    "Status",
    "Verdict",
    "collect_inventory",
    "evaluate_readiness",
    "recommend",
    "run_system_check",
]
