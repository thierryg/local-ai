"""Token usage read from upstream responses, without keeping their content.

Sources (verified 2026-12-15, docs/research/clients.md §§2-4):

* OpenAI chat/completions/embeddings: ``usage.prompt_tokens`` / ``usage.completion_tokens``
  (streamed only in the final chunk when the client asked ``stream_options.include_usage``;
  the front never changes the request to force it);
* OpenAI Responses: ``usage.input_tokens`` / ``output_tokens``, streamed in
  ``response.completed`` -> ``response.usage``;
* Anthropic Messages: ``message.usage.input_tokens`` in ``message_start`` and cumulative
  ``usage.output_tokens`` in ``message_delta``.

Only the numbers are kept; the bytes pass through untouched.
"""

from __future__ import annotations

import json
from typing import Any

MAX_LINE = 1 << 20  # longer SSE lines are skipped (not parsed), never buffered further
MAX_JSON = 8 << 20  # non-streamed bodies above this size are not parsed for usage


class UsageTracker:
    def __init__(self, *, sse: bool) -> None:
        self.sse = sse
        self.prompt_tokens: int | None = None
        self.completion_tokens: int | None = None
        self._line = bytearray()
        self._skip_line = False
        self._body = bytearray()
        self._body_overflow = False

    def feed(self, chunk: bytes) -> None:
        if self.sse:
            self._feed_sse(chunk)
        elif not self._body_overflow:
            if len(self._body) + len(chunk) > MAX_JSON:
                self._body_overflow = True
                self._body.clear()
            else:
                self._body.extend(chunk)

    def finish(self) -> None:
        if self.sse:
            if self._line and not self._skip_line:
                self._parse_line(bytes(self._line))
            self._line.clear()
        elif self._body and not self._body_overflow:
            self._observe_bytes(bytes(self._body))
            self._body.clear()

    def _feed_sse(self, chunk: bytes) -> None:
        start = 0
        while True:
            end = chunk.find(b"\n", start)
            if end < 0:
                piece = chunk[start:]
                if not self._skip_line:
                    if len(self._line) + len(piece) > MAX_LINE:
                        self._skip_line = True
                        self._line.clear()
                    else:
                        self._line.extend(piece)
                return
            if not self._skip_line:
                self._line.extend(chunk[start:end])
                self._parse_line(bytes(self._line))
            self._line.clear()
            self._skip_line = False
            start = end + 1

    def _parse_line(self, line: bytes) -> None:
        line = line.rstrip(b"\r")
        if not line.startswith(b"data:"):
            return
        data = line[5:].strip()
        if not data or data == b"[DONE]" or b"tokens" not in data:
            return
        self._observe_bytes(data)

    def _observe_bytes(self, data: bytes) -> None:
        try:
            obj = json.loads(data)
        except ValueError:
            return
        if isinstance(obj, dict):
            self._observe(obj)

    def _observe(self, obj: dict[str, Any]) -> None:
        candidates: list[Any] = [obj.get("usage")]
        for key in ("message", "response"):
            inner = obj.get(key)
            if isinstance(inner, dict):
                candidates.append(inner.get("usage"))
        # count_tokens answers ({"input_tokens": n}) are deliberately not counted: no
        # generation happened, they would inflate local_ai_api_tokens_total.
        for usage in candidates:
            if not isinstance(usage, dict):
                continue
            prompt = _int(usage.get("prompt_tokens", usage.get("input_tokens")))
            completion = _int(usage.get("completion_tokens", usage.get("output_tokens")))
            if prompt is not None:
                self.prompt_tokens = max(prompt, self.prompt_tokens or 0)
            if completion is not None:
                self.completion_tokens = max(completion, self.completion_tokens or 0)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if value >= 0 else None
