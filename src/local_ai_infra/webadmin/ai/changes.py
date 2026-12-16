"""Safe configuration changes of the AI console (see :mod:`local_ai_infra.configstore`).

The store, validation, history and workflow are shared with the CLI and Ansible; this
module adds the console-only backend (service ports, used in demo mode and tests).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from local_ai_infra.configstore import *  # noqa: F403 - re-export for the console modules
from local_ai_infra.configstore import (
    RUNTIME_TARGETS,
    ApplyBackend,
    HostApplyBackend,
    Settings,
)

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webadmin.services import Services


class PortsApplyBackend:
    """Demo mode and tests: the console's service ports."""

    def __init__(self, ctx: AppContext, services: Services) -> None:
        self.ctx = ctx
        self.services = services

    def apply(self, tx: Transaction, target: str, before: Settings, after: Settings) -> None:
        if target in RUNTIME_TARGETS:
            self.services.runtimes.action(tx, target, "restart")

    def healthy(self, target: str) -> bool:
        if target in RUNTIME_TARGETS:
            return bool(self.services.runtimes.health(target))
        return True

    def restore(self, targets: Sequence[str]) -> None:
        with self.ctx.transaction("ai-restore") as tx:
            for target in targets:
                if target in RUNTIME_TARGETS:
                    self.services.runtimes.action(tx, target, "restart")


def backend_for(ctx: AppContext, services: Services) -> ApplyBackend:
    from local_ai_infra.webadmin.services import RuntimesAdapter  # noqa: PLC0415

    if isinstance(services.runtimes, RuntimesAdapter):
        return HostApplyBackend(ctx)
    return PortsApplyBackend(ctx, services)
