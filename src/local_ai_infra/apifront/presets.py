"""Per-model generation presets applied by the API front (``presets:`` of ai-policy.yaml).

A preset holds **default** generation parameters for a served model (or an alias, or an
``fnmatch`` pattern), grouped by intent (:data:`GROUPS`): sampling (temperature, top-p/k,
min-p, typical-p, top-n-sigma, dynamic temperature, Mirostat, XTC, sampler order),
repetition control (repetition/presence/frequency penalties, DRY, penalty window), output
format (max/min tokens, stop, seed, JSON mode, logit bias, banned words, logprobs policy,
EOS), reasoning (effort, budget, thinking on/off), context and memory (prompt size guard,
prompt cache, prompt truncation) and tools.

Precedence (docs/administration/api-front.md §Presets)::

    value sent by the client  >  preset default  >  runtime default

A key listed in ``enforce`` reverses the first rule: the preset value replaces what the
client sent (for ``system_prompt``: the admin's system prompt is put **before** the
client's). ``ranges`` are admin guardrails: a client value outside ``[min, max]`` is
clamped into it (counted in ``local_ai_api_preset_clamps_total``). The output cap of the
limits (``limits.max_output_tokens``) is applied after presets and always wins.

Request fields differ per runtime; :data:`FIELDS` says, for every key, which field each
runtime accepts (``None`` = not supported: the key is not sent there and the console
marks it unsupported). Sources (pinned versions, checked 2026-12-16):

* llama.cpp b12977 ``tools/server/server-schema.cpp`` (request schema) and
  ``server-common.cpp`` (the OpenAI chat endpoint copies every extra body field into the
  native request: DRY, XTC, Mirostat... are honored on ``/v1/chat/completions``);
* vLLM v0.35.0 ``entrypoints/openai/chat_completion/protocol.py`` (``ChatCompletionRequest``:
  ``top_k``, ``min_p``, ``repetition_penalty``, ``min_tokens``, ``ignore_eos``,
  ``bad_words``, ``truncate_prompt_tokens``, ``chat_template_kwargs``,
  ``thinking_token_budget``...);
* Ollama v0.40.22 ``openai/openai.go`` (``ChatCompletionRequest``: only temperature, top_p,
  penalties, seed, stop, max_tokens, response_format, reasoning_effort, logprobs: every
  other key is unsupported through ``/v1``).

Anthropic ``/v1/messages``: ``temperature``, ``top_p``, ``top_k``, ``max_tokens``,
``stop_sequences``, ``system`` only.
"""

from __future__ import annotations

import copy
import fnmatch
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from local_ai_infra.settings.base import StrictModel

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
SAMPLER_NAMES = (
    "penalties",
    "dry",
    "top_n_sigma",
    "top_k",
    "typ_p",
    "top_p",
    "min_p",
    "xtc",
    "temperature",
    "adaptive_p",
)
"""Sampler names of llama.cpp b12977 (common/sampling.cpp ``common_sampler_types_from_names``)."""
RUNTIMES = ("llama.cpp", "vllm", "ollama")
LOGPROB_FIELDS = ("logprobs", "top_logprobs", "n_probs", "prompt_logprobs", "post_sampling_probs")
EXTENDED_ENDPOINTS = ("/v1/chat/completions", "/v1/completions")
"""Endpoints that receive the runtime-specific keys (the others get the common set only)."""


class Bound(StrictModel):
    """Allowed range of a client value (``None`` = open side)."""

    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Bound:
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min must not exceed max")
        if self.min is None and self.max is None:
            raise ValueError("a range needs a min, a max or both")
        return self


class ModelPreset(StrictModel):
    """Generation defaults of one served model. ``None`` = not set."""

    description: str = Field("", max_length=200)
    profile: str | None = Field(None, max_length=40)
    """Use-case profile the values started from (informational, :mod:`.profiles`)."""
    # -- sampling ------------------------------------------------------------------------
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    top_p: float | None = Field(None, gt=0.0, le=1.0)
    top_k: int | None = Field(None, ge=0, le=1000)
    min_p: float | None = Field(None, ge=0.0, le=1.0)
    typical_p: float | None = Field(None, gt=0.0, le=1.0)
    top_n_sigma: float | None = Field(None, ge=-1.0, le=10.0)
    dynatemp_range: float | None = Field(None, ge=0.0, le=2.0)
    dynatemp_exponent: float | None = Field(None, ge=0.0, le=10.0)
    mirostat: Literal[0, 1, 2] | None = None
    mirostat_tau: float | None = Field(None, ge=0.0, le=20.0)
    mirostat_eta: float | None = Field(None, ge=0.0, le=1.0)
    xtc_probability: float | None = Field(None, ge=0.0, le=1.0)
    xtc_threshold: float | None = Field(None, ge=0.0, le=1.0)
    samplers: tuple[str, ...] = Field(default=(), max_length=16)
    # -- repetition control ----------------------------------------------------------------
    repeat_penalty: float | None = Field(None, ge=0.0, le=2.0)
    repeat_last_n: int | None = Field(None, ge=0, le=1_048_576)
    presence_penalty: float | None = Field(None, ge=-2.0, le=2.0)
    frequency_penalty: float | None = Field(None, ge=-2.0, le=2.0)
    dry_multiplier: float | None = Field(None, ge=0.0, le=5.0)
    dry_base: float | None = Field(None, ge=1.0, le=4.0)
    dry_allowed_length: int | None = Field(None, ge=0, le=1024)
    dry_penalty_last_n: int | None = Field(None, ge=0, le=1_048_576)
    # -- output format ------------------------------------------------------------------------
    max_tokens: int | None = Field(None, ge=1, le=1_048_576)
    min_tokens: int | None = Field(None, ge=0, le=1_048_576)
    stop: tuple[str, ...] = Field(default=(), max_length=8)
    seed: int | None = Field(None, ge=0, le=2**32 - 1)
    response_format: Literal["text", "json_object"] | None = None
    """Default output mode (``json_schema`` is per request: a schema belongs to the client)."""
    logit_bias: dict[str, float] = Field(default_factory=dict)
    bad_words: tuple[str, ...] = Field(default=(), max_length=32)
    ignore_eos: bool | None = None
    """Admin only: a client ``ignore_eos`` is always removed by the API front."""
    logprobs_allowed: bool | None = None
    """``False`` removes ``logprobs``/``top_logprobs``/``n_probs``... (privacy, cost)."""
    # -- reasoning ----------------------------------------------------------------------------
    system_prompt: str | None = Field(None, max_length=8000)
    reasoning_effort: ReasoningEffort | None = None
    reasoning_budget: int | None = Field(None, ge=-1, le=1_048_576)
    enable_thinking: bool | None = None
    """``chat_template_kwargs.enable_thinking`` (Qwen3-style templates)."""
    # -- tools --------------------------------------------------------------------------------
    tools_enabled: bool | None = None
    """``False`` removes ``tools``/``tool_choice`` from requests (refuses tool calling)."""
    parallel_tool_calls: bool | None = None
    # -- context & memory ---------------------------------------------------------------------
    context_length: int | None = Field(None, ge=256, le=4_194_304)
    """Prompts estimated longer than this are refused with 400 (before reaching the GPU)."""
    cache_prompt: bool | None = None
    truncate_prompt_tokens: int | None = Field(None, ge=1, le=4_194_304)
    # -- policy -------------------------------------------------------------------------------
    enforce: tuple[str, ...] = ()
    """Keys whose preset value replaces the client's value."""
    ranges: dict[str, Bound] = Field(default_factory=dict)
    """Allowed range of client values (clamped), per key of :data:`RANGE_KEYS`."""

    @field_validator("stop", "bad_words")
    @classmethod
    def _strings(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            if not item or len(item) > 64:
                raise ValueError("1..64 characters each")
        return value

    @field_validator("samplers")
    @classmethod
    def _samplers(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = sorted(set(value) - set(SAMPLER_NAMES))
        if unknown:
            raise ValueError(
                f"unknown sampler(s) {', '.join(unknown)} (use {', '.join(SAMPLER_NAMES)})"
            )
        return value

    @field_validator("logit_bias")
    @classmethod
    def _bias(cls, value: dict[str, float]) -> dict[str, float]:
        if len(value) > 64:
            raise ValueError("at most 64 token biases")
        for token, bias in value.items():
            if not re.match(r"^[0-9]{1,7}$", token):
                raise ValueError(f"token ids are integers (got {token!r})")
            if not -100.0 <= bias <= 100.0:
                raise ValueError("biases are between -100 and 100")
        return value

    @field_validator("enforce")
    @classmethod
    def _enforce(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = sorted(set(value) - set(PRESET_KEYS))
        if unknown:
            raise ValueError(f"enforce: unknown key(s) {', '.join(unknown)}")
        return value

    @field_validator("ranges")
    @classmethod
    def _ranges(cls, value: dict[str, Bound]) -> dict[str, Bound]:
        unknown = sorted(set(value) - set(RANGE_KEYS))
        if unknown:
            raise ValueError(
                f"ranges: unsupported key(s) {', '.join(unknown)} (use {', '.join(RANGE_KEYS)})"
            )
        return value

    @model_validator(mode="after")
    def _defaults_in_ranges(self) -> ModelPreset:
        for key, bound in self.ranges.items():
            value = getattr(self, key)
            if value is None:
                continue
            if (bound.min is not None and value < bound.min) or (
                bound.max is not None and value > bound.max
            ):
                raise ValueError(f"{key}: the default {value} is outside its allowed range")
        return self

    def values(self) -> dict[str, Any]:
        data = self.model_dump(exclude=_NOT_VALUES)
        return {k: v for k, v in data.items() if v is not None and v not in ((), {})}


_NOT_VALUES = {"description", "profile", "enforce", "ranges", "logprobs_allowed"}
PRESET_KEYS: tuple[str, ...] = tuple(k for k in ModelPreset.model_fields if k not in _NOT_VALUES)
RANGE_KEYS = (
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "typical_p",
    "repeat_penalty",
    "presence_penalty",
    "frequency_penalty",
    "max_tokens",
    "reasoning_budget",
)


# -- request field per key and runtime -------------------------------------------------------
@dataclass(frozen=True)
class PresetField:
    key: str
    label: str
    group: str
    kind: str
    """``num``, ``int``, ``bool``, ``choice``, ``text``, ``lines``, ``json``."""
    fields: Mapping[str, str | None]
    """Request field per runtime (``None`` = unsupported there)."""
    help: str
    low_high: str = ""
    recommended: str = ""
    choices: tuple[str, ...] = ()
    anthropic: str | None = None
    common: bool = False
    """Sent on every OpenAI endpoint (not only chat/completions)."""


GROUPS: tuple[tuple[str, str], ...] = (
    ("sampling", "Sampling"),
    ("repetition", "Repetition control"),
    ("output", "Output format"),
    ("reasoning", "Reasoning & system prompt"),
    ("context", "Context & memory"),
    ("tools", "Tools"),
)

_ALL = {"llama.cpp": "", "vllm": "", "ollama": ""}


def _f(
    llama: str | None = None, vllm: str | None = None, ollama: str | None = None
) -> dict[str, str | None]:
    return {"llama.cpp": llama, "vllm": vllm, "ollama": ollama}


def _same(name: str, *, ollama: bool = True, vllm: bool = True) -> dict[str, str | None]:
    return _f(name, name if vllm else None, name if ollama else None)


FIELDS: tuple[PresetField, ...] = (
    PresetField(
        "temperature",
        "Temperature",
        "sampling",
        "num",
        _same("temperature"),
        "Scales the next-token distribution: low = focused and repeatable, high = diverse.",
        "0 = greedy; > 1 = increasingly random",
        "0.2-1.0",
        anthropic="temperature",
        common=True,
    ),
    PresetField(
        "top_p",
        "Top-p (nucleus)",
        "sampling",
        "num",
        _same("top_p"),
        "Keeps the smallest set of tokens whose probabilities sum to p.",
        "low = conservative; 1 = off",
        "0.8-0.95",
        anthropic="top_p",
        common=True,
    ),
    PresetField(
        "top_k",
        "Top-k",
        "sampling",
        "int",
        _same("top_k", ollama=False),
        "Keeps only the k most probable tokens.",
        "low = conservative; 0 = off",
        "20-64",
        anthropic="top_k",
    ),
    PresetField(
        "min_p",
        "Min-p",
        "sampling",
        "num",
        _same("min_p", ollama=False),
        "Drops tokens less likely than min_p x the top token's probability; "
        "scales with the model's confidence.",
        "0 = off; 0.1 = strict",
        "0.02-0.1",
    ),
    PresetField(
        "typical_p",
        "Typical-p",
        "sampling",
        "num",
        _f("typical_p"),
        "Locally typical sampling (keeps tokens of typical information content).",
        "1 = off",
        "0.9-1.0",
    ),
    PresetField(
        "top_n_sigma",
        "Top-n-sigma",
        "sampling",
        "num",
        _f("top_n_sigma"),
        "Keeps tokens within n standard deviations of the top logit "
        "(temperature-invariant truncation).",
        "< 0 = off; 1 = strict",
        "1-2",
    ),
    PresetField(
        "dynatemp_range",
        "Dynamic temperature range",
        "sampling",
        "num",
        _f("dynatemp_range"),
        "Final temperature varies in [t - range, t + range] with the entropy.",
        "0 = off",
        "0.5",
    ),
    PresetField(
        "dynatemp_exponent",
        "Dynamic temperature exponent",
        "sampling",
        "num",
        _f("dynatemp_exponent"),
        "How entropy maps to temperature.",
        "1 = linear",
        "1.0",
    ),
    PresetField(
        "mirostat",
        "Mirostat",
        "sampling",
        "choice",
        _f("mirostat"),
        "Targets a constant perplexity instead of truncating (top-k/p/typical are then ignored).",
        "0 = off, 1 = Mirostat, 2 = Mirostat 2.0",
        "0 or 2",
        choices=("0", "1", "2"),
    ),
    PresetField(
        "mirostat_tau",
        "Mirostat target entropy (tau)",
        "sampling",
        "num",
        _f("mirostat_tau"),
        "Target surprise.",
        "low = focused; high = diverse",
        "5.0",
    ),
    PresetField(
        "mirostat_eta",
        "Mirostat learning rate (eta)",
        "sampling",
        "num",
        _f("mirostat_eta"),
        "How fast Mirostat adapts.",
        "low = stable",
        "0.1",
    ),
    PresetField(
        "xtc_probability",
        "XTC probability",
        "sampling",
        "num",
        _f("xtc_probability"),
        "Exclude Top Choices: chance to remove the most likely tokens (creativity).",
        "0 = off",
        "0.5 (creative only)",
    ),
    PresetField(
        "xtc_threshold",
        "XTC threshold",
        "sampling",
        "num",
        _f("xtc_threshold"),
        "Tokens above this probability may be removed by XTC.",
        "> 0.5 = off",
        "0.1",
    ),
    PresetField(
        "samplers",
        "Sampler order",
        "sampling",
        "lines",
        _f("samplers"),
        "Order of the sampling chain; a sampler not listed is not used.",
        "",
        "penalties, dry, top_n_sigma, top_k, typ_p, top_p, min_p, xtc, temperature",
    ),
    PresetField(
        "repeat_penalty",
        "Repetition penalty",
        "repetition",
        "num",
        _f("repeat_penalty", "repetition_penalty"),
        "Divides the logits of recently seen tokens.",
        "1 = off; > 1.2 hurts quality",
        "1.0-1.1",
    ),
    PresetField(
        "repeat_last_n",
        "Penalty window",
        "repetition",
        "int",
        _f("repeat_last_n"),
        "Last n tokens considered by the repetition penalties.",
        "0 = off",
        "64-256",
    ),
    PresetField(
        "presence_penalty",
        "Presence penalty",
        "repetition",
        "num",
        _same("presence_penalty"),
        "Penalizes any token already present.",
        "-2..2; > 1.5 may mix languages",
        "0-1.5",
        common=True,
    ),
    PresetField(
        "frequency_penalty",
        "Frequency penalty",
        "repetition",
        "num",
        _same("frequency_penalty"),
        "Penalizes tokens by how often they appeared.",
        "-2..2",
        "0-0.5",
        common=True,
    ),
    PresetField(
        "dry_multiplier",
        "DRY multiplier",
        "repetition",
        "num",
        _f("dry_multiplier"),
        "Don't Repeat Yourself: penalizes extending repeated sequences.",
        "0 = off",
        "0.8",
    ),
    PresetField(
        "dry_base",
        "DRY base",
        "repetition",
        "num",
        _f("dry_base"),
        "Growth of the DRY penalty with the repeated length.",
        ">= 1",
        "1.75",
    ),
    PresetField(
        "dry_allowed_length",
        "DRY allowed length",
        "repetition",
        "int",
        _f("dry_allowed_length"),
        "Repeats up to this length are not penalized.",
        "",
        "2",
    ),
    PresetField(
        "dry_penalty_last_n",
        "DRY window",
        "repetition",
        "int",
        _f("dry_penalty_last_n"),
        "Tokens scanned for repetitions.",
        "0 = off",
        "-",
    ),
    PresetField(
        "max_tokens",
        "Default max output tokens",
        "output",
        "int",
        _same("max_tokens"),
        "Applied when the client sends none.",
        "",
        "-",
        anthropic="max_tokens",
        common=True,
    ),
    PresetField(
        "min_tokens",
        "Min output tokens",
        "output",
        "int",
        _f(None, "min_tokens"),
        "EOS is suppressed until this many tokens were generated.",
        "0 = off",
        "0",
    ),
    PresetField(
        "stop",
        "Stop sequences",
        "output",
        "lines",
        _same("stop"),
        "Generation stops at any of these strings (max 8).",
        "",
        "-",
        anthropic="stop_sequences",
        common=True,
    ),
    PresetField(
        "seed",
        "Seed",
        "output",
        "int",
        _same("seed"),
        "Fixed RNG seed: repeatable sampling on the same engine and batch.",
        "",
        "-",
        common=True,
    ),
    PresetField(
        "response_format",
        "Output mode",
        "output",
        "choice",
        _same("response_format"),
        "Default response_format: json_object constrains the output to valid JSON "
        "(also instruct the model to answer in JSON).",
        "",
        "text",
        choices=("text", "json_object"),
    ),
    PresetField(
        "logit_bias",
        "Logit bias",
        "output",
        "json",
        _f("logit_bias", "logit_bias"),
        "Token id -> bias (-100..100, max 64); -100 bans a token. Token ids are model-specific.",
        "",
        "-",
    ),
    PresetField(
        "bad_words",
        "Banned words",
        "output",
        "lines",
        _f(None, "bad_words"),
        "Words that are never generated (max 32).",
        "",
        "-",
    ),
    PresetField(
        "ignore_eos",
        "Ignore end-of-sequence",
        "output",
        "bool",
        _f("ignore_eos", "ignore_eos"),
        "Generate until max tokens even after EOS (benchmarks only). Clients can never set it.",
        "",
        "off",
    ),
    PresetField(
        "logprobs_allowed",
        "Logprobs",
        "output",
        "bool",
        _ALL,
        "Off removes logprobs / top_logprobs from requests (privacy, cost).",
        "",
        "allowed",
    ),
    PresetField(
        "system_prompt",
        "System prompt",
        "reasoning",
        "text",
        _ALL,
        "Prepended system message (enforced = placed first and always kept).",
        "",
        "-",
    ),
    PresetField(
        "reasoning_effort",
        "Reasoning effort",
        "reasoning",
        "choice",
        _same("reasoning_effort"),
        "OpenAI reasoning_effort (none disables thinking on llama.cpp).",
        "",
        "-",
        choices=("none", "minimal", "low", "medium", "high", "xhigh", "max"),
        common=True,
    ),
    PresetField(
        "reasoning_budget",
        "Reasoning budget (tokens)",
        "reasoning",
        "int",
        _f("reasoning_budget_tokens", "thinking_token_budget"),
        "Maximum thinking tokens before the answer is forced.",
        "-1 = unlimited",
        "-",
    ),
    PresetField(
        "enable_thinking",
        "Thinking mode",
        "reasoning",
        "bool",
        _f("chat_template_kwargs.enable_thinking", "chat_template_kwargs.enable_thinking"),
        "chat_template_kwargs.enable_thinking for templates that support it (Qwen3 family...).",
        "",
        "-",
    ),
    PresetField(
        "tools_enabled",
        "Tools",
        "tools",
        "bool",
        _ALL,
        "Off removes tools / tool_choice from requests.",
        "",
        "allowed",
    ),
    PresetField(
        "parallel_tool_calls",
        "Parallel tool calls",
        "tools",
        "bool",
        _f("parallel_tool_calls", "parallel_tool_calls"),
        "Allow several tool calls in one turn (template support needed).",
        "",
        "-",
    ),
    PresetField(
        "context_length",
        "Max prompt context (tokens)",
        "context",
        "int",
        _ALL,
        "Prompts estimated longer are refused with 400 before reaching the GPU.",
        "",
        "-",
    ),
    PresetField(
        "cache_prompt",
        "Prompt cache reuse",
        "context",
        "bool",
        _f("cache_prompt"),
        "Reuse the KV cache of a previous request with the same prefix.",
        "on = faster, results may differ slightly",
        "on",
    ),
    PresetField(
        "truncate_prompt_tokens",
        "Truncate prompt to (tokens)",
        "context",
        "int",
        _f(None, "truncate_prompt_tokens"),
        "Keep only the last N prompt tokens instead of failing.",
        "",
        "-",
    ),
)
FIELD_BY_KEY = {f.key: f for f in FIELDS}
_SPECIAL = {
    "max_tokens", "stop", "system_prompt", "tools_enabled", "context_length", "enable_thinking",
    "response_format", "logprobs_allowed",
}  # fmt: skip


def request_field(key: str, runtime: str, endpoint: str) -> str | None:
    """Request field of ``key`` on ``runtime`` for ``endpoint`` (``None`` = not sent)."""
    spec = FIELD_BY_KEY.get(key)
    if spec is None:
        return None
    if endpoint.startswith("/v1/messages"):
        return spec.anthropic
    if runtime not in RUNTIMES:  # openai-compatible upstream: the common set only
        return key if spec.common else None
    if endpoint not in EXTENDED_ENDPOINTS and not spec.common:
        legacy = {"top_k", "min_p", "typical_p", "repeat_penalty", "reasoning_budget"}
        if key not in legacy:
            return None
    value = spec.fields.get(runtime)
    return value or None


def supported(key: str, runtime: str) -> bool:
    spec = FIELD_BY_KEY.get(key)
    return spec is not None and spec.fields.get(runtime) is not None


def find_preset(
    presets: Mapping[str, ModelPreset], *names: str | None
) -> tuple[str, ModelPreset] | None:
    """Preset of the first name (resolved model, then requested alias): exact key first,
    then ``fnmatch`` patterns in file order."""
    candidates = [n for n in names if n]
    for name in candidates:
        if name in presets:
            return name, presets[name]
    for name in candidates:
        for key, preset in presets.items():
            if any(c in key for c in "*?[") and fnmatch.fnmatchcase(name, key):
                return key, preset
    return None


def _set(payload: dict[str, Any], field: str, value: Any, enforce: bool) -> bool:
    if field in payload and payload[field] is not None and not enforce:
        return False
    payload[field] = value
    return True


def apply_preset(  # noqa: PLR0915 - one branch per special key
    payload: Mapping[str, Any],
    preset: ModelPreset,
    *,
    endpoint: str,
    runtime: str,
) -> tuple[dict[str, Any], list[str]]:
    """Return (new payload, applied keys). Never mutates ``payload``."""
    out = copy.deepcopy(dict(payload))
    applied: list[str] = []
    values = preset.values()
    enforced = set(preset.enforce)
    anthropic = endpoint.startswith("/v1/messages")
    chat = endpoint == "/v1/chat/completions"
    for key, value in values.items():
        if key in _SPECIAL:
            continue
        field = request_field(key, runtime, endpoint)
        if field is None:
            continue
        if isinstance(value, tuple):
            value = list(value)  # noqa: PLW2901
        elif isinstance(value, dict):
            value = dict(value)  # noqa: PLW2901
        if _set(out, field, value, key in enforced):
            applied.append(key)
    if "max_tokens" in values:
        fields = ("max_tokens",) if anthropic else ("max_tokens", "max_completion_tokens")
        client_set = any(out.get(f) is not None for f in fields)
        if "max_tokens" in enforced or not client_set:
            for f in fields:
                out.pop(f, None)
            out["max_tokens"] = values["max_tokens"]
            applied.append("max_tokens")
    if "stop" in values:
        field = "stop_sequences" if anthropic else "stop"
        if _set(out, field, list(values["stop"]), "stop" in enforced):
            applied.append("stop")
    if "response_format" in values and request_field("response_format", runtime, endpoint):  # noqa: SIM102
        if _set(out, "response_format", {"type": values["response_format"]},
                "response_format" in enforced):  # fmt: skip
            applied.append("response_format")
    if "enable_thinking" in values and chat and request_field("enable_thinking", runtime, endpoint):
        kwargs = out.get("chat_template_kwargs")
        kwargs = dict(kwargs) if isinstance(kwargs, dict) else {}
        if "enable_thinking" not in kwargs or "enable_thinking" in enforced:
            kwargs["enable_thinking"] = values["enable_thinking"]
            out["chat_template_kwargs"] = kwargs
            applied.append("enable_thinking")
    if preset.logprobs_allowed is False and not anthropic:
        removed = [k for k in LOGPROB_FIELDS if k in out]
        for key in removed:
            out.pop(key)
        if removed:
            applied.append("logprobs_allowed")
    if values.get("tools_enabled") is False:
        removed = [k for k in ("tools", "tool_choice", "functions", "function_call") if k in out]
        for key in removed:
            out.pop(key)
        if removed:
            applied.append("tools_enabled")
    prompt = values.get("system_prompt")
    if prompt and _apply_system(
        out, prompt, anthropic=anthropic, chat=chat, enforce="system_prompt" in enforced
    ):
        applied.append("system_prompt")
    return out, applied


def clamp_ranges(
    payload: dict[str, Any], preset: ModelPreset, *, endpoint: str, runtime: str
) -> list[str]:
    """Clamp client values into ``preset.ranges`` (in place); returns the clamped keys."""
    clamped: list[str] = []
    for key, bound in preset.ranges.items():
        if key == "max_tokens":
            fields: tuple[str, ...] = ("max_tokens", "max_completion_tokens", "max_output_tokens")
        else:
            field = request_field(key, runtime, endpoint)
            fields = (field,) if field else ()
        for field in fields:
            value = payload.get(field)
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            new: float = value
            if bound.min is not None and new < bound.min:
                new = bound.min
            if bound.max is not None and new > bound.max:
                new = bound.max
            if new != value:
                payload[field] = int(new) if isinstance(value, int) else float(new)
                clamped.append(key)
    return clamped


def strip_client_only(payload: dict[str, Any]) -> list[str]:
    """Remove request fields reserved to the administrator (``ignore_eos``)."""
    removed = [k for k in ("ignore_eos",) if k in payload]
    for key in removed:
        payload.pop(key)
    return removed


def preview(
    preset: ModelPreset,
    *,
    runtime: str,
    endpoint: str = "/v1/chat/completions",
    sample: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What the API front sends to ``runtime`` for ``sample`` (console preview)."""
    body: dict[str, Any] = dict(sample or {})
    body.setdefault("model", "<model>")
    body.setdefault("messages", [{"role": "user", "content": "Hello"}])
    stripped = strip_client_only(body)
    out, applied = apply_preset(body, preset, endpoint=endpoint, runtime=runtime)
    clamped = clamp_ranges(out, preset, endpoint=endpoint, runtime=runtime)
    unsupported = [k for k in preset.values() if not supported(k, runtime)]
    return {
        "payload": out,
        "applied": applied,
        "clamped": clamped,
        "stripped": stripped,
        "unsupported": unsupported,
    }


def _apply_system(
    out: dict[str, Any], prompt: str, *, anthropic: bool, chat: bool, enforce: bool
) -> bool:
    if anthropic:
        current = out.get("system")
        if not current:
            out["system"] = prompt
            return True
        if enforce:
            if isinstance(current, list):
                out["system"] = [{"type": "text", "text": prompt}, *current]
            else:
                out["system"] = f"{prompt}\n\n{current}"
            return True
        return False
    if not chat:
        return False
    messages = out.get("messages")
    if not isinstance(messages, list):
        return False
    has_system = any(
        isinstance(m, dict) and m.get("role") in ("system", "developer") for m in messages
    )
    if has_system and not enforce:
        return False
    out["messages"] = [{"role": "system", "content": prompt}, *messages]
    return True


def requested_output(payload: Mapping[str, Any]) -> int | None:
    for field in ("max_completion_tokens", "max_tokens", "max_output_tokens"):
        value = payload.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def cap_output(payload: dict[str, Any], cap: int, *, endpoint: str) -> bool:
    """Clamp (or set) the output budget to ``cap``; True when the payload changed."""
    if endpoint == "/v1/responses":
        fields: tuple[str, ...] = ("max_output_tokens",)
    elif endpoint.startswith("/v1/messages"):
        fields = ("max_tokens",)
    else:
        fields = ("max_tokens", "max_completion_tokens")
    changed = False
    present = [f for f in fields if isinstance(payload.get(f), int)]
    for f in present:
        if payload[f] > cap:
            payload[f] = cap
            changed = True
    if not present:
        payload[fields[0]] = cap
        changed = True
    return changed


__all__ = [
    "FIELDS",
    "FIELD_BY_KEY",
    "GROUPS",
    "PRESET_KEYS",
    "RANGE_KEYS",
    "SAMPLER_NAMES",
    "Bound",
    "ModelPreset",
    "PresetField",
    "apply_preset",
    "cap_output",
    "clamp_ranges",
    "find_preset",
    "preview",
    "request_field",
    "requested_output",
    "strip_client_only",
    "supported",
]
