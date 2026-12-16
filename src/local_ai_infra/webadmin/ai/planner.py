"""Memory planner: :mod:`local_ai_infra.models.estimator` for interactive what-if questions.

Inputs: a catalog model (or a custom geometry), quantization, context per sequence,
parallel sequences, K and V cache types, the GPUs (from the live snapshot or the
inventory) and the runtime's memory model:

* llama.cpp / Ollama: weights + KV for ``context x parallel`` tokens + overhead, split over
  the GPUs in proportion to their memory (layer split) or on one GPU (split mode none);
* vLLM: pre-allocates ``gpu_memory_utilization`` of each GPU; the plan checks that weights
  (split by tensor parallelism) fit and how many full-length sequences the KV pool holds.

Always an **estimate, not a guarantee** (estimator docstring); the verdict keeps the
configured safety margin (``models.vram_safety_margin``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from local_ai_infra.i18n import N_, gettext, translate_known
from local_ai_infra.models import estimator
from local_ai_infra.models.schema import Architecture, CatalogEntry, Source

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext

GIB = estimator.GIB
KV_BYTES: dict[str, float] = {
    **estimator.KV_BYTES,
    "f8_e4m3": 1.0,
    "q4_1": 0.625,
    "q5_0": 0.6875,
    "q5_1": 0.75,
    "iq4_nl": 0.5625,
    "auto": 2.0,
    "bfloat16": 2.0,
    "float16": 2.0,
    "fp8_e4m3": 1.0,
    "fp8_e5m2": 1.0,
}


@dataclass(frozen=True)
class Gpu:
    index: int
    name: str
    memory: int
    used: int | None = None


@dataclass
class PlanInput:
    model_id: str | None = None
    runtime: str = "llama.cpp"
    quantization: str | None = None
    context: int = 8192
    parallel: int = 1
    kv_k: str = "f16"
    kv_v: str = "f16"
    split: str = "layer"
    """``layer`` (all GPUs), ``none`` (main GPU only)."""
    main_gpu: int = 0
    gpu_util: float = 0.9
    tensor_parallel: int = 1
    margin: float = 0.10
    params_b: float | None = None
    layers: int | None = None
    kv_heads: int | None = None
    head_dim: int | None = None
    gpu_indexes: tuple[int, ...] | None = None


@dataclass
class Plan:
    input: PlanInput
    model: str
    weights: tuple[int, int]
    kv: int
    overhead: tuple[int, int]
    low: int
    high: int
    gpus: list[dict[str, Any]] = field(default_factory=list)
    verdict: str = "unknown"
    """``fits``, ``tight`` (fits without the margin), ``does-not-fit``, ``unknown``."""
    notes: list[str] = field(default_factory=list)
    """English notes (JSON API); :meth:`display_notes` gives them in the UI language."""
    kv_per_token: float | None = None
    max_sequences: int | None = None
    messages: list[tuple[str, dict[str, Any], bool]] = field(default_factory=list)
    """``(msgid, params, own)`` of each note: ``own`` = a catalog message of this module,
    else an estimator note (shared module, translated only when it is a catalog key)."""

    def note(self, msgid: str, /, **params: Any) -> None:
        self.notes.append(msgid % params if params else msgid)
        self.messages.append((msgid, params, True))

    def add_notes(self, texts: Sequence[str]) -> None:
        self.notes += list(texts)
        self.messages += [(t, {}, False) for t in texts]

    def display_notes(self) -> list[str]:
        return [gettext(m, **p) if own else translate_known(m) for m, p, own in self.messages]

    def to_dict(self, *, display: bool = False) -> dict[str, Any]:
        """``display``: notes in the UI language (pages); English for the JSON API."""
        return {
            "model": self.model,
            "runtime": self.input.runtime,
            "weights_bytes": list(self.weights),
            "kv_cache_bytes": self.kv,
            "overhead_bytes": list(self.overhead),
            "low_bytes": self.low,
            "high_bytes": self.high,
            "verdict": self.verdict,
            "gpus": self.gpus,
            "notes": self.display_notes() if display else list(self.notes),
            "kv_bytes_per_token": self.kv_per_token,
            "max_full_length_sequences": self.max_sequences,
            "is_estimate": True,
            "disclaimer": "estimate, not a guarantee",
        }


def load_entry(ctx: AppContext, model_id: str | None) -> CatalogEntry | None:
    if not model_id:
        return None
    from local_ai_infra.models.catalog import load_catalog  # noqa: PLC0415

    try:
        catalog = load_catalog(ctx.paths)
    except Exception:  # noqa: BLE001 - a broken catalog must not break the page
        return None
    return catalog.find(model_id)


def catalog_choices(ctx: AppContext) -> list[dict[str, Any]]:
    from local_ai_infra.models.catalog import load_catalog  # noqa: PLC0415

    try:
        catalog = load_catalog(ctx.paths)
    except Exception:  # noqa: BLE001
        return []
    return [
        {
            "id": e.id,
            "name": e.name,
            "quants": estimator.gguf_quants(e) or e.quantizations or [],
            "context": e.context_length,
            "parameters": e.parameters,
        }
        for e in catalog
    ]


def gpus_from(snapshot: Mapping[str, Any] | None, inventory: Mapping[str, Any] | None) -> list[Gpu]:
    out: list[Gpu] = []
    for g in (snapshot or {}).get("gpus", []) or []:
        total = g.get("mem_total")
        if total:
            out.append(
                Gpu(
                    int(g.get("index", len(out))),
                    str(g.get("name", "GPU")),
                    int(total),
                    int(g["mem_used"]) if g.get("mem_used") is not None else None,
                )
            )
    if out:
        return out
    inv = (inventory or {}).get("inventory") or inventory or {}
    for i, g in enumerate(inv.get("gpus", []) or []):
        total = g.get("memory_bytes") or g.get("vram_bytes")
        if total:
            out.append(Gpu(i, str(g.get("name") or g.get("model") or "GPU"), int(total)))
    return out


def _entry_for(inp: PlanInput, entry: CatalogEntry | None) -> tuple[CatalogEntry, list[str]]:
    notes: list[str] = []
    arch_override = {
        k: v
        for k, v in {
            "num_hidden_layers": inp.layers,
            "num_key_value_heads": inp.kv_heads,
            "num_attention_heads": inp.kv_heads,
            "head_dim": inp.head_dim,
        }.items()
        if v
    }
    if entry is None:
        # Not a catalog record (no provenance): built without validation, used only by the
        # estimator, never stored.
        entry = CatalogEntry.model_construct(
            id="custom",
            name="Custom model",
            organization="-",
            category="llm",
            source=Source.model_construct(hf_repo="custom/custom"),
            retrieved_at="1970-01-01T00:00:00Z",
            parameters=int((inp.params_b or 0) * 1e9) or None,
            context_length=inp.context,
            architecture=None,
            quantizations=None,
            files=None,
            formats=None,
            repo_weights_bytes=None,
            active_parameters=None,
        )
        notes.append(N_("custom model: weights from the parameter count and quantization"))
    update: dict[str, Any] = {}
    if inp.params_b and entry.id != "custom":
        update["parameters"] = int(inp.params_b * 1e9)
    if arch_override:
        base = entry.architecture.model_dump() if entry.architecture else {}
        if base.get("num_attention_heads"):
            arch_override.pop("num_attention_heads", None)
        update["architecture"] = Architecture.model_validate({**base, **arch_override})
        notes.append(N_("attention geometry entered by hand"))
    return (entry.model_copy(update=update) if update else entry), notes


def plan(inp: PlanInput, entry: CatalogEntry | None, gpus: Sequence[Gpu]) -> Plan:
    model, notes = _entry_for(inp, entry)
    parallel = max(1, inp.parallel)
    est = estimator.estimate_memory(
        model,
        quantization=inp.quantization,
        context=inp.context,
        batch=parallel,
        kv_cache_type="f16",
    )
    scale = (KV_BYTES.get(inp.kv_k, 2.0) + KV_BYTES.get(inp.kv_v, 2.0)) / 2 / 2.0
    kv = int(est.kv_cache * scale)
    low = est.weights[0] + kv + est.overhead[0]
    high = est.weights[1] + kv + est.overhead[1]
    result = Plan(inp, model.id, est.weights, kv, est.overhead, low, high)
    for msgid in notes:
        result.note(msgid)
    result.add_notes(list(est.notes))
    tokens = max(1, inp.context * parallel)
    result.kv_per_token = kv / tokens if kv else None
    if est.weights_source == "unknown":
        result.verdict = "unknown"
        result.note(N_("weights size unknown: refresh the catalog or enter a parameter count"))
        return result
    chosen = [g for g in gpus if inp.gpu_indexes is None or g.index in inp.gpu_indexes]
    if not chosen:
        result.verdict = "unknown"
        result.note(N_("no GPU memory information: CPU inference or inventory missing"))
        return result
    if inp.runtime == "vllm":
        _plan_vllm(result, inp, chosen, kv)
    else:
        _plan_split(result, inp, chosen)
    return result


def _plan_split(result: Plan, inp: PlanInput, gpus: Sequence[Gpu]) -> None:
    if inp.split == "none":
        gpus = [g for g in gpus if g.index == inp.main_gpu] or list(gpus[:1])
    total = sum(g.memory for g in gpus)
    worst = "fits"
    for g in gpus:
        share = g.memory / total
        need = int(result.high * share)
        usable = int(g.memory * (1 - inp.margin))
        verdict = "fits" if need <= usable else ("tight" if need <= g.memory else "does-not-fit")
        worst = _worse(worst, verdict)
        result.gpus.append(
            {
                "index": g.index,
                "name": g.name,
                "memory": g.memory,
                "need": need,
                "usable": usable,
                "verdict": verdict,
            }
        )
    result.verdict = worst
    if worst == "does-not-fit":
        result.note(
            N_(
                "does not fit in VRAM: lower the context, the parallel slots, "
                "quantize the KV cache or offload layers to the CPU (slower)"
            )
        )


def _plan_vllm(result: Plan, inp: PlanInput, gpus: Sequence[Gpu], kv: int) -> None:
    tp = max(1, min(inp.tensor_parallel, len(gpus)))
    used = list(gpus[:tp])
    worst = "fits"
    pool_total = 0
    for g in used:
        budget = int(g.memory * inp.gpu_util)
        weights = int(result.weights[1] / tp) + result.overhead[1]
        pool = budget - weights
        pool_total += max(0, pool)
        verdict = "fits" if pool > kv / tp else ("tight" if pool > 0 else "does-not-fit")
        worst = _worse(worst, verdict)
        result.gpus.append(
            {
                "index": g.index,
                "name": g.name,
                "memory": g.memory,
                "need": weights + int(kv / tp),
                "usable": budget,
                "verdict": verdict,
            }
        )
    result.verdict = worst
    if result.kv_per_token:
        per_seq = result.kv_per_token * inp.context
        result.max_sequences = int(pool_total // per_seq) if per_seq else None
    result.note(
        N_(
            "vLLM pre-allocates %(pct)d%% of each GPU; the KV pool is what remains "
            "after weights and overhead (shared by all sequences, paged)."
        ),
        pct=round(inp.gpu_util * 100),
    )
    if tp < inp.tensor_parallel:
        result.note(
            N_("only %(count)d GPU(s) available for tensor parallel size %(size)d"),
            count=len(gpus),
            size=inp.tensor_parallel,
        )


def _worse(a: str, b: str) -> str:
    order = {"fits": 0, "tight": 1, "unknown": 2, "does-not-fit": 3}
    return a if order[a] >= order[b] else b


def suggested_params(inp: PlanInput) -> dict[str, str]:
    """Runtime parameter values matching the plan (link to the parameter editor)."""
    if inp.runtime == "vllm":
        return {
            "max_model_len": str(inp.context),
            "max_num_seqs": str(inp.parallel),
            "gpu_memory_utilization": f"{inp.gpu_util:.2f}",
            "tensor_parallel_size": str(inp.tensor_parallel),
            "kv_cache_dtype": inp.kv_k if inp.kv_k in ("fp8", "fp8_e4m3", "fp8_e5m2") else "auto",
        }
    if inp.runtime == "ollama":
        kv = inp.kv_k if inp.kv_k in ("f16", "q8_0", "q4_0") else "f16"
        return {
            "context_length": str(inp.context),
            "num_parallel": str(inp.parallel),
            "kv_cache_type": kv,
        }
    return {
        "ctx_size": str(inp.context * inp.parallel),
        "parallel": str(inp.parallel),
        "cache_type_k": inp.kv_k,
        "cache_type_v": inp.kv_v,
        "split_mode": inp.split,
    }


def input_from(values: Mapping[str, Any], runtime: str, margin: float) -> PlanInput:
    """PlanInput from typed runtime parameters (impact estimate of the parameter editor)."""
    inp = PlanInput(runtime=runtime, margin=margin)
    if runtime == "llama.cpp":
        parallel = values.get("parallel") or 1
        inp.parallel = parallel if parallel > 0 else 1
        ctx = values.get("ctx_size") or 0
        inp.context = max(256, int(ctx / inp.parallel)) if ctx else 8192
        inp.kv_k = values.get("cache_type_k") or "f16"
        inp.kv_v = values.get("cache_type_v") or "f16"
        inp.split = "none" if values.get("split_mode") == "none" else "layer"
        inp.main_gpu = values.get("main_gpu") or 0
    elif runtime == "vllm":
        inp.context = values.get("max_model_len") or 8192
        inp.parallel = values.get("max_num_seqs") or 1
        inp.kv_k = inp.kv_v = values.get("kv_cache_dtype") or "auto"
        inp.gpu_util = values.get("gpu_memory_utilization") or 0.9
        inp.tensor_parallel = values.get("tensor_parallel_size") or 1
    else:
        inp.context = values.get("context_length") or 4096
        inp.parallel = values.get("num_parallel") or 1
        inp.kv_k = inp.kv_v = values.get("kv_cache_type") or "f16"
    return inp


__all__ = [
    "Gpu",
    "Plan",
    "PlanInput",
    "catalog_choices",
    "gpus_from",
    "input_from",
    "load_entry",
    "plan",
    "suggested_params",
]
