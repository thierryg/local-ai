"""GPU page without telemetry: the GPUs of the hardware inventory (PCI) and why they are idle.

NVML/the sampler report nothing when no working driver is bound: the page then lists the
GPUs of the cached inventory (``inventory.json``) with their generation, compute capability,
VRAM, bound driver, status and the remediation command (``hardware/gpu_support.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware.gpu_support import assess_inventory


def pci_gpus(ctx: AppContext, record: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Assessed GPUs of an inventory record (empty when the inventory has none)."""
    inventory = (record or {}).get("inventory") or {}
    if not isinstance(inventory, Mapping):
        return []
    try:
        from local_ai_infra.services.gpu_driver import reboot_pending  # noqa: PLC0415

        pending = reboot_pending(ctx)
    except (ImportError, OSError):
        pending = False
    rows: list[dict[str, Any]] = []
    for gpu in assess_inventory(inventory, reboot_pending=pending):
        row = gpu.to_dict()
        if gpu.status == "unsupported" and gpu.legacy_branch in (390, 470):
            row["remediation"] = (
                f"local-ai install --gpu-driver nvidia-driver-{gpu.legacy_branch}-server"
            )
            row["legacy"] = True
        rows.append(row)
    return rows
