"""GPU device nodes: backend auto-selection and systemd ``DeviceAllow=`` lists.

Facts (docs/research/gpu-stacks.md §4, verified 2026-12-15):

* NVIDIA: ``/dev/nvidiactl``, ``/dev/nvidia0..N``, ``/dev/nvidia-uvm``, ``/dev/nvidia-uvm-tools``,
  ``/dev/nvidia-caps/*`` (MIG), ``/dev/nvidia-modeset``.
* AMD ROCm: ``/dev/kfd`` plus ``/dev/dri/renderD*``.
* Vulkan / Level Zero / SYCL: ``/dev/dri/renderD*`` (``render`` group, sometimes ``video``).

Paths are probed under ``ctx.paths`` (relocatable root) but rendered as host-absolute paths,
because systemd evaluates ``DeviceAllow=`` on the real host.
"""

from __future__ import annotations

import platform

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UnsupportedError

BACKENDS = ("cpu", "cuda", "rocm", "vulkan", "sycl")

_ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}


def machine_arch() -> str:
    raw = platform.machine().lower()
    arch = _ARCH.get(raw)
    if arch is None:
        raise UnsupportedError(
            f"CPU architecture {raw!r} is not supported by the managed runtimes",
            hint="supported: x86_64, aarch64",
        )
    return arch


def _glob(ctx: AppContext, pattern: str) -> list[str]:
    dev = ctx.paths.host("/dev")
    return sorted("/dev/" + str(p.relative_to(dev)) for p in dev.glob(pattern))


def _exists(ctx: AppContext, absolute: str) -> bool:
    return ctx.paths.host(absolute).exists()


def detect_backend(ctx: AppContext) -> str:
    """Best backend for the GPU nodes present: cuda > rocm > vulkan > cpu."""
    if _exists(ctx, "/dev/nvidiactl"):
        return "cuda"
    if _exists(ctx, "/dev/kfd"):
        return "rocm"
    if _glob(ctx, "dri/renderD*"):
        return "vulkan"
    return "cpu"


def device_nodes(ctx: AppContext, backend: str) -> list[str]:
    """Device nodes the runtime unit must be allowed to open for ``backend``."""
    nodes: list[str] = []
    if backend == "cuda":
        nodes = [
            n
            for n in (
                "/dev/nvidiactl",
                "/dev/nvidia-uvm",
                "/dev/nvidia-uvm-tools",
                "/dev/nvidia-modeset",
            )
            if _exists(ctx, n)
        ]
        nodes += [n for n in _glob(ctx, "nvidia[0-9]*") if n[len("/dev/nvidia") :].isdigit()]
        if _exists(ctx, "/dev/nvidia-caps"):
            nodes += _glob(ctx, "nvidia-caps/*")
    elif backend == "rocm":
        nodes = (["/dev/kfd"] if _exists(ctx, "/dev/kfd") else []) + _glob(ctx, "dri/renderD*")
    elif backend in ("vulkan", "sycl"):
        nodes = _glob(ctx, "dri/renderD*")
    return sorted(dict.fromkeys(nodes))


def supplementary_groups(backend: str) -> list[str]:
    """Groups owning ``/dev/dri/renderD*`` and ``/dev/kfd`` on common distributions."""
    return ["render", "video"] if backend in ("rocm", "vulkan", "sycl") else []


def cdi_spec_present(ctx: AppContext) -> bool:
    """NVIDIA CDI spec written by ``nvidia-cdi-refresh`` (gpu-stacks.md §1.5)."""
    return any(
        ctx.paths.host(p).exists() for p in ("/var/run/cdi/nvidia.yaml", "/etc/cdi/nvidia.yaml")
    )
