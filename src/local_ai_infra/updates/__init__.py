"""Daily automatic OS updates through each distribution's native mechanism.

See ``docs/administration/updates.md``. Public API:

* installer: :func:`plan_updates`, :func:`apply_updates_config`, :func:`verify_updates`,
  :func:`uninstall_updates`;
* doctor: :func:`updates_status`;
* runs: :func:`run_update` (``local-ai-update.service``), console bridge in
  :mod:`local_ai_infra.updates.bridge`.
"""

from __future__ import annotations

from local_ai_infra.updates.config import (
    PlannedChange,
    apply_updates_config,
    effective_settings,
    plan_updates,
    uninstall_updates,
    verify_updates,
)
from local_ai_infra.updates.run import RunOptions, run_update
from local_ai_infra.updates.status import banner, updates_status
from local_ai_infra.updates.status import status as get_status

__all__ = [
    "PlannedChange",
    "RunOptions",
    "apply_updates_config",
    "banner",
    "effective_settings",
    "get_status",
    "plan_updates",
    "run_update",
    "uninstall_updates",
    "updates_status",
    "verify_updates",
]
