"""Synthetic streaming probe against an OpenAI-compatible ``/v1/chat/completions`` endpoint.

Measured as the client experiences it (decision D-04; the only latency source for Ollama
and the only TTFT source for llama.cpp):

* **TTFT**: request start -> first streamed chunk carrying generated text.
* **Inter-token latency**: gaps between consecutive text-bearing chunks. A chunk usually
  carries one token; runtimes that batch several tokens per chunk inflate the gap, so the
  value is "per streamed chunk" (documented in docs/monitoring/architecture.md).
* **Decode tokens/s**: ``(completion_tokens - 1) / (t_last_chunk - t_first_chunk)``; the
  token count comes from the final ``usage`` chunk (``stream_options.include_usage``) when
  the server supports it, else from the chunk count.
* **E2E latency**, prompt/completion token counts, and a bounded error class (used as a
  Prometheus label, so the set is closed): ``connect``, ``timeout``, ``transport``,
  ``http_4xx``, ``http_5xx``, ``protocol``, ``stream_error``, ``empty_response``.

The prompt is fixed and deterministic (``temperature=0``, ``seed=0``, small ``max_tokens``).
The bearer token is read from a file and only ever placed in the Authorization header.
"""

from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean, median
from typing import Any

import httpx

from local_ai_infra.core.errors import ConfigError, PermissionDeniedError

DEFAULT_PROMPT = "Count from 1 to 20, separated by spaces. Reply with the numbers only."
ERROR_CLASSES = (
    "connect",
    "timeout",
    "transport",
    "http_4xx",
    "http_5xx",
    "protocol",
    "stream_error",
    "empty_response",
)


@dataclass(frozen=True)
class TokenFile:
    token: str = field(repr=False)
    path: Path
    loose_permissions: bool
    """True when group or others can read the file (callers warn; the token is still used)."""


def read_token_file(path: Path) -> TokenFile:
    """Read a bearer token from ``path`` (first line, stripped). Never logs the value."""
    try:
        info = path.stat()
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"token file not found: {path}") from exc
    except PermissionError as exc:
        raise PermissionDeniedError(
            f"cannot read token file {path}", hint="run as a user allowed to read it"
        ) from exc
    token = text.strip().splitlines()[0].strip() if text.strip() else ""
    if not token:
        raise ConfigError(f"token file is empty: {path}")
    loose = bool(info.st_mode & (stat.S_IRGRP | stat.S_IROTH))
    return TokenFile(token, path, loose)


@dataclass(frozen=True)
class ProbeTarget:
    url: str
    model: str
    runtime: str = "unknown"
    token: str | None = field(default=None, repr=False)

    @property
    def endpoint(self) -> str:
        base = self.url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"


@dataclass
class ProbeResult:
    url: str
    model: str
    runtime: str
    ok: bool = False
    error_class: str | None = None
    error: str | None = None
    http_status: int | None = None
    ttft_seconds: float | None = None
    e2e_seconds: float | None = None
    inter_token_latencies: list[float] = field(default_factory=list)
    tokens_per_second: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    usage_reported: bool = False
    chunks: int = 0
    stream_options_supported: bool | None = None

    @property
    def itl_mean(self) -> float | None:
        return fmean(self.inter_token_latencies) if self.inter_token_latencies else None

    @property
    def itl_p50(self) -> float | None:
        return median(self.inter_token_latencies) if self.inter_token_latencies else None

    @property
    def itl_p95(self) -> float | None:
        values = sorted(self.inter_token_latencies)
        if not values:
            return None
        return values[min(len(values) - 1, round(0.95 * (len(values) - 1)))]

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "model": self.model,
            "runtime": self.runtime,
            "ok": self.ok,
            "error_class": self.error_class,
            "error": self.error,
            "http_status": self.http_status,
            "ttft_seconds": self.ttft_seconds,
            "e2e_seconds": self.e2e_seconds,
            "inter_token_latency_seconds": {
                "mean": self.itl_mean,
                "p50": self.itl_p50,
                "p95": self.itl_p95,
                "samples": len(self.inter_token_latencies),
            },
            "tokens_per_second": self.tokens_per_second,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "usage_reported": self.usage_reported,
            "chunks": self.chunks,
            "stream_options_supported": self.stream_options_supported,
        }


class _StreamFailure(Exception):
    def __init__(self, error_class: str, message: str) -> None:
        super().__init__(message)
        self.error_class = error_class


def iter_sse_data(lines: Iterator[str]) -> Iterator[str]:
    """Yield the payload of each SSE ``data:`` field; comments and other fields are skipped."""
    for line in lines:
        if line.startswith("data:"):
            yield line[5:].lstrip(" ")


def _chunk_text(chunk: dict[str, Any]) -> str:
    choices = chunk.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ""
    delta = choices[0].get("delta") or {}
    parts = [delta.get(k) for k in ("content", "reasoning_content", "reasoning")]
    return "".join(p for p in parts if isinstance(p, str))


class ProbeClient:
    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.perf_counter,
        timeout: float = 60.0,
        max_tokens: int = 32,
        prompt: str = DEFAULT_PROMPT,
        verify: bool | str = True,
    ) -> None:
        self.transport = transport
        self.clock = clock
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.prompt = prompt
        self.verify = verify

    def _payload(self, model: str, with_usage: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": self.prompt}],
            "stream": True,
            "max_tokens": self.max_tokens,
            "temperature": 0,
            "seed": 0,
        }
        if with_usage:
            payload["stream_options"] = {"include_usage": True}
        return payload

    def run(self, target: ProbeTarget) -> ProbeResult:
        result = ProbeResult(target.url, target.model, target.runtime)
        headers = {"Accept": "text/event-stream", "User-Agent": "local-ai-probe"}
        if target.token:
            headers["Authorization"] = f"Bearer {target.token}"
        timeout = httpx.Timeout(self.timeout, connect=min(5.0, self.timeout))
        with httpx.Client(transport=self.transport, timeout=timeout, verify=self.verify) as client:
            try:
                retry = self._attempt(client, target, headers, result, with_usage=True)
                if retry:
                    result.stream_options_supported = False
                    self._attempt(client, target, headers, result, with_usage=False)
            except _StreamFailure as exc:
                result.error_class, result.error = exc.error_class, str(exc)
            except httpx.ConnectError as exc:
                result.error_class, result.error = "connect", _short(exc)
            except httpx.TimeoutException as exc:
                result.error_class, result.error = "timeout", _short(exc) or "timed out"
            except httpx.HTTPError as exc:
                result.error_class, result.error = "transport", _short(exc)
        result.ok = result.error_class is None
        return result

    def _attempt(
        self,
        client: httpx.Client,
        target: ProbeTarget,
        headers: dict[str, str],
        result: ProbeResult,
        *,
        with_usage: bool,
    ) -> bool:
        """Run one request. Return True when it must be retried without ``stream_options``."""
        start = self.clock()
        payload = self._payload(target.model, with_usage)
        with client.stream("POST", target.endpoint, json=payload, headers=headers) as response:
            result.http_status = response.status_code
            if response.status_code >= 400:
                body = response.read().decode("utf-8", "replace")[:300]
                if with_usage and response.status_code in (400, 422) and "stream_options" in body:
                    return True
                kind = "http_4xx" if response.status_code < 500 else "http_5xx"
                raise _StreamFailure(kind, f"HTTP {response.status_code}: {body.strip()}")
            if with_usage:
                result.stream_options_supported = True
            first: float | None = None
            last: float | None = None
            for data in iter_sse_data(response.iter_lines()):
                if data.strip() == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError as exc:
                    raise _StreamFailure("protocol", f"invalid JSON chunk: {exc}") from exc
                if not isinstance(chunk, dict):
                    raise _StreamFailure("protocol", "chunk is not a JSON object")
                if chunk.get("error"):
                    raise _StreamFailure("stream_error", json.dumps(chunk["error"])[:300])
                result.chunks += 1
                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    result.usage_reported = True
                    result.prompt_tokens = _int(usage.get("prompt_tokens"))
                    result.completion_tokens = _int(usage.get("completion_tokens"))
                if not _chunk_text(chunk):
                    continue
                now = self.clock()
                if first is None:
                    first = now
                    result.ttft_seconds = now - start
                elif last is not None:
                    result.inter_token_latencies.append(now - last)
                last = now
        end = self.clock()
        result.e2e_seconds = end - start
        if first is None or last is None:
            raise _StreamFailure("empty_response", "stream ended without generated text")
        generated = result.completion_tokens or (len(result.inter_token_latencies) + 1)
        if generated > 1 and last > first:
            result.tokens_per_second = (generated - 1) / (last - first)
        return False


def _int(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def _short(exc: BaseException) -> str:
    return str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__


def default_token_file(etc: Path) -> Path | None:
    """systemd credential (``LoadCredential=probe-token:...``) first, then /etc/local-ai."""
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred_dir and (Path(cred_dir) / "probe-token").is_file():
        return Path(cred_dir) / "probe-token"
    candidate = etc / "tokens" / "monitoring.token"
    return candidate if candidate.is_file() else None
