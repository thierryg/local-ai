"""Collect the full hardware inventory (read-only, never needs root)."""

from __future__ import annotations

import time
from collections.abc import Callable

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware import accel as _accel  # noqa: F401 - registers strategies
from local_ai_infra.hardware import gpu as _gpu  # noqa: F401 - registers strategies
from local_ai_infra.hardware.cpu import probe_cpu
from local_ai_infra.hardware.deployment import probe_config
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.machine import probe_platform
from local_ai_infra.hardware.memory import probe_memory
from local_ai_infra.hardware.model import (
    Accelerator,
    AcceleratorKind,
    ConfigInfo,
    CpuInfo,
    Inventory,
)
from local_ai_infra.hardware.network import probe_network
from local_ai_infra.hardware.osinfo import probe_os
from local_ai_infra.hardware.pci import enumerate_pci, load_pci_ids
from local_ai_infra.hardware.probes import ProbeInput, run_probes
from local_ai_infra.hardware.software import probe_software
from local_ai_infra.hardware.storage import probe_storage


def cpu_accelerator(cpu: CpuInfo) -> Accelerator:
    """The CPU as an inference device (always usable; speed depends on ISA and RAM)."""
    apis = ["cpu"]
    if cpu.has("avx512f") or cpu.has("avx2") or cpu.has("asimd"):
        apis.append("simd")
    if cpu.has("amx_tile"):
        apis.append("amx")
    if cpu.vendor == "GenuineIntel":
        apis.append("openvino")
    isa = sorted(cpu.flags - {"hypervisor"})
    return Accelerator(
        kind=AcceleratorKind.CPU,
        vendor=cpu.vendor or "unknown",
        model=cpu.model or "unknown CPU",
        compute_api=tuple(apis),
        usable_for_inference=True,
        source="procfs",
        notes=(
            f"{cpu.physical_cores or '?'} cores / {cpu.threads or '?'} threads; "
            f"ISA: {', '.join(isa) or 'baseline'}",
        ),
    )


def collect_from_env(
    env: ProbeEnv,
    *,
    on_step: Callable[[str], None] | None = None,
    ctx: AppContext | None = None,
) -> Inventory:
    """Run every probe. The ``config`` section needs ``ctx`` (settings and state paths)."""

    def step(name: str) -> None:
        if on_step is not None:
            on_step(name)

    step("cpu")
    cpu = probe_cpu(env)
    step("memory")
    memory = probe_memory(env)
    step("accelerators")
    data = ProbeInput(env=env, pci_ids=load_pci_ids(env), all_pci=tuple(enumerate_pci(env)))
    accelerators = [cpu_accelerator(cpu), *run_probes(data, on_probe=on_step)]
    step("storage")
    storage = probe_storage(env)
    step("network")
    network = probe_network(env)
    step("software")
    software = probe_software(env)
    step("platform")
    platform = probe_platform(env, cpu)
    step("os")
    os_info = probe_os(env, software, cpu.arch)
    config = ConfigInfo()
    if ctx is not None:
        step("config")
        config = probe_config(env, ctx, systemd=software.systemd)
    return Inventory(
        cpu=cpu,
        memory=memory,
        accelerators=tuple(accelerators),
        storage=storage,
        network=network,
        software=software,
        collected_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        platform=platform,
        os=os_info,
        config=config,
    )


def collect_inventory(ctx: AppContext) -> Inventory:
    """Inspect the host (or the tree under ``LOCAL_AI_ROOT``) and return the inventory."""
    env = ProbeEnv.from_context(ctx)
    return collect_from_env(env, on_step=lambda s: ctx.console.debug(f"probe: {s}"), ctx=ctx)
