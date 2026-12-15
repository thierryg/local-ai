"""Which proxied endpoint each runtime serves (Strategy data, no ``if runtime == ...``).

Verified 2026-12-15 against docs/research/runtimes.md §3 (Ollama), §4 (llama.cpp), §5 (vLLM),
§15 (comparison table) and §16 (Anthropic Messages matrix): Ollama has ``/v1/messages`` but
**no** ``count_tokens``; llama.cpp and vLLM have both. Retrieval/cancel sub-routes of
``/v1/responses`` (``GET /v1/responses/{id}``...) are documented for none of the three
managed runtimes; a static upstream may declare them (``api_front.upstreams[].capabilities``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# capability key -> (method, path regex). Order matters: first match wins.
CHAT = "chat_completions"
CHAT_INPUT_TOKENS = "chat_completions_input_tokens"
COMPLETIONS = "completions"
EMBEDDINGS = "embeddings"
RESPONSES = "responses"
RESPONSES_INPUT_TOKENS = "responses_input_tokens"
RESPONSES_COMPACT = "responses_compact"
RESPONSES_RETRIEVE = "responses_retrieve"
MESSAGES = "messages"
COUNT_TOKENS = "count_tokens"
AUDIO_SPEECH = "audio_speech"
AUDIO_TRANSCRIPTIONS = "audio_transcriptions"
AUDIO_TRANSLATIONS = "audio_translations"


@dataclass(frozen=True)
class Route:
    capability: str
    method: str
    pattern: re.Pattern[str]
    template: str
    """Path label for metrics and logs (bounded cardinality)."""
    body: str = "json"
    """``json`` (model in the JSON body), ``multipart`` (model form field) or ``none``."""


def _r(cap: str, method: str, regex: str, template: str, body: str = "json") -> Route:
    return Route(cap, method, re.compile(regex), template, body)


ROUTES: tuple[Route, ...] = (
    _r(CHAT_INPUT_TOKENS, "POST", r"^/v1/chat/completions/input_tokens$",
       "/v1/chat/completions/input_tokens"),
    _r(CHAT, "POST", r"^/v1/chat/completions$", "/v1/chat/completions"),
    _r(COMPLETIONS, "POST", r"^/v1/completions$", "/v1/completions"),
    _r(EMBEDDINGS, "POST", r"^/v1/embeddings$", "/v1/embeddings"),
    _r(RESPONSES_INPUT_TOKENS, "POST", r"^/v1/responses/input_tokens$",
       "/v1/responses/input_tokens"),
    _r(RESPONSES_COMPACT, "POST", r"^/v1/responses/compact$", "/v1/responses/compact"),
    _r(RESPONSES, "POST", r"^/v1/responses$", "/v1/responses"),
    _r(RESPONSES_RETRIEVE, "GET", r"^/v1/responses/[A-Za-z0-9_-]{1,128}(/input_items)?$",
       "/v1/responses/{id}", "none"),
    _r(RESPONSES_RETRIEVE, "DELETE", r"^/v1/responses/[A-Za-z0-9_-]{1,128}$",
       "/v1/responses/{id}", "none"),
    _r(RESPONSES_RETRIEVE, "POST", r"^/v1/responses/[A-Za-z0-9_-]{1,128}/cancel$",
       "/v1/responses/{id}/cancel", "none"),
    _r(COUNT_TOKENS, "POST", r"^/v1/messages/count_tokens$", "/v1/messages/count_tokens"),
    _r(MESSAGES, "POST", r"^/v1/messages$", "/v1/messages"),
    _r(AUDIO_SPEECH, "POST", r"^/v1/audio/speech$", "/v1/audio/speech"),
    _r(AUDIO_TRANSCRIPTIONS, "POST", r"^/v1/audio/transcriptions$",
       "/v1/audio/transcriptions", "multipart"),
    _r(AUDIO_TRANSLATIONS, "POST", r"^/v1/audio/translations$",
       "/v1/audio/translations", "multipart"),
)  # fmt: skip

RUNTIME_CAPABILITIES: dict[str, frozenset[str]] = {
    # runtimes.md §4: chat, completions, responses, embeddings (needs --embeddings or an
    # embedding model), /v1/audio/speech, /v1/responses/input_tokens,
    # /v1/chat/completions/input_tokens; §16: /v1/messages + count_tokens.
    "llama.cpp": frozenset(
        {CHAT, CHAT_INPUT_TOKENS, COMPLETIONS, EMBEDDINGS, RESPONSES, RESPONSES_INPUT_TOKENS,
         MESSAGES, COUNT_TOKENS, AUDIO_SPEECH}
    ),
    # runtimes.md §5 and §16 (v0.35.0): chat, completions, embeddings, responses, messages,
    # count_tokens. Audio routes not verified for the pinned release: not proxied.
    "vllm": frozenset({CHAT, COMPLETIONS, EMBEDDINGS, RESPONSES, MESSAGES, COUNT_TOKENS}),
    # runtimes.md §3: chat, completions, embeddings, responses (+ compact), audio
    # transcriptions/translations/speech; §16: /v1/messages since v0.14.0, NO count_tokens.
    "ollama": frozenset(
        {CHAT, COMPLETIONS, EMBEDDINGS, RESPONSES, RESPONSES_COMPACT, MESSAGES, AUDIO_SPEECH,
         AUDIO_TRANSCRIPTIONS, AUDIO_TRANSLATIONS}
    ),
    "openai-compatible": frozenset({CHAT, COMPLETIONS, EMBEDDINGS}),
}  # fmt: skip

ALL_CAPABILITIES = frozenset(r.capability for r in ROUTES)


def match_route(method: str, path: str) -> Route | None:
    for route in ROUTES:
        if route.method == method and route.pattern.match(path):
            return route
    return None


def path_known(path: str) -> bool:
    """True when ``path`` is a proxied route for some method (405 vs 404)."""
    return any(r.pattern.match(path) for r in ROUTES)


def capabilities_for(runtime: str, override: tuple[str, ...] | None = None) -> frozenset[str]:
    if override is not None:
        return frozenset(c for c in override if c in ALL_CAPABILITIES)
    return RUNTIME_CAPABILITIES.get(runtime, RUNTIME_CAPABILITIES["openai-compatible"])
