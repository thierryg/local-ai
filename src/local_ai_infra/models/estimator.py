"""Memory estimator (decision D-10, docs/research/models.md §5).

Formulas (formula version :data:`FORMULA_VERSION`)::

    M_total  ≈ M_weights + M_kv + M_state + M_overhead
    M_weights = Σ size of the weight files the runtime loads          (exact, preferred)
              ≈ P x bpw / 8                                          (from the parameter count)
    M_kv      = 2 x L_attn x n_kv_heads x d_head x T x B x s_kv     (MHA / GQA / MQA)
              = 2 x n_kv x d_head x s_kv x B x [L_full x T + L_sliding x min(T, W)]
    M_kv(MLA) ≈ L x (kv_lora_rank + qk_rope_head_dim) x T x B x s_kv

The result is **always an estimate, never a capacity guarantee**: runtimes allocate memory
their own way (paged KV, CUDA graphs, unified KV, pre-allocation in vLLM), and some
attention variants (sparse/compressed attention, K=V sharing) are not modeled. Every
:class:`Estimate` carries a low/high range, ``is_estimate = True`` and the limits that apply.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.models.schema import Architecture, CatalogEntry

FORMULA_VERSION = "1"
GIB = 1024**3
MIB = 1024**2

# Bits per weight (models.md §5.2, ggml block layouts, verified 2026-12-15).
# Values are (low, high): mixes such as Q4_K_M vary per architecture.
BITS_PER_WEIGHT: dict[str, tuple[float, float]] = {
    "F32": (32.0, 32.0),
    "BF16": (16.0, 16.0),
    "F16": (16.0, 16.0),
    "FP8": (8.0, 8.25),  # + per-tensor / per-block scales (E)
    "Q8_0": (8.5, 8.5),
    "Q6_K": (6.5625, 6.5625),
    "Q5_K": (5.5, 5.5),
    "Q5_K_M": (5.6, 5.8),  # mix (E)
    "Q4_K": (4.5, 4.5),
    "Q4_K_M": (4.8, 5.0),  # mix (E)
    "Q4_0": (4.5, 4.5),
    "MXFP4": (4.25, 4.25),
}
QUANT_PREFERENCE: tuple[str, ...] = ("BF16", "Q8_0", "Q6_K", "Q5_K_M", "Q4_K_M", "Q4_0")
"""Order tried by the recommender, highest quality first."""

KV_BYTES: dict[str, float] = {
    "f32": 4,
    "f16": 2,
    "bf16": 2,
    "fp8": 1,
    "q8_0": 1.0625,
    "q4_0": 0.5625,
}

# Runtime overhead rule of thumb (models.md §5.6, E, low confidence)
OVERHEAD_FIXED = (int(0.3 * GIB), 1 * GIB)  # CUDA context and libraries, per GPU
COMPUTE_BUFFERS = (256 * MIB, 2 * GIB)  # activations / compute buffers (grows with batch)

_QUANT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(BF16|F16|F32|FP8|MXFP4|IQ\d_[A-Z0-9_]+|Q\d_K_[SML]|Q\d_K|Q\d_[01])(?![A-Za-z0-9])"
)


def quant_from_filename(path: str) -> str | None:
    """Extract the quantization label from a GGUF file name (``...-Q4_K_M.gguf``)."""
    match = _QUANT_RE.search(path.rsplit("/", 1)[-1])
    return match.group(1).upper() if match else None


@dataclass(frozen=True)
class KvShape:
    """Normalized attention geometry used by the KV formula."""

    kind: str  # "standard" | "mla" | "unknown"
    full_layers: int = 0
    sliding_layers: int = 0
    window: int | None = None
    kv_heads: int = 0
    head_dim: int = 0
    mla_width: int = 0
    notes: tuple[str, ...] = ()


def kv_shape(arch: Architecture | None) -> KvShape:
    if arch is None or arch.num_hidden_layers is None:
        return KvShape("unknown", notes=("architecture unknown: KV cache not estimated",))
    layers = arch.num_hidden_layers
    notes: list[str] = []
    if arch.kv_lora_rank:
        return KvShape(
            "mla",
            full_layers=layers,
            mla_width=arch.kv_lora_rank + (arch.qk_rope_head_dim or 0),
            notes=("MLA: assumes the runtime caches the compressed latent (vLLM/SGLang)",),
        )
    heads = arch.num_attention_heads
    kv_heads = arch.num_key_value_heads or heads
    head_dim = arch.head_dim or (arch.hidden_size // heads if arch.hidden_size and heads else None)
    if not kv_heads or not head_dim:
        return KvShape("unknown", notes=("attention heads unknown: KV cache not estimated",))
    full, sliding, window = layers, 0, None
    if arch.layer_types:
        full = sum(1 for t in arch.layer_types if t in ("full_attention", "attention", "global"))
        sliding = sum(
            1 for t in arch.layer_types if "sliding" in t or t in ("local", "chunked_attention")
        )
        window = arch.sliding_window
        others = len(arch.layer_types) - full - sliding
        if others:
            notes.append(f"{others} linear/state-space layers: fixed-size state, not in KV")
        if sliding and window is None:
            full, sliding = full + sliding, 0
            notes.append(
                "sliding window size unknown: sliding layers counted as full (upper bound)"
            )
    elif arch.hybrid_override_pattern:
        full = arch.hybrid_override_pattern.count("*")
        notes.append(f"hybrid pattern: {full} attention layers, others keep a fixed-size state")
    elif arch.sliding_window:
        notes.append(
            "sliding_window set without layer_types: all layers counted as full (upper bound)"
        )
    if arch.num_global_key_value_heads or arch.global_head_dim:
        kv_heads = max(kv_heads, arch.num_global_key_value_heads or 0)
        head_dim = max(head_dim, arch.global_head_dim or 0)
        notes.append("per-layer-type KV geometry: largest heads/head_dim used (upper bound)")
    return KvShape("standard", full, sliding, window, kv_heads, head_dim, notes=tuple(notes))


def kv_cache_bytes(shape: KvShape, context: int, batch: int = 1, kv_bytes: float = 2.0) -> int:
    """KV cache size in bytes for ``context`` tokens x ``batch`` sequences."""
    if shape.kind == "mla":
        return int(shape.full_layers * shape.mla_width * context * batch * kv_bytes)
    if shape.kind != "standard":
        return 0
    tokens = shape.full_layers * context
    if shape.sliding_layers:
        tokens += shape.sliding_layers * min(context, shape.window or context)
    return int(2 * shape.kv_heads * shape.head_dim * kv_bytes * batch * tokens)


@dataclass(frozen=True)
class Estimate:
    """Memory estimate with a range. **An estimate, not a guarantee.**"""

    model_id: str
    quantization: str | None
    context: int
    batch: int
    weights: tuple[int, int]
    kv_cache: int
    overhead: tuple[int, int]
    low: int
    high: int
    weights_source: str  # "files" | "parameters" | "unknown"
    is_estimate: bool = True
    formula_version: str = FORMULA_VERSION
    notes: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "quantization": self.quantization,
            "context": self.context,
            "batch": self.batch,
            "weights_bytes": list(self.weights),
            "kv_cache_bytes": self.kv_cache,
            "overhead_bytes": list(self.overhead),
            "low_bytes": self.low,
            "high_bytes": self.high,
            "weights_source": self.weights_source,
            "is_estimate": self.is_estimate,
            "disclaimer": "estimate, not a guarantee",
            "formula_version": self.formula_version,
            "notes": list(self.notes),
        }


def _weights_from_files(entry: CatalogEntry, quant: str | None) -> int | None:
    files = entry.weight_files()
    ggufs = [f for f in files if f.path.endswith(".gguf")]
    if quant and ggufs:
        chosen = [
            f
            for f in ggufs
            if quant_from_filename(f.path) == quant.upper() and "mmproj" not in f.path.lower()
        ]
        return sum(f.size for f in chosen) or None
    if ggufs and not quant:
        return None
    tensors = [f for f in files if f.path.endswith(".safetensors") and "/" not in f.path]
    if not tensors:
        return None
    shards = [f for f in tensors if not f.path.startswith("consolidated")]
    return sum(f.size for f in (shards or tensors))


def estimate_memory(
    entry: CatalogEntry,
    *,
    quantization: str | None = None,
    context: int | None = None,
    batch: int = 1,
    kv_cache_type: str = "f16",
) -> Estimate:
    """Estimate the memory needed to serve ``entry`` (models.md §5)."""
    notes: list[str] = []
    ctx = context or entry.context_length or 4096
    if context is None and entry.context_length is None:
        notes.append("context length unknown: 4096 tokens assumed")
    quant = quantization.upper() if quantization else default_gguf_quant(entry)
    exact = _weights_from_files(entry, quant)
    if exact is not None:
        weights = (exact, exact)
        source = "files"
    elif entry.parameters:
        label = quant or _default_dtype(entry)
        bpw = BITS_PER_WEIGHT.get(label)
        if bpw is None:
            notes.append(f"no bits-per-weight value for {label}: BF16 assumed (upper bound)")
            bpw = BITS_PER_WEIGHT["BF16"]
        weights = (int(entry.parameters * bpw[0] / 8), int(entry.parameters * bpw[1] / 8))
        source = "parameters"
        if entry.active_parameters:
            notes.append("MoE: all experts must be resident; memory scales with total parameters")
        if entry.provenance.get("parameters") == "official-api" and label in ("MXFP4", "FP8"):
            notes.append("packed formats: parameter counts from the API can mislead")
    else:
        weights = (0, 0)
        source = "unknown"
        notes.append("weights size unknown (no files, no parameter count): run 'models refresh'")
    shape = kv_shape(entry.architecture)
    notes.extend(shape.notes)
    kv = kv_cache_bytes(shape, ctx, batch, KV_BYTES.get(kv_cache_type, 2.0))
    if entry.modalities and set(entry.modalities) - {"text"}:
        notes.append("multimodal: encoder weights and image/audio tokens add memory")
    overhead_low = OVERHEAD_FIXED[0] + COMPUTE_BUFFERS[0]
    overhead_high = OVERHEAD_FIXED[1] + max(
        COMPUTE_BUFFERS[0], min(COMPUTE_BUFFERS[1], weights[1] // 20)
    )
    low = weights[0] + kv + overhead_low
    high = weights[1] + kv + overhead_high
    return Estimate(
        model_id=entry.id,
        quantization=quant,
        context=ctx,
        batch=batch,
        weights=weights,
        kv_cache=kv,
        overhead=(overhead_low, overhead_high),
        low=low,
        high=high,
        weights_source=source,
        notes=tuple(notes),
    )


def gguf_quants(entry: CatalogEntry) -> list[str]:
    """Quantizations available as GGUF files in the pinned file list."""
    found: list[str] = []
    for f in entry.files or []:
        if f.path.endswith(".gguf") and "mmproj" not in f.path.lower():
            q = quant_from_filename(f.path)
            if q and q not in found:
                found.append(q)
    return found


def default_gguf_quant(entry: CatalogEntry) -> str | None:
    """Q4_K_M when available (common quality/size trade-off), else the best available."""
    available = gguf_quants(entry)
    if not available:
        return None
    for q in ("Q4_K_M", *QUANT_PREFERENCE):
        if q in available:
            return q
    return available[0]


def _default_dtype(entry: CatalogEntry) -> str:
    for q in entry.quantizations or []:
        if q.upper() in BITS_PER_WEIGHT:
            return q.upper()
    return "BF16"


# -- fit check and recommendation -----------------------------------------------------
@dataclass(frozen=True)
class Fit:
    verdict: str  # "fits-vram" | "fits-vram+ram" | "does-not-fit" | "unknown"
    estimate: Estimate
    usable_vram: int
    usable_ram: int
    recommendation: str | None = None
    suggested_quantization: str | None = None
    suggested_context: int | None = None
    gpu_layers_fraction: float | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    def to_json(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "usable_vram_bytes": self.usable_vram,
            "usable_ram_bytes": self.usable_ram,
            "recommendation": self.recommendation,
            "suggested_quantization": self.suggested_quantization,
            "suggested_context": self.suggested_context,
            "gpu_layers_fraction": self.gpu_layers_fraction,
            "estimate": self.estimate.to_json(),
        }


def _verdict(high: int, vram: int, ram: int) -> str:
    if high <= vram:
        return "fits-vram"
    if high <= vram + ram:
        return "fits-vram+ram"
    return "does-not-fit"


def check_fit(
    entry: CatalogEntry,
    *,
    vram_bytes: int,
    ram_bytes: int,
    safety_margin: float,
    quantization: str | None = None,
    context: int | None = None,
    batch: int = 1,
) -> Fit:
    """Compare the high estimate with the usable memory and recommend a configuration.

    Usable memory = capacity x (1 - ``safety_margin``). The recommender tries lower
    quantizations (GGUF ladder), then shorter contexts (halving down to 4096), then CPU
    offload of a fraction of the layers.
    """
    usable_vram = int(vram_bytes * (1 - safety_margin))
    usable_ram = int(ram_bytes * (1 - safety_margin))
    est = estimate_memory(entry, quantization=quantization, context=context, batch=batch)
    if est.weights_source == "unknown":
        return Fit("unknown", est, usable_vram, usable_ram, "refresh the catalog first")
    verdict = _verdict(est.high, usable_vram, usable_ram)
    if verdict == "fits-vram":
        return Fit(verdict, est, usable_vram, usable_ram)
    quants = _candidate_quants(entry, quantization)
    contexts = _candidate_contexts(est.context)
    for q in quants:
        for c in contexts:
            cand = estimate_memory(entry, quantization=q, context=c, batch=batch)
            if cand.weights_source != "unknown" and cand.high <= usable_vram:
                what = []
                if q != est.quantization:
                    what.append(f"quantization {q}")
                if c != est.context:
                    what.append(f"context {c}")
                return Fit(
                    verdict,
                    est,
                    usable_vram,
                    usable_ram,
                    recommendation="use " + " and ".join(what) + " to fit in VRAM",
                    suggested_quantization=q,
                    suggested_context=c,
                )
    if verdict == "fits-vram+ram" and usable_vram > 0:
        fraction = max(
            0.0, min(1.0, (usable_vram - est.kv_cache - est.overhead[1]) / max(est.weights[1], 1))
        )
        return Fit(
            verdict,
            est,
            usable_vram,
            usable_ram,
            recommendation=f"offload to CPU: about {fraction:.0%} of the layers on GPU "
            "(slower; mmap/swap blur 'fits' and 'runs fast')",
            gpu_layers_fraction=round(fraction, 2),
        )
    if verdict == "fits-vram+ram":
        return Fit(
            verdict,
            est,
            usable_vram,
            usable_ram,
            recommendation="CPU inference only (no usable VRAM)",
        )
    return Fit(
        verdict,
        est,
        usable_vram,
        usable_ram,
        recommendation="choose a smaller model or a lower quantization",
    )


def _candidate_quants(entry: CatalogEntry, current: str | None) -> list[str | None]:
    available = {q.upper() for q in entry.quantizations or []}
    has_gguf = any(f.path.endswith(".gguf") for f in entry.files or []) or "gguf" in (
        entry.formats or []
    )
    if not has_gguf:
        return [current]
    ladder = [q for q in QUANT_PREFERENCE if not available or q in available]
    if current and current.upper() in ladder:
        ladder = ladder[ladder.index(current.upper()) :]
    return list(ladder) or [current]


def _candidate_contexts(context: int) -> list[int]:
    values = [context]
    while values[-1] // 2 >= 4096:
        values.append(values[-1] // 2)
    return values


def human_bytes(value: int | float | None) -> str:
    if value is None:
        return "-"
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(amount) < 1024 or unit == "TiB":
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024
    return f"{amount:.1f} TiB"  # pragma: no cover
