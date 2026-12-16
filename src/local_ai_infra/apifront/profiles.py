"""Use-case profiles: documented **starting points** for a model preset.

A profile is a set of preset values the console (or ``PUT /admin/api/ai/presets``) merges
into a model's preset in one click; the admin then adjusts them. They are deliberately
conservative and each value has a source; a model card's own recommendation (catalog
``generation_defaults``, shown as "from model card") always takes precedence over them.

Runtime-specific keys (DRY, XTC: llama.cpp only) are simply not sent to runtimes that do
not support them (:func:`local_ai_infra.apifront.presets.request_field`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.apifront.presets import ModelPreset

OPENAI_TEMPERATURE = (
    "https://platform.openai.com/docs/api-reference/chat/create#chat-create-temperature"
)
OPENAI_JSON_MODE = "https://platform.openai.com/docs/guides/structured-outputs#json-mode"
LLAMA_DEFAULTS = "https://github.com/ggml-org/llama.cpp/blob/b12977/tools/server/README.md"
MIN_P_PAPER = "https://arxiv.org/abs/2407.01082"
DRY_PR = "https://github.com/oobabooga/text-generation-webui/pull/5677"
XTC_PR = "https://github.com/oobabooga/text-generation-webui/pull/6335"
QWEN3_CARD = "https://huggingface.co/Qwen/Qwen3-8B-GGUF/blob/7c41481f57cb95916b40956ab2f0b139b296d974/README.md"
DEEPSEEK_R1_CARD = (
    "https://huggingface.co/deepseek-ai/DeepSeek-R1-0528-Qwen3-8B/blob/"
    "6e8885a6ff5c1dc5201574c8fd700323f23c25fa/README.md"
)


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    summary: str
    values: dict[str, Any]
    sources: tuple[str, ...]
    notes: tuple[str, ...] = field(default=())

    def apply(self, preset: ModelPreset | None) -> ModelPreset:
        """``preset`` with the profile's values (other keys, enforce and ranges kept)."""
        data = preset.model_dump() if preset is not None else {}
        data.update(self.values)
        data["profile"] = self.id
        return ModelPreset.model_validate(data)


PROFILES: tuple[Profile, ...] = (
    Profile(
        "code",
        "Code",
        "Focused, repeatable completions for code generation and review.",
        {"temperature": 0.2, "top_p": 0.95, "presence_penalty": 0.0, "frequency_penalty": 0.0},
        (OPENAI_TEMPERATURE,),
        (
            "Lower values like 0.2 make the output more focused and deterministic (OpenAI API "
            "reference). Coding models often publish their own values: prefer the model card.",
        ),
    ),
    Profile(
        "factual",
        "Factual Q&A / RAG",
        "Answers grounded in the prompt or retrieved documents; little invention.",
        {"temperature": 0.2, "top_p": 0.9, "min_p": 0.05, "presence_penalty": 0.0},
        (OPENAI_TEMPERATURE, LLAMA_DEFAULTS),
        ("min_p 0.05 is llama.cpp's own default.",),
    ),
    Profile(
        "extraction",
        "Extraction / JSON",
        "Structured output (fields, classification, JSON) parsed by a program.",
        {"temperature": 0.0, "response_format": "json_object", "seed": 0},
        (OPENAI_JSON_MODE, OPENAI_TEMPERATURE),
        (
            "JSON mode only guarantees valid JSON: also ask for JSON in the prompt, and use a "
            "per-request json_schema for an exact shape.",
            "Reasoning models (Qwen3 thinking mode) must not use greedy decoding: use the "
            "reasoning profile with JSON mode instead.",
        ),
    ),
    Profile(
        "creative",
        "Creative writing",
        "Varied, less predictable prose with repetition control.",
        {
            "temperature": 1.0,
            "top_p": 1.0,
            "min_p": 0.1,
            "dry_multiplier": 0.8,
            "dry_base": 1.75,
            "dry_allowed_length": 2,
            "xtc_probability": 0.5,
            "xtc_threshold": 0.1,
        },
        (MIN_P_PAPER, DRY_PR, XTC_PR),
        (
            "min_p 0.05-0.1 keeps high temperatures coherent (min-p paper); DRY and XTC values "
            "are the ones recommended by their authors; DRY and XTC apply on llama.cpp only.",
        ),
    ),
    Profile(
        "chat",
        "General chat",
        "Balanced assistant conversation: llama.cpp's server defaults made explicit.",
        {"temperature": 0.8, "top_k": 40, "top_p": 0.95, "min_p": 0.05},
        (LLAMA_DEFAULTS,),
    ),
    Profile(
        "reasoning",
        "Reasoning models",
        "Thinking models (Qwen3 thinking mode, DeepSeek-R1 distills): no greedy decoding, "
        "room for the reasoning trace.",
        {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0, "max_tokens": 32768},
        (QWEN3_CARD, DEEPSEEK_R1_CARD),
        (
            "Both cards: temperature 0.6, top-p 0.95; Qwen3: top-k 20, min-p 0, up to 32768 "
            "output tokens, and greedy decoding causes endless repetitions.",
        ),
    ),
)
BY_ID = {p.id: p for p in PROFILES}


def get_profile(profile_id: str) -> Profile:
    try:
        return BY_ID[profile_id]
    except KeyError:
        raise ValueError(f"unknown profile {profile_id!r} ({', '.join(BY_ID)})") from None


def to_json() -> list[dict[str, Any]]:
    return [
        {
            "id": p.id,
            "label": p.label,
            "summary": p.summary,
            "values": p.values,
            "sources": list(p.sources),
            "notes": list(p.notes),
            "starting_point": True,
        }
        for p in PROFILES
    ]


__all__ = ["BY_ID", "PROFILES", "Profile", "get_profile", "to_json"]
