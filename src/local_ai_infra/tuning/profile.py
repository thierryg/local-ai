"""Runtime parameter recommendations (the biggest single win of tuning).

:func:`recommend_runtime_profile` turns host facts, settings and the selected models into a
:class:`RuntimeProfile` per runtime: command-line arguments, environment variables, per-model
preset values and notes. The runtimes module consumes it through
``Runtime.apply_profile(profile)`` (``.args``, ``.env``, ``.notes``), which re-validates every
value (a profile can never change binding, authentication or remote-code settings).

All sizes are **estimates** (docs/research/models.md §5, formulas in
:mod:`local_ai_infra.tuning.models`). Flags and variables were checked on 2026-12-15 against:

* llama.cpp ``tools/server/README.md`` (master): ``-t/--threads``, ``-tb/--threads-batch``,
  ``-fa/--flash-attn [on|off|auto]`` (default auto), ``-ctk/-ctv`` (f16 default, q8_0...),
  ``-np/--parallel`` (-1 auto), ``-c/--ctx-size`` (0 = from model), ``-ngl/--gpu-layers``
  (auto default, ``all``), ``--fit`` (on by default, 1024 MiB target margin),
  ``--numa distribute|isolate|numactl``, ``-lm/--load-mode`` (auto, none, mmap, mlock,
  mmap+mlock, dio), ``--models-max`` (default 4), ``--models-memory-margin`` (MiB, 0 = off);
  "model instances inherit both command line arguments and environment variables from the
  router server".
* vLLM engine args (stable docs): ``--gpu-memory-utilization`` (default 0.92, or 1.0 with
  the extensible KV cache), ``--max-model-len``, ``--max-num-seqs``,
  ``--tensor-parallel-size``, ``--kv-cache-dtype`` (auto, fp8, fp8_e4m3, fp8_e5m2...),
  ``--enable-prefix-caching``; quantization hardware table (FP8 W8A8: Ada, Hopper, AMD;
  AWQ: Turing+; GPTQ: Volta+); FP8 KV cache: fp8_e4m3 on CUDA 11.8+ and ROCm.
* Ollama ``envconfig/config.go`` (main) and FAQ: ``OLLAMA_FLASH_ATTENTION``,
  ``OLLAMA_KV_CACHE_TYPE`` (f16/q8_0/q4_0; needs Flash Attention), ``OLLAMA_NUM_PARALLEL``,
  ``OLLAMA_MAX_LOADED_MODELS``, ``OLLAMA_KEEP_ALIVE``, ``OLLAMA_CONTEXT_LENGTH``; memory
  scales with parallel requests x context length.
* CUDA C++ Programming Guide, "CUDA Environment Variables": ``CUDA_DEVICE_ORDER=PCI_BUS_ID``
  makes CUDA device indices follow PCI bus order (same order as nvidia-smi).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from local_ai_infra.settings import Settings
from local_ai_infra.tuning.facts import GIB, MIB, GpuFact, HostFacts
from local_ai_infra.tuning.models import (
    OS_RESERVE,
    OVERHEAD_CPU,
    OVERHEAD_PER_GPU,
    ModelSpec,
    specs_from,
)

MIN_CONTEXT = 4096
"""Smallest context the calculator will cap a model to before declaring it does not fit."""


@dataclass(frozen=True)
class Budget:
    """Memory available to model weights + KV cache (after margins and overheads, E)."""

    vram: int
    """Usable dedicated GPU memory over all usable discrete GPUs (0 = none)."""
    ram: int | None
    """Usable host RAM (``None`` = unknown)."""
    gpus: int
    gpu_memory_min: int
    margin: float

    @property
    def device(self) -> str:
        return "gpu" if self.vram > 0 else "cpu"

    @property
    def primary(self) -> int | None:
        return self.vram if self.vram > 0 else self.ram


def compute_budget(facts: HostFacts, settings: Settings) -> Budget:
    margin = settings.models.vram_safety_margin
    gpus = facts.discrete_gpus
    vram = 0
    for gpu in gpus:
        vram += max(0, int((gpu.memory_bytes or 0) * (1 - margin)) - OVERHEAD_PER_GPU)
    ram: int | None = None
    if facts.effective_memory is not None:
        ram = int(facts.effective_memory * (1 - margin)) - OS_RESERVE
        if not gpus:
            ram -= OVERHEAD_CPU
        ram = max(0, ram)
    return Budget(
        vram=vram,
        ram=ram,
        gpus=len(gpus),
        gpu_memory_min=min((g.memory_bytes or 0 for g in gpus), default=0),
        margin=margin,
    )


@dataclass(frozen=True)
class ModelPlan:
    """Per-model recommendation (all sizes are estimates)."""

    model_id: str
    runtime: str
    fit: str
    """``gpu`` (fits VRAM), ``gpu+cpu`` (partial offload), ``cpu`` (RAM), ``no-fit``,
    ``unknown`` (model geometry unknown)."""
    quantization: str | None = None
    context_per_slot: int | None = None
    slots: int = 1
    kv_cache_type: str = "f16"
    weights_bytes: int | None = None
    kv_bytes: int | None = None
    budget_bytes: int | None = None
    gpu_layers: str | None = None
    warnings: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()
    is_estimate: bool = True

    @property
    def total_bytes(self) -> int | None:
        if self.weights_bytes is None:
            return None
        return self.weights_bytes + (self.kv_bytes or 0)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["total_bytes"] = self.total_bytes
        return data


@dataclass
class RuntimeProfile:
    """Recommended configuration of one runtime. Values are estimates, not guarantees."""

    runtime: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    per_model: dict[str, dict[str, str]] = field(default_factory=dict)
    """Model id -> per-model values (llama.cpp preset keys = long option names; vLLM
    per-unit arguments)."""
    settings_overrides: dict[str, Any] = field(default_factory=dict)
    """Dotted settings keys the installer should set (e.g. router ``models_max``)."""
    models: list[ModelPlan] = field(default_factory=list)
    is_estimate: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime": self.runtime,
            "args": list(self.args),
            "env": dict(self.env),
            "notes": list(self.notes),
            "per_model": {k: dict(v) for k, v in self.per_model.items()},
            "settings_overrides": dict(self.settings_overrides),
            "models": [m.to_dict() for m in self.models],
            "is_estimate": self.is_estimate,
        }


# -- shared math --------------------------------------------------------------------------------


def target_context(spec: ModelSpec, settings: Settings) -> int:
    if spec.requested_context:
        return spec.requested_context
    cap = settings.clients.max_context_tokens
    return min(spec.max_context, cap) if spec.max_context else cap


def thread_count(facts: HostFacts) -> int | None:
    """One thread per physical core (per pinned NUMA node when pinned)."""
    if facts.state.numa_pinned_node is not None and (facts.numa_nodes or 1) > 1:
        return facts.cores_per_numa_node
    return facts.physical_cores


def _fits(
    spec: ModelSpec, quant: str, ctx: int, slots: int, *, kv: str, budget: int
) -> tuple[int, int] | None:
    weights = spec.weights_bytes(quant)
    if weights is None:
        return None
    kv_bytes = spec.kv_bytes(ctx, slots, kv) or 0
    return (weights, kv_bytes) if weights + kv_bytes <= budget else None


def _alternatives(spec: ModelSpec) -> tuple[str, ...]:
    return (
        "choose a smaller variant of the model family",
        "use a more aggressive quantization (Q3_K_M / IQ-quants) if available",
        "reduce the context length (models.context_length)",
        "add GPU memory or RAM; partial CPU offload is slow but works when VRAM+RAM suffice",
    )


def plan_gguf_model(
    spec: ModelSpec, facts: HostFacts, settings: Settings, budget: Budget, runtime: str
) -> ModelPlan:
    """Pick quantization, KV type, slots and context for a GGUF runtime (llama.cpp/Ollama)."""
    quants: Sequence[str] = (
        (spec.requested_quant,) if spec.requested_quant else spec.available_quants()
    )
    target = target_context(spec, settings)
    primary = budget.primary
    if not quants or primary is None:
        reason = (
            "model size unknown (no parameter count or file sizes)"
            if not quants
            else "host memory unknown"
        )
        return ModelPlan(
            spec.id,
            runtime,
            "unknown",
            context_per_slot=target,
            warnings=(reason + ": nothing estimated",),
        )
    warnings: list[str] = []
    if not spec.kv_known:
        warnings.append("attention geometry unknown: KV cache not included in the estimate")
    on_gpu = budget.vram > 0
    fit_label = "gpu" if on_gpu else "cpu"
    max_slots = 4 if on_gpu else 1
    for quant in quants:
        for kv in ("f16", "q8_0"):
            for slots in range(max_slots, 0, -1):
                found = _fits(spec, quant, target, slots, kv=kv, budget=primary)
                if found:
                    return ModelPlan(
                        spec.id,
                        runtime,
                        fit_label,
                        quant,
                        target,
                        slots,
                        kv,
                        found[0],
                        found[1],
                        primary,
                        "all" if on_gpu else None,
                        tuple(warnings),
                    )
    # Cap the context with the most compact settings.
    quant = quants[-1]
    ctx = target // 2
    while ctx >= MIN_CONTEXT:
        found = _fits(spec, quant, ctx, 1, kv="q8_0", budget=primary)
        if found:
            warnings.append(f"context capped to {ctx} tokens (target {target}) to fit")
            return ModelPlan(
                spec.id,
                runtime,
                fit_label,
                quant,
                ctx,
                1,
                "q8_0",
                found[0],
                found[1],
                primary,
                "all" if on_gpu else None,
                tuple(warnings),
            )
        ctx //= 2
    weights = spec.weights_bytes(quant) or 0
    kv_bytes = spec.kv_bytes(target, 1, "q8_0") or 0
    if on_gpu and budget.ram is not None and weights + kv_bytes <= budget.vram + budget.ram:
        layers = spec.layers or 0
        room = max(0, budget.vram - kv_bytes)
        ngl = min(layers, int(layers * room / weights)) if weights and layers else None
        warnings.append("does not fit in VRAM: partial CPU offload (much slower generation)")
        return ModelPlan(
            spec.id,
            runtime,
            "gpu+cpu",
            quant,
            target,
            1,
            "q8_0",
            weights,
            kv_bytes,
            budget.vram + budget.ram,
            f"{ngl} (estimate; --fit adjusts)" if ngl is not None else "auto",
            tuple(warnings),
            _alternatives(spec),
        )
    warnings.append(
        f"won't fit: needs ~{(weights + kv_bytes) / GIB:.1f} GiB at {quant}, "
        f"budget {primary / GIB:.1f} GiB"
    )
    return ModelPlan(
        spec.id,
        runtime,
        "no-fit",
        quant,
        target,
        1,
        "q8_0",
        weights,
        kv_bytes,
        primary,
        None,
        tuple(warnings),
        _alternatives(spec),
    )


def _router_models_max(plans: Sequence[ModelPlan], budget: Budget, configured: int) -> int | None:
    sizes = sorted(p.total_bytes for p in plans if p.fit in ("gpu", "cpu") and p.total_bytes)
    primary = budget.primary
    if not sizes or primary is None:
        return None
    used, count = 0, 0
    for size in sizes:
        if used + size > primary:
            break
        used += size
        count += 1
    return max(1, min(count, configured if configured > 0 else count))


# -- llama.cpp ----------------------------------------------------------------------------------


def _llama_profile(
    facts: HostFacts, settings: Settings, specs: Sequence[ModelSpec], budget: Budget
) -> RuntimeProfile:
    profile = RuntimeProfile("llama.cpp")
    threads = thread_count(facts)
    if threads:
        profile.args += ["--threads", str(threads), "--threads-batch", str(threads)]
        profile.notes.append(
            f"threads = {threads} physical cores"
            + (" of the pinned NUMA node" if facts.state.numa_pinned_node is not None else "")
        )
    else:
        profile.notes.append("physical core count unknown: llama.cpp default threads kept")
    if (facts.numa_nodes or 1) > 1:
        mode = "numactl" if facts.state.numa_pinned_node is not None else "distribute"
        profile.args += ["--numa", mode]
    if budget.vram > 0:
        margin_mib = int(budget.gpu_memory_min * budget.margin) // MIB
        if margin_mib > 0:
            profile.args += ["--models-memory-margin", str(margin_mib)]
            profile.notes.append(
                f"router keeps {margin_mib} MiB free per GPU "
                "(models.vram_safety_margin) and unloads LRU models"
            )
    plans = [plan_gguf_model(s, facts, settings, budget, "llama.cpp") for s in specs]
    cpu_path = budget.vram == 0 or any(p.fit == "gpu+cpu" for p in plans)
    if facts.state.memlock_unlimited and cpu_path and plans and budget.ram is not None:
        resident = sum(p.weights_bytes or 0 for p in plans if p.fit in ("cpu", "gpu+cpu"))
        if resident and resident * 1.25 <= budget.ram:
            profile.args += ["--load-mode", "mmap+mlock"]
            profile.notes.append("weights locked in RAM (memory.memlock-llama applied)")
    profile.notes.append(
        "--no-mmap / --load-mode none: slower loads, only useful when "
        "mmap pages are evicted under pressure; not recommended by default"
    )
    profile.notes.append(
        "batch/ubatch kept at llama.cpp defaults (2048/512): change only "
        "after measuring prompt throughput"
    )
    profile.notes.append("--fit (default on) still adjusts unset parameters to device memory")
    for plan in plans:
        profile.models.append(plan)
        if plan.fit in ("unknown", "no-fit") or plan.context_per_slot is None:
            continue
        values = {
            "ctx-size": str(plan.context_per_slot * plan.slots),
            "parallel": str(plan.slots),
        }
        if plan.kv_cache_type != "f16":
            values.update(
                {
                    "cache-type-k": plan.kv_cache_type,
                    "cache-type-v": plan.kv_cache_type,
                    "flash-attn": "on",
                }
            )
        if plan.gpu_layers == "all":
            values["n-gpu-layers"] = "all"
        profile.per_model[plan.model_id] = values
    models_max = _router_models_max(plans, budget, settings.runtimes.llama_cpp.models_max)
    if models_max is not None:
        profile.settings_overrides["runtimes.llama_cpp.models_max"] = models_max
        profile.notes.append(f"router: {models_max} model(s) fit simultaneously (estimate)")
    return profile


# -- Ollama -------------------------------------------------------------------------------------


def _ollama_profile(
    facts: HostFacts, settings: Settings, specs: Sequence[ModelSpec], budget: Budget
) -> RuntimeProfile:
    profile = RuntimeProfile("ollama")
    cfg = settings.runtimes.ollama
    plans = [plan_gguf_model(s, facts, settings, budget, "ollama") for s in specs]
    profile.models = plans
    usable = [p for p in plans if p.fit in ("gpu", "cpu", "gpu+cpu")]
    if any(p.kv_cache_type == "q8_0" for p in usable):
        profile.env["OLLAMA_FLASH_ATTENTION"] = "1"
        profile.env["OLLAMA_KV_CACHE_TYPE"] = "q8_0"
        profile.notes.append("KV cache q8_0 (needs Flash Attention, applies to all models)")
    if usable:
        slots = min(p.slots for p in usable)
        ctx = min(p.context_per_slot or 0 for p in usable)
        profile.env["OLLAMA_NUM_PARALLEL"] = str(slots)
        if ctx:
            profile.env["OLLAMA_CONTEXT_LENGTH"] = str(ctx)
        profile.notes.append("memory scales with OLLAMA_NUM_PARALLEL x context length")
    models_max = _router_models_max(plans, budget, cfg.max_loaded_models)
    profile.env["OLLAMA_MAX_LOADED_MODELS"] = str(models_max or cfg.max_loaded_models)
    profile.env["OLLAMA_KEEP_ALIVE"] = cfg.keep_alive
    return profile


# -- vLLM ---------------------------------------------------------------------------------------


def identical_gpu_group(gpus: Iterable[GpuFact]) -> list[GpuFact]:
    groups = Counter((g.vendor, g.model, g.memory_bytes) for g in gpus)
    if not groups:
        return []
    key, _count = groups.most_common(1)[0]
    return [g for g in gpus if (g.vendor, g.model, g.memory_bytes) == key]


def tensor_parallel_size(gpu_count: int, attention_heads: int | None) -> int:
    """Largest power of two <= ``gpu_count`` that divides the attention heads."""
    tp = 1
    while tp * 2 <= gpu_count and (attention_heads is None or attention_heads % (tp * 2) == 0):
        tp *= 2
    return tp


def vllm_quantization(cc: tuple[int, int] | None, vendor: str) -> str | None:
    """Weight quantization method for this GPU generation (vLLM hardware table)."""
    if vendor == "amd":
        return "fp8"
    if cc is None:
        return None
    if cc >= (8, 9):
        return "fp8"
    if cc >= (7, 5):
        return "awq"
    if cc >= (7, 0):
        return "gptq"
    return None


def _args_to_map(args: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for i, arg in enumerate(args):
        if arg.startswith("--"):
            nxt = args[i + 1] if i + 1 < len(args) else ""
            out[arg] = "" if nxt.startswith("--") else nxt
    return out


def _vllm_profile(  # noqa: PLR0915 - one linear recipe, split would obscure it
    facts: HostFacts, settings: Settings, specs: Sequence[ModelSpec], budget: Budget
) -> RuntimeProfile | None:
    candidates = [g for g in facts.discrete_gpus if g.vendor in ("nvidia", "amd")]
    if not candidates:
        return None
    group = identical_gpu_group(candidates)
    profile = RuntimeProfile("vllm")
    margin = settings.models.vram_safety_margin
    util = round(min(0.95, max(0.5, 1 - margin)), 2)
    gpu = group[0]
    gpu_memory = gpu.memory_bytes or 0
    cc = gpu.cc
    if gpu.vendor == "nvidia":
        profile.env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    if len(group) < len(candidates):
        profile.notes.append(
            f"{len(candidates) - len(group)} GPU(s) differ from the main "
            "group and are not used for tensor parallelism"
        )
    vllm_specs = [s for s in specs if s.runtime in (None, "vllm")]
    for index, spec in enumerate(vllm_specs):
        tp = tensor_parallel_size(len(group), spec.attention_heads)
        pool = int(gpu_memory * util) * tp - OVERHEAD_PER_GPU * tp
        args = [
            "--gpu-memory-utilization",
            f"{util:.2f}",
            "--tensor-parallel-size",
            str(tp),
            "--enable-prefix-caching",
        ]
        warnings: list[str] = []
        if spec.attention_heads is None and len(group) > 1:
            warnings.append("attention heads unknown: tensor parallel size not checked")
        weights = spec.weights_bytes("BF16")
        quant: str | None = None
        if weights is not None and weights > pool * 0.8:
            quant = vllm_quantization(cc, gpu.vendor)
            if quant == "fp8":
                weights = spec.weights_bytes("FP8")
                args += ["--quantization", "fp8"]
                warnings.append(
                    "BF16 weights leave little room for KV: online FP8 "
                    "quantization (Ada/Hopper or newer, AMD)"
                )
            elif quant in ("awq", "gptq"):
                weights = int(spec.parameters * 4.25 / 8) if spec.parameters else None
                warnings.append(
                    f"BF16 too large: select a pre-quantized {quant.upper()} "
                    "checkpoint of this model (vLLM reads its quantization_config)"
                )
        target = target_context(spec, settings)
        kv_dtype = "auto"
        max_len: int | None = None
        seqs: int | None = None
        fit = "unknown"
        if weights is not None and spec.kv_known:
            kv_room = pool - weights
            per_token = spec.kv_bytes(1, 1, "f16") or 1
            tokens = max(0, kv_room) // per_token
            if tokens < target and ((cc is not None and cc >= (8, 9)) or gpu.vendor == "amd"):
                kv_dtype = "fp8_e4m3"
                tokens = max(0, kv_room) // (spec.kv_bytes(1, 1, "fp8") or 1)
            max_len = min(target, tokens // 1024 * 1024)
            if max_len < MIN_CONTEXT:
                fit = "no-fit"
                warnings.append(
                    f"won't fit: ~{tokens} KV tokens after weights "
                    f"({weights / GIB:.1f} GiB) on {tp} GPU(s)"
                )
                max_len = None
            else:
                fit = "gpu"
                seqs = max(1, min(256, tokens // min(max_len, 8192)))
                if max_len < target:
                    warnings.append(f"max_model_len capped to {max_len} (target {target})")
        else:
            warnings.append(
                "model size or attention geometry unknown: vLLM derives "
                "max_model_len from the model and profiles memory at start"
            )
        if max_len:
            args += ["--max-model-len", str(max_len)]
        if seqs:
            args += ["--max-num-seqs", str(seqs)]
        if kv_dtype != "auto":
            args += ["--kv-cache-dtype", kv_dtype]
        profile.models.append(
            ModelPlan(
                spec.id,
                "vllm",
                fit,
                quant or "bf16",
                max_len,
                seqs or 1,
                kv_dtype,
                weights,
                None
                if max_len is None
                else spec.kv_bytes(max_len, 1, "fp8" if kv_dtype != "auto" else "f16"),
                pool,
                f"tp={tp}",
                tuple(warnings),
                _alternatives(spec) if fit == "no-fit" else (),
            )
        )
        profile.per_model[spec.id] = _args_to_map(args)
        if index == 0:
            profile.args = list(args)
    if not vllm_specs:
        tp = tensor_parallel_size(len(group), None)
        profile.args = [
            "--gpu-memory-utilization",
            f"{util:.2f}",
            "--tensor-parallel-size",
            str(tp),
            "--enable-prefix-caching",
        ]
        profile.notes.append(
            "no model selected: tensor parallel size assumes the heads are "
            "divisible; re-run with --model"
        )
    profile.notes.append(f"gpu_memory_utilization = 1 - models.vram_safety_margin = {util:.2f}")
    profile.notes.append(
        "vLLM pre-allocates GPU memory: do not share these GPUs with another runtime"
    )
    if cc is not None and cc >= (10, 0):
        profile.notes.append(
            "NVFP4 checkpoints target Blackwell but are absent from vLLM's "
            "hardware table: not recommended automatically (unverified)"
        )
    return profile


# -- entry point --------------------------------------------------------------------------------


def recommend_runtime_profile(
    facts: HostFacts, settings: Settings, selected_models: Iterable[Any] | None = None
) -> dict[str, RuntimeProfile]:
    """Recommended parameters per runtime (``llama.cpp``, ``ollama`` and, on NVIDIA/AMD
    discrete GPUs, ``vllm``). Every number is an estimate."""
    specs = specs_from(
        selected_models if selected_models is not None else [s.id for s in settings.models.selected]
    )
    budget = compute_budget(facts, settings)
    header = (
        f"estimate: budget {budget.primary / GIB:.1f} GiB on {budget.device}"
        if budget.primary is not None
        else "estimate: host memory unknown"
    )
    gguf_specs = [s for s in specs if s.runtime in (None, "llama.cpp", "ollama")]
    out: dict[str, RuntimeProfile] = {
        "llama.cpp": _llama_profile(
            facts, settings, [s for s in gguf_specs if s.runtime != "ollama"], budget
        ),
        "ollama": _ollama_profile(
            facts, settings, [s for s in gguf_specs if s.runtime != "llama.cpp"], budget
        ),
    }
    vllm = _vllm_profile(facts, settings, specs, budget)
    if vllm is not None:
        out["vllm"] = vllm
    for profile in out.values():
        profile.notes.insert(0, header + f" (safety margin {budget.margin:.0%})")
    return out
