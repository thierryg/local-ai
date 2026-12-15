"""Model geometry and memory estimates used by the runtime-profile calculator.

Formulas (docs/research/models.md section 5, verified 2026-12-15)::

    M_total   ≈ M_weights + M_kv + M_overhead
    M_weights = Σ size of the weight files                  (exact, preferred)
              ≈ P x bpw / 8                                 (from the parameter count)
    M_kv      = 2 x n_kv_heads x d_head x s_kv x B x [L_full x T + L_sliding x min(T, W)]
    M_kv(MLA) ≈ L x (kv_lora_rank + qk_rope_head_dim) x T x B x s_kv

Every number produced here is an **estimate** (label E in models.md): runtimes allocate memory
their own way and some attention variants are not modeled.

:class:`ModelSpec` is decoupled from the models module: :meth:`ModelSpec.from_any` accepts a
``ModelSpec``, a mapping, or any object with catalog-like attributes (``CatalogEntry``,
``ModelSelection``) and tolerates missing fields.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.tuning.facts import GIB, MIB

# Bits per weight, upper bound of the range in models.md §5.2 (ggml block layouts).
BITS_PER_WEIGHT: Mapping[str, float] = {
    "F16": 16.0,
    "BF16": 16.0,
    "Q8_0": 8.5,
    "Q6_K": 6.5625,
    "Q5_K_M": 5.8,  # mix (E)
    "Q4_K_M": 5.0,  # mix (E)
    "FP8": 8.25,  # + scales (E)
}
GGUF_LADDER: tuple[str, ...] = ("Q8_0", "Q6_K", "Q5_K_M", "Q4_K_M")
"""Quantizations tried for GGUF runtimes, highest quality first. F16 is only used when
requested: token generation reads every weight per token, so F16 moves twice the bytes of
Q8_0 for a quality difference models.md does not quantify."""

KV_BYTES: Mapping[str, float] = {"f16": 2.0, "q8_0": 34 / 32, "fp8": 1.0}
"""Bytes per KV element (q8_0 = 34 B per block of 32, ggml-common.h)."""

# Runtime overhead rule of thumb (models.md §5.6, E, low confidence): CUDA context and
# libraries 0.3-1 GiB per GPU + compute buffers 256 MiB-2 GiB.
OVERHEAD_PER_GPU = int(1.5 * GIB)
OVERHEAD_CPU = 1 * GIB
OS_RESERVE = 4 * GIB
"""RAM left to the OS and the other services on CPU/unified-memory hosts (E)."""

_QUANT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(BF16|F16|Q8_0|Q6_K|Q5_K_M|Q4_K_M|Q5_K_S|Q4_K_S|Q4_0|Q3_K_M|"
    r"IQ\d_[A-Z0-9_]+)(?![A-Za-z0-9])"
)


def _get(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _pos_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


@dataclass(frozen=True)
class ModelSpec:
    id: str
    parameters: int | None = None
    layers: int | None = None
    attention_heads: int | None = None
    kv_heads: int | None = None
    head_dim: int | None = None
    full_layers: int | None = None
    """Layers whose KV grows with the context (default: all layers)."""
    sliding_layers: int = 0
    sliding_window: int | None = None
    mla_width: int | None = None
    """``kv_lora_rank + qk_rope_head_dim`` for MLA models."""
    max_context: int | None = None
    quant_sizes: Mapping[str, int] = field(default_factory=dict)
    """GGUF quantization -> exact bytes of its weight files."""
    requested_quant: str | None = None
    requested_context: int | None = None
    runtime: str | None = None

    # -- construction ----------------------------------------------------------------------
    @classmethod
    def from_any(cls, obj: Any) -> ModelSpec:
        if isinstance(obj, ModelSpec):
            return obj
        if isinstance(obj, str):
            return cls(id=obj)
        arch = _get(obj, "architecture")
        layers = _pos_int(_get(arch, "num_hidden_layers")) if arch is not None else None
        heads = _pos_int(_get(arch, "num_attention_heads")) if arch is not None else None
        kv_heads = _pos_int(_get(arch, "num_key_value_heads")) if arch is not None else None
        head_dim = _pos_int(_get(arch, "head_dim")) if arch is not None else None
        hidden = _pos_int(_get(arch, "hidden_size")) if arch is not None else None
        if head_dim is None and hidden and heads:
            head_dim = hidden // heads
        full, sliding, window, mla = layers, 0, None, None
        if arch is not None:
            # Largest per-layer-type geometry = upper bound (models.md §5.3).
            g_kv = _pos_int(_get(arch, "num_global_key_value_heads"))
            g_hd = _pos_int(_get(arch, "global_head_dim"))
            kv_heads = max(kv_heads or 0, g_kv or 0) or kv_heads
            head_dim = max(head_dim or 0, g_hd or 0) or head_dim
            rank = _pos_int(_get(arch, "kv_lora_rank"))
            if rank:
                mla = rank + (_pos_int(_get(arch, "qk_rope_head_dim")) or 0)
            types = _get(arch, "layer_types")
            if isinstance(types, (list, tuple)) and types:
                full = sum(1 for t in types if t in ("full_attention", "attention", "global"))
                sliding = sum(
                    1 for t in types if "sliding" in str(t) or t in ("local", "chunked_attention")
                )
                window = _pos_int(_get(arch, "sliding_window"))
                if sliding and window is None:
                    full, sliding = full + sliding, 0
            elif isinstance(_get(arch, "hybrid_override_pattern"), str):
                full = str(_get(arch, "hybrid_override_pattern")).count("*")
        quant_sizes: dict[str, int] = {}
        explicit = _get(obj, "quant_sizes")
        if isinstance(explicit, Mapping):
            quant_sizes.update({str(k).upper(): int(v) for k, v in explicit.items()})
        for item in _get(obj, "files") or []:
            path = str(_get(item, "path") or "")
            size = _pos_int(_get(item, "size"))
            if not path.lower().endswith(".gguf") or size is None:
                continue
            match = _QUANT_RE.search(path.rsplit("/", 1)[-1])
            if match and "mmproj" not in path.lower():
                key = match.group(1).upper()
                quant_sizes[key] = quant_sizes.get(key, 0) + size
        ctx_len = _pos_int(_get(obj, "context_length"))
        max_ctx = _pos_int(_get(obj, "max_context")) or (
            _pos_int(_get(arch, "max_position_embeddings")) if arch is not None else None
        )
        if ctx_len and max_ctx:
            max_ctx = min(ctx_len, max_ctx)
        return cls(
            id=str(_get(obj, "id") or _get(obj, "name") or "unknown"),
            parameters=_pos_int(_get(obj, "parameters")),
            layers=layers or _pos_int(_get(obj, "layers")),
            attention_heads=heads or _pos_int(_get(obj, "attention_heads")),
            kv_heads=kv_heads or _pos_int(_get(obj, "kv_heads")),
            head_dim=head_dim or _pos_int(_get(obj, "head_dim")),
            full_layers=full if full is not None else _pos_int(_get(obj, "layers")),
            sliding_layers=sliding,
            sliding_window=window,
            mla_width=mla,
            max_context=max_ctx or ctx_len,
            quant_sizes=quant_sizes,
            requested_quant=(
                str(_get(obj, "quantization")).upper() if _get(obj, "quantization") else None
            ),
            requested_context=_pos_int(_get(obj, "requested_context")),
            runtime=_get(obj, "runtime") if isinstance(_get(obj, "runtime"), str) else None,
        )

    # -- estimates -------------------------------------------------------------------------
    @property
    def known(self) -> bool:
        return self.parameters is not None or bool(self.quant_sizes)

    @property
    def kv_known(self) -> bool:
        if self.mla_width and self.layers:
            return True
        return bool(self.full_layers and self.kv_heads and self.head_dim)

    def weights_bytes(self, quant: str) -> int | None:
        quant = quant.upper()
        if quant in self.quant_sizes:
            return self.quant_sizes[quant]
        bpw = BITS_PER_WEIGHT.get(quant)
        if bpw is None or self.parameters is None:
            return None
        return int(self.parameters * bpw / 8)

    def kv_bytes(self, tokens: int, sequences: int = 1, kv_type: str = "f16") -> int | None:
        """KV cache for ``sequences`` x ``tokens`` (None when geometry is unknown)."""
        s_kv = KV_BYTES.get(kv_type, 2.0)
        if self.mla_width and self.layers:
            return int(self.layers * self.mla_width * tokens * sequences * s_kv)
        if not self.kv_known:
            return None
        kv_heads, head_dim, full = self.kv_heads or 0, self.head_dim or 0, self.full_layers or 0
        cells = full * tokens
        if self.sliding_layers:
            cells += self.sliding_layers * min(tokens, self.sliding_window or tokens)
        return int(2 * kv_heads * head_dim * s_kv * sequences * cells)

    def available_quants(self) -> tuple[str, ...]:
        if self.quant_sizes:
            return tuple(q for q in GGUF_LADDER if q in self.quant_sizes)
        return GGUF_LADDER if self.parameters is not None else ()


def specs_from(models: Iterable[Any] | None) -> list[ModelSpec]:
    return [ModelSpec.from_any(m) for m in models or ()]


def resolve_models(paths: Any, selections: Iterable[Any]) -> list[ModelSpec]:
    """Resolve ``ModelSelection``/ids against the local catalog when it is available.

    Unknown ids are kept as bare specs (their estimates are then reported as unknown).
    """
    selections = list(selections)
    catalog: Any = None
    try:
        from local_ai_infra.models.catalog import load_catalog  # noqa: PLC0415 - optional

        catalog = load_catalog(paths)
    except (ImportError, OSError, ValueError, LocalAIError):
        catalog = None
    out: list[ModelSpec] = []
    for sel in selections:
        model_id = sel if isinstance(sel, str) else str(_get(sel, "id"))
        entry = catalog.find(model_id) if catalog is not None else None
        spec = ModelSpec.from_any(entry) if entry is not None else ModelSpec(id=model_id)
        if not isinstance(sel, str):
            quant = _get(sel, "quantization")
            ctx_len = _pos_int(_get(sel, "context_length"))
            runtime = _get(sel, "runtime")
            spec = ModelSpec(
                **{
                    **spec.__dict__,
                    "requested_quant": str(quant).upper() if quant else spec.requested_quant,
                    "requested_context": ctx_len or spec.requested_context,
                    "runtime": runtime if isinstance(runtime, str) else spec.runtime,
                },
            )
        out.append(spec)
    return out


def mib(value: int) -> int:
    return value // MIB
