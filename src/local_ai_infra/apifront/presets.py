"""Per-model generation presets applied by the API front (``presets:`` of ai-policy.yaml).

A preset holds **default** generation parameters for a served model (or an alias, or an
``fnmatch`` pattern): temperature, top_p, top_k, min_p, typical_p, repetition/presence/
frequency penalties, max tokens, stop sequences, seed, system prompt, reasoning effort and
budget, tool calling on/off.

Precedence (docs/administration/api-front.md §Presets)::

    value sent by the client  >  preset default  >  runtime default

A key listed in ``enforce`` reverses the first rule: the preset value replaces what the
client sent (for ``system_prompt``: the admin's system prompt is put **before** the
client's). The output cap of the limits (``limits.max_output_tokens``) is applied after
presets and always wins.

Parameter names differ per dialect and runtime; :func:`apply_preset` only writes what the
target accepts (sources in docs/administration/console-coverage.md):

* OpenAI chat/completions: ``temperature``, ``top_p``, ``presence_penalty``,
  ``frequency_penalty``, ``max_tokens``, ``stop``, ``seed``, ``reasoning_effort``;
  ``top_k``/``min_p``/``typical_p``/``repeat_penalty`` on llama.cpp;
  ``top_k``/``min_p``/``repetition_penalty``/``thinking_token_budget`` on vLLM. Ollama's
  ``/v1`` ignores ``top_k`` and ``repeat_penalty`` (not in its request struct): not sent.
* Anthropic messages: ``temperature``, ``top_p``, ``top_k``, ``max_tokens``,
  ``stop_sequences``, ``system``.
"""

from __future__ import annotations

import copy
import fnmatch
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field, field_validator

from local_ai_infra.settings.base import StrictModel

PRESET_KEYS = (
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "typical_p",
    "repeat_penalty",
    "presence_penalty",
    "frequency_penalty",
    "max_tokens",
    "stop",
    "seed",
    "system_prompt",
    "reasoning_effort",
    "reasoning_budget",
    "tools_enabled",
    "context_length",
)
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


class ModelPreset(StrictModel):
    """Generation defaults of one served model. ``None`` = not set."""

    description: str = Field("", max_length=200)
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    top_p: float | None = Field(None, gt=0.0, le=1.0)
    top_k: int | None = Field(None, ge=0, le=1000)
    min_p: float | None = Field(None, ge=0.0, le=1.0)
    typical_p: float | None = Field(None, gt=0.0, le=1.0)
    repeat_penalty: float | None = Field(None, ge=0.0, le=2.0)
    presence_penalty: float | None = Field(None, ge=-2.0, le=2.0)
    frequency_penalty: float | None = Field(None, ge=-2.0, le=2.0)
    max_tokens: int | None = Field(None, ge=1, le=1_048_576)
    stop: tuple[str, ...] = Field(default=(), max_length=8)
    seed: int | None = Field(None, ge=0, le=2**32 - 1)
    system_prompt: str | None = Field(None, max_length=8000)
    reasoning_effort: ReasoningEffort | None = None
    reasoning_budget: int | None = Field(None, ge=-1, le=1_048_576)
    tools_enabled: bool | None = None
    """``False`` removes ``tools``/``tool_choice`` from requests (refuses tool calling)."""
    context_length: int | None = Field(None, ge=256, le=4_194_304)
    """Prompts estimated longer than this are refused with 400 (before reaching the GPU)."""
    enforce: tuple[str, ...] = ()
    """Keys whose preset value replaces the client's value."""

    @field_validator("stop")
    @classmethod
    def _stops(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            if not item or len(item) > 64:
                raise ValueError("stop sequences: 1..64 characters each")
        return value

    @field_validator("enforce")
    @classmethod
    def _enforce(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = sorted(set(value) - set(PRESET_KEYS))
        if unknown:
            raise ValueError(f"enforce: unknown key(s) {', '.join(unknown)}")
        return value

    def values(self) -> dict[str, Any]:
        data = self.model_dump(exclude={"description", "enforce"})
        return {k: v for k, v in data.items() if v is not None and v != ()}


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


# Request field per preset key, per (dialect, runtime). ``None`` = not supported there.
_OPENAI_COMMON = {
    "temperature": "temperature",
    "top_p": "top_p",
    "presence_penalty": "presence_penalty",
    "frequency_penalty": "frequency_penalty",
    "seed": "seed",
    "reasoning_effort": "reasoning_effort",
}
_OPENAI_RUNTIME: dict[str, dict[str, str]] = {
    "llama.cpp": {
        "top_k": "top_k",
        "min_p": "min_p",
        "typical_p": "typical_p",
        "repeat_penalty": "repeat_penalty",
    },
    "vllm": {
        "top_k": "top_k",
        "min_p": "min_p",
        "repeat_penalty": "repetition_penalty",
        "reasoning_budget": "thinking_token_budget",
    },
    "ollama": {},
    "openai-compatible": {},
}
_ANTHROPIC = {"temperature": "temperature", "top_p": "top_p", "top_k": "top_k"}


def _set(payload: dict[str, Any], field: str, value: Any, enforce: bool) -> bool:
    if field in payload and payload[field] is not None and not enforce:
        return False
    payload[field] = value
    return True


def apply_preset(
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
    chat = endpoint in ("/v1/chat/completions",)
    if anthropic:
        mapping = dict(_ANTHROPIC)
    else:
        mapping = {**_OPENAI_COMMON, **_OPENAI_RUNTIME.get(runtime, {})}
    for key, field in mapping.items():
        if key in values and _set(out, field, values[key], key in enforced):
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
    "PRESET_KEYS",
    "ModelPreset",
    "apply_preset",
    "cap_output",
    "find_preset",
    "requested_output",
]
