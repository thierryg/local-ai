"""Distribution detection and package-manager abstraction (Strategy pattern)."""

from local_ai_infra.distributions.detect import Distribution, Family, Tier, detect_distribution
from local_ai_infra.distributions.packages import PackageManager, package_manager_for

__all__ = [
    "Distribution",
    "Family",
    "PackageManager",
    "Tier",
    "detect_distribution",
    "package_manager_for",
]
