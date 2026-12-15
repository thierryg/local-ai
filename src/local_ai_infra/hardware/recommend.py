"""Runtime and model-size recommendations derived from the inventory.

Runtime choice follows docs/research/runtimes.md §18.1 (verified 2026-12-15). Model-size
classes use the approximate formulas of docs/research/models.md §5 (weights = P x bpw / 8,
standard GQA KV cache, fixed runtime overhead) and are **estimates, never guarantees**:
real footprints depend on the architecture (MLA, sliding windows, hybrid layers), the
runtime's allocation policy and the exact quantization mix.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from local_ai_infra.hardware.gpu import CUDA13_MIN_COMPUTE_CAPABILITY
from local_ai_infra.hardware.model import GIB, Accelerator, AcceleratorKind, Inventory
from local_ai_infra.settings import Settings

# -- estimation constants (models.md §5, read 2026-12-15) -----------------------------------
BPW_Q4_K_M = 4.85
"""Q4_K_M is a Q4_K (4.5 bpw) mix with some tensors at higher precision: ~4.8-5.0 bpw."""
BPW_Q8_0 = 8.5
KV_BYTES_PER_LAYER_TOKEN = 2 * 8 * 128 * 2
"""K+V x 8 KV heads (GQA) x head_dim 128 x FP16 = 4 KiB per layer per token."""
GPU_OVERHEAD_BYTES = 1 * GIB
"""CUDA/HIP context + compute buffers; equals llama.cpp's default ``--fit-target`` margin."""
CPU_OVERHEAD_BYTES = GIB // 2
OS_RESERVE_MIN_BYTES = 2 * GIB
OS_RESERVE_FRACTION = 0.15
DEFAULT_CONTEXT = 8192
REFERENCE_PARAMS_B = 8.0
MAX_CONTEXT_HINT = 131072

ESTIMATE_DISCLAIMER = (
    "Estimates only, not guarantees: computed with generic formulas (weights = params x "
    "bits/8, GQA FP16 KV cache, fixed overhead, safety margin). MLA, sliding-window or "
    "hybrid models need far less KV memory; vision encoders and runtime allocation policies "
    "need more. Always prefer the real file size of the chosen quantization."
)


def layers_for(params_b: float) -> int:
    """Approximate transformer depth: 1B -> 16, 8B -> 31, 70B -> 81 layers."""
    return max(16, round(12.0 * float(params_b**0.45)))


def kv_bytes_per_token(params_b: float) -> int:
    return layers_for(params_b) * KV_BYTES_PER_LAYER_TOKEN


def memory_needed(
    params_b: float, *, bpw: float, context: int, parallel: int, overhead: int
) -> float:
    weights = params_b * 1e9 * bpw / 8
    return weights + kv_bytes_per_token(params_b) * context * parallel + overhead


def max_params(
    budget: float, *, bpw: float, context: int = DEFAULT_CONTEXT, parallel: int = 1, overhead: int
) -> float:
    """Largest parameter count (billions) whose estimate fits ``budget`` bytes (0 if none)."""
    lo, hi = 0.0, 2000.0
    if memory_needed(0.1, bpw=bpw, context=context, parallel=parallel, overhead=overhead) > budget:
        return 0.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if (
            memory_needed(mid, bpw=bpw, context=context, parallel=parallel, overhead=overhead)
            <= budget
        ):
            lo = mid
        else:
            hi = mid
    return lo


def fmt_params(value: float) -> str:
    if value < 1:
        return f"{value:.1f}"
    if value < 10:
        return f"{int(value * 2) / 2:g}"
    return f"{int(value)}"


@dataclass(frozen=True)
class Recommendation:
    runtime: str
    alternatives: tuple[str, ...]
    llama_cpp_backend: str
    """One of the ``runtimes.llama_cpp.backend`` values: cpu, cuda, rocm, vulkan, sycl."""
    device: str
    memory_budget_bytes: int
    max_params_b: float
    model_class: str
    offload_class: str | None
    context_hint: str
    concurrency_hint: int
    rationale: str
    notes: tuple[str, ...] = ()
    disclaimer: str = ESTIMATE_DISCLAIMER
    formula: dict[str, object] = field(
        default_factory=lambda: {
            "weights_bytes": "params * bits_per_weight / 8",
            "kv_bytes_per_token": "layers(P) * 2 * 8 * 128 * 2 (GQA, 8 KV heads, FP16)",
            "layers(P)": "max(16, round(12 * P_billion ** 0.45))",
            "gpu_budget": "VRAM * (1 - vram_safety_margin) - 1 GiB",
            "cpu_budget": "(RAM - max(2 GiB, 15% RAM)) * (1 - vram_safety_margin) - 0.5 GiB",
            "bits_per_weight": {"Q4_K_M": BPW_Q4_K_M, "Q8_0": BPW_Q8_0},
        }
    )


def _cpu_budget(inv: Inventory, margin: float) -> int:
    ram = inv.memory.effective_total_bytes or 0
    reserve = max(OS_RESERVE_MIN_BYTES, int(ram * OS_RESERVE_FRACTION))
    return max(0, int((ram - reserve) * (1 - margin)))


def _usable(inv: Inventory, vendor_prefix: str) -> list[Accelerator]:
    return [g for g in inv.gpus if g.usable_for_inference and g.vendor.startswith(vendor_prefix)]


def _cc_tuple(value: str | None) -> tuple[int, int] | None:
    if not value:
        return None
    major, _, minor = value.partition(".")
    try:
        return int(major), int(minor or 0)
    except ValueError:
        return None


@dataclass
class _Choice:
    runtime: str
    alternatives: tuple[str, ...]
    backend: str
    devices: list[Accelerator]
    rationale: str
    notes: list[str]
    uses_vram: bool
    batching: bool = False


def _choose(inv: Inventory) -> _Choice:
    musl = inv.software.libc == "musl"
    nvidia = _usable(inv, "NVIDIA")
    amd = _usable(inv, "Advanced Micro Devices") + _usable(inv, "AMD")
    intel = _usable(inv, "Intel")
    npus = [a for a in inv.of_kind(AcceleratorKind.NPU) if a.usable_for_inference]
    notes: list[str] = []
    unusable = [g for g in inv.gpus if not g.usable_for_inference]
    if unusable:
        notes.append(
            f"{len(unusable)} GPU(s) not usable yet (driver or device nodes missing): "
            "re-run 'local-ai system check' after installing the driver"
        )
    if musl:
        notes.append("musl libc: CUDA, ROCm and vLLM are glibc-only; CPU or Vulkan only")

    if nvidia and not musl:
        cc = min((c for g in nvidia if (c := _cc_tuple(g.compute_capability))), default=None)
        backend = "cuda"
        if cc is not None and cc < CUDA13_MIN_COMPUTE_CAPABILITY:
            backend = "vulkan"
            notes.append(
                f"compute capability {cc[0]}.{cc[1]} < 7.5: CUDA 13 dropped "
                "pre-Turing GPUs; use Vulkan (or a CUDA 12 build with driver 580)"
            )
        vram = sum(g.memory_bytes or 0 for g in nvidia)
        server = len(nvidia) >= 2 or vram >= 40 * GIB
        if server and inv.software.container_engines:
            return _Choice(
                "vLLM",
                ("llama.cpp (cuda, 1-few users)", "SGLang"),
                backend,
                nvidia,
                "NVIDIA server-class GPU memory: vLLM's continuous batching and "
                "PagedAttention serve many concurrent users best",
                notes,
                uses_vram=True,
                batching=True,
            )
        return _Choice(
            "llama.cpp",
            ("vLLM (many concurrent users, container)", "Ollama"),
            backend,
            nvidia,
            "single NVIDIA GPU, one to a few users: llama.cpp router mode with partial offload",
            notes,
            uses_vram=True,
        )
    if amd and not musl:
        instinct = [g for g in amd if g.segment == "datacenter"]
        if instinct and "rocm" in instinct[0].compute_api:
            return _Choice(
                "vLLM",
                ("SGLang", "llama.cpp (rocm)"),
                "rocm",
                instinct,
                "AMD Instinct: vLLM and SGLang list MI300-class support",
                notes,
                uses_vram=True,
                batching=True,
            )
        radeon = [g for g in amd if g.segment != "datacenter"] or amd
        backend = "rocm" if all("rocm" in g.compute_api for g in radeon) else "vulkan"
        shared = all(g.shared_memory for g in radeon)
        return _Choice(
            "llama.cpp",
            ("Ollama (ROCm)",),
            backend,
            radeon,
            f"AMD Radeon/APU: llama.cpp with the {backend.upper()} backend "
            "(vLLM on ROCm targets mostly Instinct)",
            notes,
            uses_vram=not shared,
        )
    if amd and musl:
        return _Choice(
            "llama.cpp",
            (),
            "vulkan",
            amd,
            "AMD GPU on musl: Vulkan backend only",
            notes,
            uses_vram=not all(g.shared_memory for g in amd),
        )
    if intel or npus:
        devices = intel or npus
        discrete = [g for g in intel if g.segment == "discrete"]
        notes.append(
            "OpenVINO Model Server is not managed by local-ai yet: llama.cpp "
            "(SYCL or Vulkan) is the managed path"
        )
        if npus:
            notes.append(
                "Intel NPU: OpenVINO only; suited to small INT4 models and short "
                "contexts, not a replacement for a GPU"
            )
        backend = "sycl" if discrete and not musl else ("vulkan" if intel else "cpu")
        return _Choice(
            "OpenVINO Model Server",
            (f"llama.cpp ({backend})", "llama.cpp (vulkan)"),
            backend,
            discrete or devices,
            "Intel GPU/NPU: OVMS is the only option covering the NPU with full metrics",
            notes,
            uses_vram=bool(discrete),
        )
    return _Choice(
        "llama.cpp",
        ("OpenVINO Model Server (Intel CPUs)", "Ollama"),
        "cpu",
        [],
        "CPU-only: GGUF k-quants are the most memory-efficient CPU path",
        notes,
        uses_vram=False,
    )


def _budget(inv: Inventory, choice: _Choice, margin: float) -> tuple[int, str, list[str]]:
    """(usable bytes after margin and overhead, device label, notes)."""
    notes: list[str] = []
    if choice.uses_vram:
        known = [g for g in choice.devices if g.memory_bytes]
        if known:
            vram = sum(g.memory_bytes or 0 for g in known)
            label = ", ".join(sorted({g.model for g in known}))
            if len(known) > 1:
                label = f"{len(known)} x {label} (layers/tensors split across GPUs)"
            budget = int(vram * (1 - margin)) - GPU_OVERHEAD_BYTES * len(known)
            return max(0, budget), label, notes
        notes.append("GPU memory size unknown: estimate based on system RAM instead")
    budget = _cpu_budget(inv, margin) - CPU_OVERHEAD_BYTES
    label = "system RAM" + (f" (shared with {choice.devices[0].model})" if choice.devices else "")
    return max(0, budget), label, notes


def _context_hint(budget: float, ref: float) -> tuple[str, int]:
    room = budget - ref * 1e9 * BPW_Q4_K_M / 8
    tokens = int(room // kv_bytes_per_token(ref)) if room > 0 else 0
    tokens = min(tokens, MAX_CONTEXT_HINT)
    if tokens < 1024:
        return f"under 1k tokens for a {fmt_params(ref)}B Q4_K_M model (too tight)", tokens
    power = 1024
    while power * 2 <= tokens:
        power *= 2
    return (
        f"~{power // 1024}k tokens (single request) for a {fmt_params(ref)}B Q4_K_M model"
    ), tokens


def recommend(inv: Inventory, settings: Settings) -> Recommendation:
    margin = settings.models.vram_safety_margin
    choice = _choose(inv)
    budget, device, extra_notes = _budget(inv, choice, margin)
    largest = max_params(budget, bpw=BPW_Q4_K_M, overhead=0)
    if largest >= 0.5:
        model_class = (
            f"up to ~{fmt_params(largest)}B params at Q4_K_M with "
            f"{DEFAULT_CONTEXT // 1024}k context"
        )
        q8 = max_params(budget, bpw=BPW_Q8_0, overhead=0)
        if q8 >= 0.5:
            model_class += f" (~{fmt_params(q8)}B at Q8_0)"
    else:
        model_class = "below ~0.5B params: not enough memory for a useful LLM"
    offload: str | None = None
    if choice.uses_vram and budget > 0:
        combined = budget + _cpu_budget(inv, margin) - CPU_OVERHEAD_BYTES
        bigger = max_params(combined, bpw=BPW_Q4_K_M, overhead=0)
        if bigger > largest * 1.2:
            offload = (
                f"up to ~{fmt_params(bigger)}B at Q4_K_M with partial CPU offload "
                "(VRAM + RAM; much slower)"
            )
    ref = min(REFERENCE_PARAMS_B, largest) if largest >= 0.5 else 0.5
    context_hint, _ = _context_hint(budget, ref)
    room = budget - ref * 1e9 * BPW_Q4_K_M / 8
    slots = int(room // (kv_bytes_per_token(ref) * DEFAULT_CONTEXT)) if room > 0 else 0
    cap = 64 if choice.batching else (8 if choice.uses_vram else 4)
    concurrency = max(0, min(slots, cap))
    notes = [*choice.notes, *extra_notes]
    if not choice.uses_vram:
        notes.append(
            "CPU decoding is memory-bandwidth bound: more than 2-4 parallel slots "
            "rarely raises total throughput"
        )
    return Recommendation(
        runtime=choice.runtime,
        alternatives=choice.alternatives,
        llama_cpp_backend=choice.backend,
        device=device,
        memory_budget_bytes=budget,
        max_params_b=round(largest, 2),
        model_class=model_class,
        offload_class=offload,
        context_hint=context_hint,
        concurrency_hint=concurrency,
        rationale=choice.rationale,
        notes=tuple(notes),
    )


def summarize(rec: Recommendation) -> Sequence[tuple[str, str]]:
    rows = [
        ("Runtime (recommended)", rec.runtime),
        ("Alternatives", ", ".join(rec.alternatives) or "-"),
        ("llama.cpp backend", rec.llama_cpp_backend),
        (
            "Memory pool",
            f"{rec.device}: ~{rec.memory_budget_bytes / GIB:.1f} GiB usable after margins",
        ),
        ("Model size class (estimate)", rec.model_class),
    ]
    if rec.offload_class:
        rows.append(("With CPU offload (estimate)", rec.offload_class))
    rows += [
        ("Context length hint (estimate)", rec.context_hint),
        ("Concurrent requests hint (estimate)", f"~{rec.concurrency_hint} at 8k context each"),
        ("Why", rec.rationale),
    ]
    rows += [("Note", n) for n in rec.notes]
    return rows
