"""Host firewall rules for the local AI server, adapted to the distribution's manager.

Public API (used by ``local-ai firewall`` and the installer)::

    plan = plan_firewall(ctx, sources=("10.0.0.0/8",))     # read-only
    result = apply_firewall(ctx, plan)                       # own transaction + timed rollback
    checks = verify_firewall(ctx, plan)                      # read-only

See docs/administration/firewall.md.
"""

from __future__ import annotations

from local_ai_infra.firewall.detect import FirewallFacts, choose_backend, detect_firewall
from local_ai_infra.firewall.policy import Policy, PortRule, build_policy, settings_for
from local_ai_infra.firewall.service import (
    ApplyResult,
    FirewallPlan,
    apply_firewall,
    confirm_firewall,
    firewall_status,
    list_ops,
    pending_ops,
    plan_firewall,
    remove_firewall,
    remove_firewall_objects,
    render_plan,
    rollback_firewall,
    verify_firewall,
)

__all__ = [
    "ApplyResult",
    "FirewallFacts",
    "FirewallPlan",
    "Policy",
    "PortRule",
    "apply_firewall",
    "build_policy",
    "choose_backend",
    "confirm_firewall",
    "detect_firewall",
    "firewall_status",
    "list_ops",
    "pending_ops",
    "plan_firewall",
    "remove_firewall",
    "remove_firewall_objects",
    "render_plan",
    "rollback_firewall",
    "settings_for",
    "verify_firewall",
]
