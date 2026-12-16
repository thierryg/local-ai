"""Typed runtime parameters: the catalog behind the console's parameter editor.

Each runtime parameter is described once by a :class:`ParamSpec` (flag or environment
variable, type, range, unit, upstream default, help text, official documentation link,
whether the change needs a restart). From these specs:

* :func:`params_model` builds a **pydantic model** per runtime (``create_model``), so
  validation is server-side, strict and uniform (unknown keys are refused);
* :func:`compile_params` turns validated values into what the existing settings already
  carry -- ``runtimes.<rt>.extra_args`` (re-checked against the runtime's flag allow-list),
  ``runtimes.ollama.env`` and plain setting fields (``models_max``,
  ``gpu_memory_utilization``, ``keep_alive``, ``max_loaded_models``);
* :func:`parse_params` reads them back (typed values + the remaining raw arguments).

Storage is therefore **backward compatible**: a configuration written by the console is an
ordinary ``config.yaml`` that the installer and ``local-ai`` CLI already understand, and a
hand-written ``extra_args`` list is shown as typed values where the flags are known.

A ``None`` value means "not set": the flag is not passed and the runtime's own default
applies. Every runtime flag change needs a restart of the runtime unit (the processes read
their command line and environment at start); :attr:`ParamSpec.restart` says so.

Facts (flag names, ranges, defaults) were checked on 2026-12-15 against the official
documentation of the pinned versions (``config/runtime-versions.toml``); see
``docs/administration/console-coverage.md`` for the sources and the ``unverified`` items.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from local_ai_infra.core.errors import ConfigError, UsageError

RUNTIMES = ("llama.cpp", "vllm", "ollama")
SETTINGS_KEY = {"llama.cpp": "llama_cpp", "vllm": "vllm", "ollama": "ollama"}

GROUPS: tuple[tuple[str, str], ...] = (
    ("memory", "Memory & context"),
    ("parallel", "Parallelism & batching"),
    ("gpu", "GPU placement"),
    ("kv", "KV cache"),
    ("perf", "Performance"),
    ("rope", "Context extension (RoPE / YaRN)"),
    ("template", "Chat template, tools & reasoning"),
    ("spec", "Speculative decoding"),
    ("endpoints", "Endpoints & adapters"),
    ("lora", "LoRA adapters (fine-tuning)"),
    ("scheduler", "Model scheduler"),
)

LLAMA_DOC = "https://github.com/ggml-org/llama.cpp/blob/b12977/tools/server/README.md"
VLLM_DOC = "https://docs.vllm.ai/en/v0.35.0/configuration/engine_args/"
OLLAMA_DOC = "https://github.com/ollama/ollama/blob/v0.40.22/envconfig/config.go"
OLLAMA_FAQ = "https://github.com/ollama/ollama/blob/v0.40.22/docs/faq.mdx"

Kind = Literal["int", "float", "choice", "toggle", "flag", "str"]
Store = Literal["arg", "env", "setting"]


@dataclass(frozen=True)
class ParamSpec:
    key: str
    label: str
    kind: Kind
    group: str
    flag: str
    """Long flag (``store=arg``), environment variable (``env``) or setting field name."""
    store: Store = "arg"
    aliases: tuple[str, ...] = ()
    off_flag: str | None = None
    """``toggle`` only: flag passed for ``off`` (``flag`` is passed for ``on``)."""
    choices: tuple[str, ...] = ()
    ge: float | None = None
    le: float | None = None
    pattern: str | None = None
    unit: str = ""
    default: str = "runtime default"
    help: str = ""
    doc: str = ""
    restart: str = "restart"
    """``restart`` (unit restart), ``live`` (no restart)."""
    verified: bool = True
    estimator: str | None = None
    """Input of the memory estimate fed by this value (``context``, ``parallel``,
    ``kv_k``, ``kv_v``, ``gpu_util``, ``max_seqs``)."""

    @property
    def all_flags(self) -> tuple[str, ...]:
        flags = (self.flag, *self.aliases)
        return (*flags, self.off_flag) if self.off_flag else flags


@dataclass(frozen=True)
class RuntimeParams:
    runtime: str
    specs: tuple[ParamSpec, ...]
    doc: str
    notes: tuple[str, ...] = ()
    by_key: dict[str, ParamSpec] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        self.by_key.update({s.key: s for s in self.specs})

    def groups(self) -> list[tuple[str, str, list[ParamSpec]]]:
        out = []
        for key, title in GROUPS:
            members = [s for s in self.specs if s.group == key]
            if members:
                out.append((key, title, members))
        return out

    def flag_index(self) -> dict[str, ParamSpec]:
        return {f: s for s in self.specs if s.store == "arg" for f in s.all_flags}


_NUM = r"-?[0-9]+(\.[0-9]+)?"
_NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_MODEL_PATH = r"^/[A-Za-z0-9._/-]{1,250}\.gguf$"
KV_TYPES_LLAMA = ("f32", "f16", "bf16", "f8_e4m3", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1")


def _llama(key: str, label: str, kind: Kind, group: str, flag: str, **kw: Any) -> ParamSpec:
    return ParamSpec(key, label, kind, group, flag, doc=kw.pop("doc", LLAMA_DOC), **kw)


def _vllm(key: str, label: str, kind: Kind, group: str, flag: str, **kw: Any) -> ParamSpec:
    return ParamSpec(key, label, kind, group, flag, doc=kw.pop("doc", VLLM_DOC), **kw)


def _ollama(key: str, label: str, kind: Kind, group: str, flag: str, **kw: Any) -> ParamSpec:
    kw.setdefault("store", "env")
    return ParamSpec(key, label, kind, group, flag, doc=kw.pop("doc", OLLAMA_DOC), **kw)


LLAMA_CPP = RuntimeParams(
    "llama.cpp",
    (
        # -- memory & context ------------------------------------------------------------
        _llama(
            "ctx_size",
            "Context size",
            "int",
            "memory",
            "--ctx-size",
            aliases=("-c",),
            ge=0,
            le=4194304,
            unit="tokens",
            default="0 (from the model)",
            help="Total KV context of each model instance; with N parallel slots each "
            "slot gets ctx-size / N tokens. 0 = the model's trained context.",
            estimator="context",
        ),
        _llama(
            "load_mode",
            "Load mode",
            "choice",
            "memory",
            "--load-mode",
            aliases=("-lm",),
            choices=("auto", "none", "mmap", "mlock", "mmap+mlock", "dio"),
            default="auto",
            help="How weights are loaded (replaces --mlock/--no-mmap in this build). mlock "
            "pins weights in RAM (needs LimitMEMLOCK in the unit).",
        ),
        _llama(
            "cache_ram",
            "Prompt cache in RAM",
            "int",
            "memory",
            "--cache-ram",
            ge=-1,
            le=1048576,
            unit="MiB",
            default="8192",
            help="Host-RAM prompt cache shared by the slots (-1 = no limit, 0 = off).",
        ),
        _llama(
            "models_max",
            "Max loaded models (router)",
            "int",
            "memory",
            "models_max",
            store="setting",
            ge=1,
            le=64,
            unit="models",
            default="4",
            help="Router mode: models kept loaded at once (LRU unload beyond).",
        ),
        _llama(
            "models_memory_margin",
            "Router memory margin",
            "int",
            "memory",
            "--models-memory-margin",
            ge=0,
            le=1048576,
            unit="MiB",
            default="0 (off)",
            help="Router mode: memory kept free per device; least recently used models are "
            "unloaded until a new one fits.",
        ),
        _llama(
            "numa",
            "NUMA policy",
            "choice",
            "memory",
            "--numa",
            choices=("distribute", "isolate", "numactl"),
            default="off",
            help="Multi-socket hosts: spread threads over nodes, or keep to one node.",
        ),
        # -- parallelism & batching ----------------------------------------------------------
        _llama(
            "parallel",
            "Parallel slots",
            "int",
            "parallel",
            "--parallel",
            aliases=("-np",),
            ge=-1,
            le=256,
            unit="slots",
            default="-1 (auto)",
            help="Concurrent sequences per model instance (continuous batching shares "
            "the GPU between them).",
            estimator="parallel",
        ),
        _llama(
            "cont_batching",
            "Continuous batching",
            "toggle",
            "parallel",
            "--cont-batching",
            aliases=("-cb",),
            off_flag="--no-cont-batching",
            default="on",
            help="Batch tokens of several slots in the same decode step.",
        ),
        _llama(
            "batch_size",
            "Logical batch size",
            "int",
            "parallel",
            "--batch-size",
            aliases=("-b",),
            ge=1,
            le=131072,
            unit="tokens",
            default="2048",
            help="Maximum tokens submitted per decode call (prompt processing).",
        ),
        _llama(
            "ubatch_size",
            "Physical batch size",
            "int",
            "parallel",
            "--ubatch-size",
            aliases=("-ub",),
            ge=1,
            le=131072,
            unit="tokens",
            default="512",
            help="Tokens processed per compute step; larger is faster for long prompts "
            "but grows the compute buffers.",
        ),
        _llama(
            "threads",
            "Generation threads",
            "int",
            "parallel",
            "--threads",
            aliases=("-t",),
            ge=-1,
            le=1024,
            unit="threads",
            default="-1 (auto)",
            help="CPU threads for generation (CPU or partially offloaded models).",
        ),
        _llama(
            "threads_batch",
            "Batch threads",
            "int",
            "parallel",
            "--threads-batch",
            aliases=("-tb",),
            ge=-1,
            le=1024,
            unit="threads",
            default="= threads",
            help="CPU threads for prompt processing.",
        ),
        _llama(
            "threads_http",
            "HTTP threads",
            "int",
            "parallel",
            "--threads-http",
            ge=-1,
            le=1024,
            unit="threads",
            default="-1 (auto)",
            help="Threads of the HTTP server.",
        ),
        # -- GPU placement --------------------------------------------------------------------
        _llama(
            "n_gpu_layers",
            "GPU layers",
            "str",
            "gpu",
            "--n-gpu-layers",
            aliases=("-ngl", "--gpu-layers"),
            pattern=r"^(auto|all|[0-9]{1,4})$",
            default="auto",
            help="Layers offloaded to the GPU(s): a number, 'all' or 'auto' (fit to free memory).",
        ),
        _llama(
            "split_mode",
            "Multi-GPU split mode",
            "choice",
            "gpu",
            "--split-mode",
            aliases=("-sm",),
            choices=("none", "layer", "row", "tensor"),
            default="layer",
            help="layer: whole layers per GPU (default); row: tensor rows split across "
            "GPUs; tensor: experimental tensor parallelism; none: one GPU only.",
        ),
        _llama(
            "tensor_split",
            "Tensor split",
            "str",
            "gpu",
            "--tensor-split",
            aliases=("-ts",),
            pattern=r"^[0-9]+(\.[0-9]+)?(,[0-9]+(\.[0-9]+)?){0,15}$",
            unit="ratios",
            default="by free memory",
            help="Fraction of the model per GPU, e.g. 3,1.",
        ),
        _llama(
            "main_gpu",
            "Main GPU",
            "int",
            "gpu",
            "--main-gpu",
            aliases=("-mg",),
            ge=0,
            le=63,
            unit="index",
            default="0",
            help="GPU used for split-mode none, or for intermediate results with row.",
        ),
        _llama(
            "cpu_moe",
            "All MoE experts on CPU",
            "flag",
            "gpu",
            "--cpu-moe",
            aliases=("-cmoe",),
            default="off",
            help="Keep every Mixture-of-Experts expert weight in system RAM; attention and "
            "shared layers stay on the GPU. Lets a large MoE model run on a small GPU (lower "
            "tokens/s, much lower VRAM). Ignored by dense models.",
        ),
        _llama(
            "n_cpu_moe",
            "MoE layers on CPU",
            "int",
            "gpu",
            "--n-cpu-moe",
            aliases=("-ncmoe",),
            ge=0,
            le=1024,
            unit="layers",
            default="0",
            help="Keep the MoE expert weights of the first N layers in system RAM. Raise it "
            "until the model fits in VRAM; lower = faster. Partial form of --cpu-moe.",
        ),
        _llama(
            "n_cpu_ffn",
            "Dense FFN layers on CPU",
            "int",
            "gpu",
            "--n-cpu-ffn",
            aliases=("-ncffn",),
            ge=0,
            le=1024,
            unit="layers",
            default="0",
            help="Dense models: keep the FFN weights of the first N layers in system RAM "
            "(use --n-cpu-moe for MoE experts).",
        ),
        _llama(
            "override_tensor",
            "Tensor buffer overrides",
            "str",
            "gpu",
            "--override-tensor",
            aliases=("-ot",),
            pattern=r"^[A-Za-z0-9_.]{1,80}=[A-Za-z0-9_]{1,32}(,[A-Za-z0-9_.]{1,80}=[A-Za-z0-9_]{1,32}){0,15}$",
            default="none",
            help="<tensor name pattern>=<buffer type>, comma-separated (e.g. ffn_up_exps=CPU). "
            "Advanced placement; prefer --n-cpu-moe. Only letters, digits, '_' and '.' are "
            "accepted in patterns (unit-file safety).",
        ),
        # -- KV cache --------------------------------------------------------------------------
        _llama(
            "cache_type_k",
            "KV cache type (K)",
            "choice",
            "kv",
            "--cache-type-k",
            aliases=("-ctk",),
            choices=KV_TYPES_LLAMA,
            default="f16",
            help="Quantizing K to q8_0 halves its memory with a small quality cost.",
            estimator="kv_k",
        ),
        _llama(
            "cache_type_v",
            "KV cache type (V)",
            "choice",
            "kv",
            "--cache-type-v",
            aliases=("-ctv",),
            choices=KV_TYPES_LLAMA,
            default="f16",
            help="A quantized V cache requires Flash Attention.",
            estimator="kv_v",
        ),
        _llama(
            "kv_unified",
            "Unified KV buffer",
            "toggle",
            "kv",
            "--kv-unified",
            aliases=("-kvu",),
            off_flag="--no-kv-unified",
            default="on when slots = auto",
            help="One KV buffer shared by every slot (better use of memory with uneven "
            "prompt lengths).",
        ),
        _llama(
            "cache_reuse",
            "KV shift reuse",
            "int",
            "kv",
            "--cache-reuse",
            ge=0,
            le=1048576,
            unit="tokens",
            default="0 (off)",
            help="Minimum chunk size reused from the cache through KV shifting.",
        ),
        _llama(
            "swa_full",
            "Full-size SWA cache",
            "flag",
            "kv",
            "--swa-full",
            default="off",
            help="Sliding-window models: keep a full-size cache (more memory, enables "
            "prompt-cache reuse).",
        ),
        _llama(
            "context_shift",
            "Context shift",
            "toggle",
            "kv",
            "--context-shift",
            off_flag="--no-context-shift",
            default="off",
            help="Drop old tokens to continue generating past the context (quality loss).",
        ),
        _llama(
            "slot_prompt_similarity",
            "Slot prompt similarity",
            "float",
            "kv",
            "--slot-prompt-similarity",
            aliases=("-sps",),
            ge=0.0,
            le=1.0,
            default="0.10",
            help="Prompt overlap needed to reuse a slot's cache (0 = disabled).",
        ),
        # -- performance ---------------------------------------------------------------------------
        _llama(
            "flash_attn",
            "Flash Attention",
            "choice",
            "perf",
            "--flash-attn",
            aliases=("-fa",),
            choices=("on", "off", "auto"),
            default="auto",
            help="Fused attention kernels: less memory, faster long contexts.",
        ),
        _llama(
            "fit",
            "Fit to device memory",
            "choice",
            "perf",
            "--fit",
            aliases=("-fit",),
            choices=("on", "off"),
            default="on",
            help="Fill unset arguments (layers, context) so the model fits free memory.",
        ),
        _llama(
            "fit_target",
            "Fit target margin",
            "int",
            "perf",
            "--fit-target",
            aliases=("-fitt",),
            ge=0,
            le=1048576,
            unit="MiB",
            default="1024",
            help="Memory left free per device by --fit.",
        ),
        _llama(
            "timeout",
            "Server read/write timeout",
            "int",
            "perf",
            "--timeout",
            aliases=("-to",),
            ge=1,
            le=86400,
            unit="s",
            default="3600",
            help="HTTP read/write timeout.",
        ),
        _llama(
            "n_predict",
            "Max tokens per request (server cap)",
            "int",
            "perf",
            "--n-predict",
            aliases=("-n", "--predict"),
            ge=-1,
            le=1048576,
            unit="tokens",
            default="-1 (unlimited)",
            help="Upper bound of generated tokens per request.",
        ),
        # -- RoPE / YaRN ---------------------------------------------------------------------
        _llama(
            "rope_scaling",
            "RoPE scaling",
            "choice",
            "rope",
            "--rope-scaling",
            choices=("none", "linear", "yarn"),
            default="from the model",
            help="Context extension method beyond the trained context.",
        ),
        _llama(
            "rope_scale",
            "RoPE context scale factor",
            "float",
            "rope",
            "--rope-scale",
            ge=0.0,
            le=64.0,
            unit="x",
            default="from the model",
            help="Expands the context by this factor.",
        ),
        _llama(
            "rope_freq_base",
            "RoPE base frequency",
            "float",
            "rope",
            "--rope-freq-base",
            ge=0.0,
            le=1e9,
            default="from the model",
            help="NTK-aware scaling base frequency.",
        ),
        _llama(
            "rope_freq_scale",
            "RoPE frequency scale",
            "float",
            "rope",
            "--rope-freq-scale",
            ge=0.0,
            le=1.0,
            default="from the model",
            help="Expands the context by a factor of 1/N.",
        ),
        _llama(
            "yarn_orig_ctx",
            "YaRN original context",
            "int",
            "rope",
            "--yarn-orig-ctx",
            ge=0,
            le=4194304,
            unit="tokens",
            default="0 (from the model)",
            help="Trained context of the model for YaRN.",
        ),
        # -- chat template & reasoning ---------------------------------------------------------
        _llama(
            "jinja",
            "Jinja chat templates",
            "toggle",
            "template",
            "--jinja",
            off_flag="--no-jinja",
            default="on",
            help="Use the model's Jinja template (required for tool calls).",
        ),
        _llama(
            "chat_template",
            "Built-in chat template",
            "str",
            "template",
            "--chat-template",
            pattern=_NAME,
            default="from the model",
            help="Name of a built-in template (chatml, llama3, ...) overriding the model's.",
        ),
        _llama(
            "reasoning_format",
            "Reasoning format",
            "choice",
            "template",
            "--reasoning-format",
            choices=("none", "deepseek", "deepseek-legacy"),
            default="auto",
            help="Where thinking text goes: message.reasoning_content (deepseek) or left "
            "in the content (none).",
        ),
        _llama(
            "reasoning_budget",
            "Reasoning budget",
            "int",
            "template",
            "--reasoning-budget",
            ge=-1,
            le=1048576,
            unit="tokens",
            default="-1 (unlimited)",
            help="-1 = unlimited thinking, 0 = end thinking immediately.",
        ),
        _llama(
            "reasoning",
            "Thinking",
            "choice",
            "template",
            "--reasoning",
            aliases=("-rea",),
            choices=("on", "off", "auto"),
            default="auto",
            help="Turn the model's thinking on or off for every request.",
        ),
        _llama(
            "reasoning_effort",
            "Default reasoning effort",
            "choice",
            "template",
            "--reasoning-effort",
            choices=("default", "minimal", "low", "medium", "high", "xhigh", "max"),
            default="default",
            help="Effort level passed to the chat template.",
        ),
        # -- speculative decoding --------------------------------------------------------------
        _llama(
            "model_draft",
            "Draft model (GGUF path)",
            "str",
            "spec",
            "--model-draft",
            aliases=("-md", "--spec-draft-model"),
            pattern=_MODEL_PATH,
            default="none",
            help="Small model of the same family; must be inside the model store.",
        ),
        _llama(
            "spec_type",
            "Speculative types",
            "str",
            "spec",
            "--spec-type",
            pattern=r"^[a-z0-9_,-]{1,128}$",
            default="none",
            help="Comma list: draft-simple, draft-eagle3, draft-mtp, ngram-...",
        ),
        _llama(
            "draft_max",
            "Draft tokens (max)",
            "int",
            "spec",
            "--spec-draft-n-max",
            ge=0,
            le=128,
            unit="tokens",
            default="3",
            help="Tokens drafted per step.",
        ),
        _llama(
            "draft_min",
            "Draft tokens (min)",
            "int",
            "spec",
            "--spec-draft-n-min",
            ge=0,
            le=128,
            unit="tokens",
            default="0",
            help="Minimum number of draft tokens to use per speculative step.",
        ),
        _llama(
            "draft_p_min",
            "Draft minimum probability",
            "float",
            "spec",
            "--spec-draft-p-min",
            aliases=("--draft-p-min",),
            ge=0.0,
            le=1.0,
            default="0.00",
            help="Greedy acceptance threshold.",
        ),
        _llama(
            "n_gpu_layers_draft",
            "Draft GPU layers",
            "str",
            "spec",
            "--n-gpu-layers-draft",
            aliases=("-ngld", "--gpu-layers-draft", "--spec-draft-ngl"),
            pattern=r"^(auto|all|[0-9]{1,4})$",
            default="auto",
            help="Layers of the draft model offloaded to VRAM (auto, all or a number).",
        ),
        # -- endpoints ----------------------------------------------------------------------------
        _llama(
            "no_slots",
            "Disable /slots",
            "flag",
            "endpoints",
            "--no-slots",
            default="off",
            help="Hide the per-slot monitoring endpoint (prompts are visible there).",
        ),
        _llama(
            "embeddings",
            "Embedding-only mode",
            "flag",
            "endpoints",
            "--embeddings",
            aliases=("--embedding",),
            default="off",
            help="Serve embeddings only (every routed model; prefer a dedicated runtime).",
        ),
        _llama(
            "rerank",
            "Reranking endpoint",
            "flag",
            "endpoints",
            "--rerank",
            aliases=("--reranking",),
            default="off",
            help="Serve the /rerank endpoint (needs a reranker model).",
        ),
        _llama(
            "keep",
            "Prompt tokens kept on context shift",
            "int",
            "kv",
            "--keep",
            ge=-1,
            le=4194304,
            unit="tokens",
            default="0",
            help="Tokens of the initial prompt kept when the context is full and shifted "
            "(-1 = all). Server-wide default of the request field n_keep.",
        ),
        _llama(
            "warmup",
            "Warm-up run",
            "toggle",
            "perf",
            "--warmup",
            off_flag="--no-warmup",
            default="on",
            help="Run an empty generation at load so the first request is not slower. "
            "Off = faster model load (router mode loads models on demand).",
        ),
        _llama(
            "pooling",
            "Embedding pooling",
            "choice",
            "endpoints",
            "--pooling",
            choices=("none", "mean", "cls", "last", "rank"),
            default="from the model",
            help="How token embeddings are pooled into one vector (embedding models).",
        ),
    ),
    LLAMA_DOC,
    notes=(
        "Router mode: these arguments are inherited by every model instance; per-model "
        "context sizes come from the model selection (presets file).",
        "Sampling defaults (--temp, --top-k, ...) are not runtime parameters here: model "
        "presets (API front) are the single place for them.",
        "LoRA adapters are attached on the Adapters page (models.adapters): lora and "
        "lora-init-without-apply are written to the base model's preset section.",
        "Managed and never editable: --host, --port, --api-key-file, --metrics, "
        "--models-preset, --no-webui (decision D-02).",
    ),
)

VLLM_KV = ("auto", "bfloat16", "float16", "fp8", "fp8_e4m3", "fp8_e5m2")
VLLM_DTYPES = ("auto", "half", "float16", "bfloat16", "float", "float32")
VLLM_QUANT = (
    "awq",
    "gptq",
    "fp8",
    "compressed-tensors",
    "modelopt",
    "modelopt_fp4",
    "mxfp4",
    "awq_marlin",
    "gptq_marlin",
    "torchao",
    "quark",
    "fbgemm_fp8",
    "experts_int8",
    "moe_wna16",
)

VLLM = RuntimeParams(
    "vllm",
    (
        _vllm(
            "gpu_memory_utilization",
            "GPU memory utilization",
            "float",
            "memory",
            "gpu_memory_utilization",
            store="setting",
            ge=0.11,
            le=1.0,
            unit="fraction",
            default="0.90 (local-ai)",
            estimator="gpu_util",
            help="Fraction of each GPU vLLM pre-allocates (weights + KV pool). Lower it "
            "when other processes share the GPU.",
        ),
        _vllm(
            "max_model_len",
            "Max model length",
            "int",
            "memory",
            "--max-model-len",
            ge=256,
            le=10485760,
            unit="tokens",
            default="from the model",
            help="Longest prompt + output; bounds the KV needed per sequence.",
            estimator="context",
        ),
        _vllm(
            "cpu_offload_gb",
            "CPU offload",
            "float",
            "memory",
            "--cpu-offload-gb",
            ge=0.0,
            le=4096.0,
            unit="GiB",
            default="0",
            help="Weights kept in CPU RAM per GPU and streamed in (slower).",
        ),
        _vllm(
            "kv_offloading_size",
            "CPU KV offload buffer",
            "float",
            "memory",
            "--kv-offloading-size",
            ge=0.0,
            le=4096.0,
            unit="GiB",
            default="off",
            help="Host RAM buffer for KV blocks (total over tensor-parallel ranks).",
        ),
        _vllm(
            "max_num_seqs",
            "Max concurrent sequences",
            "int",
            "parallel",
            "--max-num-seqs",
            ge=1,
            le=8192,
            unit="sequences",
            default="engine default",
            help="Sequences scheduled per iteration.",
            estimator="max_seqs",
        ),
        _vllm(
            "max_num_batched_tokens",
            "Max batched tokens",
            "int",
            "parallel",
            "--max-num-batched-tokens",
            ge=64,
            le=10485760,
            unit="tokens",
            default="engine default",
            help="Token budget per scheduler step.",
        ),
        _vllm(
            "enable_chunked_prefill",
            "Chunked prefill",
            "toggle",
            "parallel",
            "--enable-chunked-prefill",
            off_flag="--disable-chunked-prefill",
            default="model support",
            help="Split long prompts to interleave decoding.",
        ),
        _vllm(
            "long_prefill_token_threshold",
            "Long prefill threshold",
            "int",
            "parallel",
            "--long-prefill-token-threshold",
            ge=0,
            le=10485760,
            unit="tokens",
            default="0 (no cap)",
            help="Prompts longer than this are treated as long.",
        ),
        _vllm(
            "async_scheduling",
            "Async scheduling",
            "toggle",
            "parallel",
            "--async-scheduling",
            off_flag="--no-async-scheduling",
            default="auto",
            help="Overlap scheduling with execution (exact auto rule unverified).",
        ),
        _vllm(
            "tensor_parallel_size",
            "Tensor parallel size",
            "int",
            "gpu",
            "--tensor-parallel-size",
            aliases=("-tp",),
            ge=1,
            le=64,
            unit="GPUs",
            default="1",
            help="GPUs sharing each layer (NVLink recommended).",
        ),
        _vllm(
            "pipeline_parallel_size",
            "Pipeline parallel size",
            "int",
            "gpu",
            "--pipeline-parallel-size",
            aliases=("-pp",),
            ge=1,
            le=64,
            unit="stages",
            default="1",
            help="Layer stages over GPUs (or nodes).",
        ),
        _vllm(
            "data_parallel_size",
            "Data parallel size",
            "int",
            "gpu",
            "--data-parallel-size",
            aliases=("-dp",),
            ge=1,
            le=64,
            unit="replicas",
            default="1",
            help="Model replicas behind one endpoint.",
        ),
        _vllm(
            "enable_expert_parallel",
            "Expert parallelism (MoE)",
            "flag",
            "gpu",
            "--enable-expert-parallel",
            aliases=("-ep",),
            default="off",
            help="MoE models: shard experts instead of tensor-splitting them.",
        ),
        _vllm(
            "kv_cache_dtype",
            "KV cache dtype",
            "choice",
            "kv",
            "--kv-cache-dtype",
            choices=VLLM_KV,
            default="auto",
            estimator="kv_k",
            help="fp8 halves the KV pool (Ada/Hopper/Blackwell, ROCm).",
        ),
        _vllm(
            "enable_prefix_caching",
            "Prefix caching",
            "toggle",
            "kv",
            "--enable-prefix-caching",
            off_flag="--disable-prefix-caching",
            default="model support",
            help="Reuse KV blocks of identical prompt prefixes.",
        ),
        _vllm(
            "block_size",
            "KV block size",
            "choice",
            "kv",
            "--block-size",
            choices=("8", "16", "32", "64", "128"),
            unit="tokens",
            default="platform",
            help="Tokens per KV block (PagedAttention).",
        ),
        _vllm(
            "dtype",
            "Weights dtype",
            "choice",
            "perf",
            "--dtype",
            choices=VLLM_DTYPES,
            default="auto",
            help="Activation/weight dtype; auto follows the checkpoint.",
        ),
        _vllm(
            "quantization",
            "Quantization method",
            "choice",
            "perf",
            "--quantization",
            aliases=("-q",),
            choices=VLLM_QUANT,
            default="from the checkpoint",
            help="Normally detected from the checkpoint; set only to force a kernel.",
        ),
        _vllm(
            "enforce_eager",
            "Enforce eager mode",
            "flag",
            "perf",
            "--enforce-eager",
            default="off",
            help="Disable CUDA graphs: less memory, lower throughput.",
        ),
        _vllm(
            "seed",
            "Engine seed",
            "int",
            "perf",
            "--seed",
            ge=0,
            le=2**32 - 1,
            default="0",
            help="Random seed of the engine (reproducible sampling).",
        ),
        _vllm(
            "optimization_level",
            "Optimization level",
            "choice",
            "perf",
            "--optimization-level",
            choices=("0", "1", "2", "3"),
            default="2",
            help="Trades start-up time (compilation, CUDA graphs) for speed.",
        ),
        _vllm(
            "enable_auto_tool_choice",
            "Automatic tool choice",
            "flag",
            "template",
            "--enable-auto-tool-choice",
            default="off",
            help="Let the model decide to call tools (needs a tool-call parser).",
        ),
        _vllm(
            "tool_call_parser",
            "Tool-call parser",
            "str",
            "template",
            "--tool-call-parser",
            pattern=_NAME,
            default="none",
            help="Parser matching the model family (hermes, llama3_json, mistral, ...).",
        ),
        _vllm(
            "reasoning_parser",
            "Reasoning parser",
            "str",
            "template",
            "--reasoning-parser",
            pattern=_NAME,
            default="none",
            help="Separates thinking into reasoning_content (deepseek_r1, qwen3, ...).",
        ),
        _vllm(
            "max_logprobs",
            "Max logprobs",
            "int",
            "endpoints",
            "--max-logprobs",
            ge=-1,
            le=1024,
            default="20",
            help="Upper bound of logprobs a client may ask.",
        ),
        _vllm(
            "generation_config",
            "Model generation defaults",
            "choice",
            "template",
            "--generation-config",
            choices=("auto", "vllm"),
            default="auto",
            help="auto: sampling defaults of the model's generation_config.json apply when a "
            "request omits them (and its max_new_tokens caps output); vllm: ignore them. "
            "Model presets (API front) are applied before and win either way.",
        ),
        _vllm(
            "structured_outputs_backend",
            "Structured output backend",
            "choice",
            "template",
            "--structured-outputs-config.backend",
            choices=("auto", "xgrammar", "guidance", "outlines"),
            default="auto",
            verified=False,
            help="Engine of JSON-schema / regex constrained decoding (response_format "
            "json_schema, structured_outputs). Dotted form of --structured-outputs-config.",
        ),
        _vllm(
            "max_loras",
            "LoRA adapters per batch",
            "int",
            "lora",
            "--max-loras",
            ge=1,
            le=64,
            unit="adapters",
            default="1 (local-ai: number of attached adapters)",
            help="Adapters active in one batch (GPU slots). Higher = more VRAM.",
        ),
        _vllm(
            "max_lora_rank",
            "Max LoRA rank",
            "choice",
            "lora",
            "--max-lora-rank",
            choices=("1", "8", "16", "32", "64", "128", "256", "320", "512"),
            default="16 (local-ai: smallest that fits the attached adapters)",
            help="Largest adapter rank accepted; memory is reserved for it.",
        ),
        _vllm(
            "max_cpu_loras",
            "LoRA adapters cached in RAM",
            "int",
            "lora",
            "--max-cpu-loras",
            ge=1,
            le=1024,
            unit="adapters",
            default="= max LoRAs",
            help="Adapters kept in host memory; must be >= LoRA adapters per batch.",
        ),
        _vllm(
            "spec_method",
            "Speculative method",
            "choice",
            "spec",
            "--speculative-config.method",
            choices=("ngram", "suffix", "mtp"),
            default="off",
            verified=False,
            help="Model-free (ngram, suffix) or built-in MTP heads; draft-model methods "
            "need a path and are not exposed.",
        ),
        _vllm(
            "spec_tokens",
            "Speculative tokens",
            "int",
            "spec",
            "--speculative-config.num_speculative_tokens",
            ge=1,
            le=64,
            unit="tokens",
            default="method default",
            verified=False,
            help="Tokens proposed per speculative step (needs a method).",
        ),
    ),
    VLLM_DOC,
    notes=(
        "One container and unit per served model; these arguments apply to every vLLM unit.",
        "Managed and never editable: --host, --port, --model, --served-model-name, "
        "--trust-remote-code (decision D-09), the API key.",
        "Speculative decoding uses the dotted --speculative-config.<key> form (no JSON in "
        "the unit). LoRA adapters are attached on the Adapters page (models.adapters): "
        "--enable-lora and --lora-modules are added to the base model's unit.",
    ),
)

OLLAMA = RuntimeParams(
    "ollama",
    (
        _ollama(
            "keep_alive",
            "Keep-alive",
            "str",
            "scheduler",
            "keep_alive",
            store="setting",
            pattern=r"^(-1|0|[0-9]{1,6}(ms|s|m|h)?)$",
            default="5m",
            help="How long an idle model stays loaded (-1 = forever, 0 = unload at once). "
            "Clients may override it per request.",
            doc=OLLAMA_FAQ,
        ),
        _ollama(
            "max_loaded_models",
            "Max loaded models",
            "int",
            "scheduler",
            "max_loaded_models",
            store="setting",
            ge=1,
            le=32,
            unit="models",
            default="3 x GPUs (local-ai: 2)",
            doc=OLLAMA_FAQ,
            help="Models kept loaded at the same time (memory permitting).",
        ),
        _ollama(
            "num_parallel",
            "Parallel requests per model",
            "int",
            "parallel",
            "OLLAMA_NUM_PARALLEL",
            ge=0,
            le=64,
            unit="requests",
            default="0 (backend: 1)",
            help="Memory grows with parallel requests x context length.",
            estimator="parallel",
        ),
        _ollama(
            "max_queue",
            "Max queued requests",
            "int",
            "parallel",
            "OLLAMA_MAX_QUEUE",
            ge=1,
            le=100000,
            unit="requests",
            default="512",
            help="Beyond this Ollama answers 503.",
        ),
        _ollama(
            "context_length",
            "Default context length",
            "int",
            "memory",
            "OLLAMA_CONTEXT_LENGTH",
            ge=256,
            le=4194304,
            unit="tokens",
            default="0 (4k/32k/256k by VRAM)",
            help="Context when the request does not set num_ctx.",
            estimator="context",
        ),
        _ollama(
            "flash_attention",
            "Flash Attention",
            "choice",
            "perf",
            "OLLAMA_FLASH_ATTENTION",
            choices=("1", "0"),
            default="auto",
            help="1 forces it on, 0 off.",
        ),
        _ollama(
            "kv_cache_type",
            "KV cache type",
            "choice",
            "kv",
            "OLLAMA_KV_CACHE_TYPE",
            choices=("f16", "q8_0", "q4_0"),
            default="f16",
            help="Quantized types need Flash Attention.",
            estimator="kv_k",
        ),
        _ollama(
            "sched_spread",
            "Spread over all GPUs",
            "choice",
            "gpu",
            "OLLAMA_SCHED_SPREAD",
            choices=("1", "0"),
            default="0",
            help="Always schedule models on every GPU.",
        ),
        _ollama(
            "gpu_overhead",
            "Reserved VRAM per GPU",
            "int",
            "gpu",
            "OLLAMA_GPU_OVERHEAD",
            ge=0,
            le=2**40,
            unit="bytes",
            default="0",
            help="VRAM kept free on each GPU (other processes, safety margin).",
        ),
        _ollama(
            "load_timeout",
            "Load timeout",
            "str",
            "scheduler",
            "OLLAMA_LOAD_TIMEOUT",
            pattern=r"^[0-9]{1,6}(ms|s|m|h)$",
            default="5m",
            help="Give up a model load that stalls this long.",
        ),
        _ollama(
            "noprune",
            "Do not prune blobs at start",
            "choice",
            "scheduler",
            "OLLAMA_NOPRUNE",
            choices=("1", "0"),
            default="0",
            help="Keep unused model blobs when the server starts.",
        ),
    ),
    OLLAMA_DOC,
    notes=(
        "Ollama reads its environment at start: the drop-in is rewritten and the unit restarted.",
        "Managed and never editable: OLLAMA_HOST, OLLAMA_ORIGINS, OLLAMA_NO_CLOUD.",
        "Per-model generation options (Modelfile PARAMETER) are set as model presets "
        "(applied by the API front).",
    ),
)

CATALOG: dict[str, RuntimeParams] = {p.runtime: p for p in (LLAMA_CPP, VLLM, OLLAMA)}
OLLAMA_ENV_ALLOWED = frozenset(s.flag for s in OLLAMA.specs if s.store == "env")


def runtime_params(runtime: str) -> RuntimeParams:
    try:
        return CATALOG[runtime]
    except KeyError:
        raise UsageError(f"unknown runtime: {runtime!r}") from None


# -- pydantic model ----------------------------------------------------------------------
_MODELS: dict[str, type[BaseModel]] = {}


def _annotation(spec: ParamSpec) -> Any:
    if spec.kind == "int":
        return int | None
    if spec.kind == "float":
        return float | None
    if spec.kind == "flag":
        return bool | None
    if spec.kind == "toggle":
        return Literal["on", "off"] | None
    if spec.kind == "choice":
        return Literal[spec.choices] | None
    return str | None


def params_model(runtime: str) -> type[BaseModel]:
    """Pydantic model of the typed parameters of ``runtime`` (all optional, strict)."""
    if runtime not in _MODELS:
        fields: dict[str, Any] = {}
        for spec in runtime_params(runtime).specs:
            constraints: dict[str, Any] = {}
            if spec.ge is not None:
                constraints["ge"] = spec.ge
            if spec.le is not None:
                constraints["le"] = spec.le
            if spec.pattern is not None:
                constraints["pattern"] = spec.pattern
            if spec.kind == "str":
                constraints["max_length"] = 256
            fields[spec.key] = (_annotation(spec), Field(None, **constraints))
        model = create_model(
            f"{SETTINGS_KEY[runtime].title().replace('_', '')}Params",
            __config__=ConfigDict(extra="forbid", frozen=True, strict=False),
            **fields,
        )
        _MODELS[runtime] = model
    return _MODELS[runtime]


class ParamErrors(UsageError):
    """Validation failure with one message per field (``errors``)."""

    def __init__(self, errors: dict[str, str]) -> None:
        first = "; ".join(f"{k}: {v}" for k, v in list(errors.items())[:4])
        super().__init__(f"invalid parameters: {first}")
        self.errors = errors


def _coerce_form(spec: ParamSpec, raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, bool | int | float) and not isinstance(raw, str):
        return raw
    text = str(raw).strip()
    if text == "":
        return None
    if spec.kind == "flag":
        return text.lower() in ("1", "true", "on", "yes")
    if spec.kind == "toggle":  # accept the JSON/CLI spellings too
        return {"true": "on", "1": "on", "yes": "on", "false": "off", "0": "off", "no": "off"}.get(
            text.lower(), text
        )
    if spec.kind == "int":
        try:
            return int(text)
        except ValueError:
            return text  # pydantic reports it
    if spec.kind == "float":
        try:
            return float(text)
        except ValueError:
            return text
    return text


def validate_params(runtime: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """Validate form/JSON values; returns the cleaned values (``None`` = not set)."""
    spec_map = runtime_params(runtime).by_key
    unknown = sorted(set(values) - set(spec_map))
    errors: dict[str, str] = {k: "unknown parameter" for k in unknown}
    data = {k: _coerce_form(spec_map[k], v) for k, v in values.items() if k in spec_map}
    try:
        model = params_model(runtime).model_validate(data)
    except ValidationError as exc:
        for err in exc.errors():
            key = str(err["loc"][0]) if err["loc"] else "-"
            errors.setdefault(key, str(err["msg"]))
        raise ParamErrors(errors) from None
    if errors:
        raise ParamErrors(errors)
    cleaned = model.model_dump()
    _cross_checks(runtime, cleaned)
    return cleaned


def _cross_checks(runtime: str, v: Mapping[str, Any]) -> None:
    errors: dict[str, str] = {}
    if runtime == "llama.cpp":
        quantized_v = v.get("cache_type_v") not in (None, "f16", "f32", "bf16")
        if quantized_v and v.get("flash_attn") == "off":
            errors["cache_type_v"] = "a quantized V cache needs Flash Attention (not 'off')"
        if v.get("ubatch_size") and v.get("batch_size") and v["ubatch_size"] > v["batch_size"]:
            errors["ubatch_size"] = "must not exceed the logical batch size"
        if (
            v.get("draft_min")
            and v.get("draft_max") is not None
            and v["draft_min"] > v["draft_max"]
        ):
            errors["draft_min"] = "must not exceed draft tokens (max)"
        draft_types = (v.get("spec_type") or "").split(",")
        if any(t.startswith("draft-simple") for t in draft_types) and not v.get("model_draft"):
            errors["model_draft"] = "draft-simple needs a draft model"
    if runtime == "vllm":
        if v.get("spec_tokens") and not v.get("spec_method"):
            errors["spec_method"] = "speculative tokens need a method"
        if v.get("enable_auto_tool_choice") and not v.get("tool_call_parser"):
            errors["tool_call_parser"] = "automatic tool choice needs a tool-call parser"
        mnbt, mml = v.get("max_num_batched_tokens"), v.get("max_model_len")
        mcl, ml = v.get("max_cpu_loras"), v.get("max_loras")
        if mcl and ml and mcl < ml:
            errors["max_cpu_loras"] = "must be >= LoRA adapters per batch"
        if mnbt and mml and v.get("enable_chunked_prefill") == "off" and mnbt < mml:
            errors["max_num_batched_tokens"] = (
                "without chunked prefill it must be >= max model length"
            )
    if runtime == "ollama":
        quantized = v.get("kv_cache_type") in ("q8_0", "q4_0")
        if quantized and v.get("flash_attention") == "0":
            errors["kv_cache_type"] = "a quantized KV cache needs Flash Attention"
    if errors:
        raise ParamErrors(errors)


# -- compile / parse ------------------------------------------------------------------------
@dataclass
class Compiled:
    """What the typed values become in ``runtimes.<rt>`` of config.yaml."""

    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        text = f"{value:.6g}"
        return text
    return str(value)


def compile_params(runtime: str, values: Mapping[str, Any]) -> Compiled:
    out = Compiled()
    for spec in runtime_params(runtime).specs:
        value = values.get(spec.key)
        if value is None:
            continue
        if spec.store == "setting":
            out.settings[spec.flag] = value
        elif spec.store == "env":
            out.env[spec.flag] = _fmt(value)
        elif spec.kind == "flag":
            if value:
                out.args.append(spec.flag)
        elif spec.kind == "toggle":
            out.args.append(spec.flag if value == "on" else str(spec.off_flag))
        else:
            out.args += [spec.flag, _fmt(value)]
    return out


def parse_args(runtime: str, args: Sequence[str]) -> tuple[dict[str, Any], list[str]]:
    """Split ``extra_args`` into typed values (known flags) and the remaining raw args."""
    params = runtime_params(runtime)
    index = params.flag_index()
    values: dict[str, Any] = {}
    raw: list[str] = []
    items = list(args)
    i = 0
    while i < len(items):
        token = items[i]
        flag, eq, inline = token.partition("=")
        spec = index.get(flag)
        if spec is None:
            raw.append(token)
            i += 1
            continue
        if spec.kind == "flag":
            values[spec.key] = True
        elif spec.kind == "toggle":
            values[spec.key] = "off" if flag == spec.off_flag else "on"
        else:
            if eq:
                value = inline
            elif i + 1 < len(items):
                i += 1
                value = items[i]
            else:
                raw.append(token)
                break
            values[spec.key] = _coerce_form(spec, value)
        i += 1
    return values, raw


def current_values(runtime: str, runtime_settings: Any) -> tuple[dict[str, Any], list[str]]:
    """Typed values + raw extra arguments from a ``runtimes.<rt>`` settings object."""
    params = runtime_params(runtime)
    values, raw = parse_args(runtime, list(getattr(runtime_settings, "extra_args", ()) or ()))
    env = dict(getattr(runtime_settings, "env", {}) or {})
    for spec in params.specs:
        if spec.store == "setting":
            values[spec.key] = getattr(runtime_settings, spec.flag, None)
        elif spec.store == "env" and spec.flag in env:
            values[spec.key] = _coerce_form(spec, env[spec.flag])
    return values, raw


def split_raw_args(text: str) -> list[str]:
    """Advanced raw arguments typed by the admin (shell-like quoting, one or many lines)."""
    try:
        return shlex.split(text, comments=True)
    except ValueError as exc:
        raise ParamErrors({"raw_args": f"cannot parse: {exc}"}) from None


def split_raw_args_safe(text: str) -> list[str]:
    """Best-effort split for redisplaying a form that failed validation."""
    try:
        return shlex.split(text, comments=True)
    except ValueError:
        return [text]


def check_raw_args(runtime: str, raw: Sequence[str]) -> list[str]:
    """Raw arguments: allow-list of the runtime, no flag owned by a typed field."""
    if runtime == "ollama":
        if raw:
            raise ParamErrors({"raw_args": "Ollama takes no command-line arguments"})
        return []
    index = runtime_params(runtime).flag_index()
    for token in raw:
        flag = token.split("=", 1)[0]
        if flag in index:
            raise ParamErrors(
                {"raw_args": f"{flag} is a typed parameter: set it in its field instead"}
            )
    from local_ai_infra.runtimes import llamacpp, systemd, vllm  # noqa: PLC0415 - cycle

    try:
        checked = (
            llamacpp.validate_extra_args(raw)
            if runtime == "llama.cpp"
            else vllm.validate_extra_args(raw)
        )
        for token in checked:
            systemd.safe_token(token, f"{runtime} argument")
    except ConfigError as exc:
        raise ParamErrors({"raw_args": exc.message}) from None
    return list(checked)


def build_section(
    runtime: str, values: Mapping[str, Any], raw: Sequence[str], current: Mapping[str, Any]
) -> dict[str, Any]:
    """New ``runtimes.<rt>`` mapping: ``current`` (as in config.yaml) updated with the
    compiled typed values and raw args. Unset typed settings return to their defaults."""
    params = runtime_params(runtime)
    compiled = compile_params(runtime, values)
    section = dict(current)
    defaults = _setting_defaults(runtime)
    for spec in params.specs:
        if spec.store == "setting":
            value = compiled.settings.get(spec.flag)
            if value is None or (spec.flag not in current and value == defaults.get(spec.flag)):
                section.pop(spec.flag, None)  # default: keep config.yaml minimal
            else:
                section[spec.flag] = value
    if runtime == "ollama":
        env = {
            k: v for k, v in dict(section.get("env") or {}).items() if k not in OLLAMA_ENV_ALLOWED
        }
        env.update(compiled.env)
        if env:
            section["env"] = env
        else:
            section.pop("env", None)
    else:
        args = compiled.args + check_raw_args(runtime, raw)
        if args:
            section["extra_args"] = args
        else:
            section.pop("extra_args", None)
    return section


def _setting_defaults(runtime: str) -> dict[str, Any]:
    from local_ai_infra.settings import runtimes as rs  # noqa: PLC0415 - import cycle

    classes: dict[str, type[BaseModel]] = {
        "llama.cpp": rs.LlamaCppSettings,
        "vllm": rs.VllmSettings,
        "ollama": rs.OllamaSettings,
    }
    return {name: f.default for name, f in classes[runtime].model_fields.items()}


def check_ollama_env(env: Mapping[str, str]) -> None:
    """``runtimes.ollama.env``: only the documented, non-security variables."""
    for key, value in env.items():
        if key not in OLLAMA_ENV_ALLOWED:
            raise ConfigError(
                f"runtimes.ollama.env: {key} is not allowed",
                hint=f"allowed: {', '.join(sorted(OLLAMA_ENV_ALLOWED))}",
            )
        if not re.match(r"^[A-Za-z0-9_@%+=:,./-]{0,128}$", value):
            raise ConfigError(f"runtimes.ollama.env: unsafe value for {key}")


def to_json(runtime: str) -> dict[str, Any]:
    """Catalog of ``runtime`` for the JSON API (automation, docs generation)."""
    params = runtime_params(runtime)
    return {
        "runtime": runtime,
        "doc": params.doc,
        "notes": list(params.notes),
        "groups": [
            {
                "key": key,
                "title": title,
                "params": [
                    {
                        "key": s.key,
                        "label": s.label,
                        "kind": s.kind,
                        "flag": s.flag,
                        "store": s.store,
                        "choices": list(s.choices),
                        "min": s.ge,
                        "max": s.le,
                        "pattern": s.pattern,
                        "unit": s.unit,
                        "default": s.default,
                        "help": s.help,
                        "doc": s.doc,
                        "restart": s.restart,
                        "verified": s.verified,
                    }
                    for s in members
                ],
            }
            for key, title, members in params.groups()
        ],
    }


def dumps_compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


__all__ = [
    "CATALOG",
    "GROUPS",
    "Compiled",
    "ParamErrors",
    "ParamSpec",
    "RuntimeParams",
    "build_section",
    "check_ollama_env",
    "check_raw_args",
    "compile_params",
    "current_values",
    "params_model",
    "parse_args",
    "runtime_params",
    "split_raw_args",
    "to_json",
    "validate_params",
]
