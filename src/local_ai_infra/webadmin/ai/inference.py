"""Inference calls of the console (playground, benchmarks) through the API front.

The console talks to the API front on its loopback port (``api_front.internal_port``),
so presets, limits, routing and the access log apply exactly as for any client. It
authenticates with an **internal console token** (scope ``inference``, client
``console playground``): created on first use in the token store, its secret is kept in
``/var/lib/local-ai/web/console-inference.token`` (0600) and **never sent to the
browser**. Revoking it in the console simply makes the next run create a new one.

In demo mode (no real host services) a deterministic fake upstream answers instead, so
every page and test works without a runtime.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.i18n import gettext

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.webadmin.stores import TokenStore

TOKEN_CLIENT = "console playground"  # noqa: S105 - a client name, not a secret
TOKEN_FILE = "console-inference.token"  # noqa: S105 - a file name
GEN_KEYS = (
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "presence_penalty",
    "frequency_penalty",
    "max_tokens",
    "seed",
    "reasoning_effort",
)


class InternalToken:
    """Server-side secret of the console's own inference token."""

    def __init__(self, ctx: AppContext, tokens: TokenStore) -> None:
        self.ctx = ctx
        self.tokens = tokens
        self.path = ctx.paths.state / "web" / TOKEN_FILE
        self._lock = threading.Lock()

    def _read(self) -> str | None:
        try:
            secret = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return secret or None

    def secret(self, actor: str = "console") -> str:
        with self._lock:
            secret = self._read()
            if secret and self.tokens.match(secret, "inference") is not None:
                return secret
            with self.ctx.transaction("web-console-token") as tx:
                self.tokens.revoke_where(
                    tx, lambda r: r.client == TOKEN_CLIENT and r.scope == "inference"
                )
                _, secret = self.tokens.create(
                    tx,
                    TOKEN_CLIENT,
                    "inference",
                    actor,
                    extra={"internal": "console-playground"},
                )
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
            atomic_write(self.path, secret.encode(), 0o600)
            os.chmod(self.path, 0o600)
            return secret


# -- demo upstream ------------------------------------------------------------------------------
DEMO_MODELS = ("qwen3-8b", "mistral-small", "qwen3-8b-q4")


def _demo_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/v1/models":
        data = [{"id": m, "object": "model", "owned_by": "llama.cpp"} for m in DEMO_MODELS]
        return httpx.Response(200, json={"object": "list", "data": data})
    if request.url.path != "/v1/chat/completions":
        return httpx.Response(404, json={"error": {"message": "not found"}})
    body = json.loads(request.content or b"{}")
    model = str(body.get("model", "demo"))
    last = ""
    for m in body.get("messages", []):
        if isinstance(m, dict) and isinstance(m.get("content"), str):
            last = m["content"]
    limit = int(body.get("max_tokens") or 48)
    words = (
        f"[demo {model}] You asked: {last[:80]}. This is a deterministic demo answer "
        "produced without a runtime, to exercise streaming and metrics."
    ).split()
    words = (words * 4)[: max(1, min(limit, 120))]
    prompt_tokens = max(1, len(json.dumps(body.get("messages", []))) // 4)
    if not body.get("stream"):
        return httpx.Response(
            200,
            json={
                "id": "demo",
                "object": "chat.completion",
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": " ".join(words)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": len(words),
                    "total_tokens": prompt_tokens + len(words),
                },
            },
        )
    chunks: list[dict[str, Any]] = []
    for i, word in enumerate(words):
        delta = {"content": ("" if i == 0 else " ") + word}
        chunks.append({"choices": [{"index": 0, "delta": delta}], "model": model})
    chunks.append(
        {
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": len(words)},
        }
    )
    text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})


def demo_transport() -> httpx.MockTransport:
    return httpx.MockTransport(_demo_handler)


# -- client ---------------------------------------------------------------------------------------
@dataclass
class RunMetrics:
    model: str
    ok: bool = True
    status: int = 200
    error: str | None = None
    ttft_ms: float | None = None
    latency_ms: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int = 0
    tokens_per_s: float | None = None
    text: str = ""
    reasoning: str = ""
    usage_reported: bool = False

    def to_dict(self, *, with_text: bool = False) -> dict[str, Any]:
        data = {
            "model": self.model,
            "ok": self.ok,
            "status": self.status,
            "error": self.error,
            "ttft_ms": _round(self.ttft_ms),
            "latency_ms": _round(self.latency_ms),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "tokens_per_s": _round(self.tokens_per_s),
            "usage_reported": self.usage_reported,
        }
        if with_text:
            data["text"] = self.text
            data["reasoning"] = self.reasoning
        return data


def _round(value: float | None) -> float | None:
    return None if value is None or math.isnan(value) else round(value, 1)


@dataclass
class InferenceClient:
    base_url: str
    token: InternalToken | None
    transport: httpx.BaseTransport | None = None
    timeout: float = 300.0
    clock: Any = time.perf_counter
    extra_headers: dict[str, str] = field(default_factory=dict)

    def _client(self) -> httpx.Client:
        headers = {"Host": "127.0.0.1", **self.extra_headers}
        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token.secret()}"
        return httpx.Client(
            base_url=self.base_url,
            transport=self.transport,
            headers=headers,
            timeout=httpx.Timeout(self.timeout, connect=5.0),
            trust_env=False,
        )

    def models(self) -> list[str]:
        try:
            with self._client() as client:
                response = client.get("/v1/models")
            if response.status_code != 200:
                raise UsageError(
                    gettext(
                        "API front answered %(status)s on /v1/models",
                        status=response.status_code,
                    )
                )
            data = response.json().get("data", [])
        except httpx.HTTPError as exc:
            raise UsageError(
                gettext("API front unreachable: %(error)s", error=type(exc).__name__),
                hint="is local-ai-api running?",
            ) from exc
        return [str(item.get("id")) for item in data if isinstance(item, dict)]

    def stream_chat(self, body: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        """Yield ``{"type": "delta"|"reasoning", "text"}`` events then one ``done`` event
        carrying the metrics. Never raises for upstream errors (reported in ``done``)."""
        payload = dict(body)
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        metrics = RunMetrics(str(payload.get("model", "")))
        started = self.clock()
        first: float | None = None
        try:
            with (
                self._client() as client,
                client.stream("POST", "/v1/chat/completions", json=payload) as response,
            ):
                metrics.status = response.status_code
                if response.status_code != 200:
                    metrics.ok = False
                    metrics.error = _error_text(response.read())
                else:
                    for event in _sse(response.iter_lines()):
                        for kind, text in _deltas(event):
                            if first is None:
                                first = self.clock()
                                metrics.ttft_ms = (first - started) * 1000
                            if kind == "delta":
                                metrics.text += text
                                metrics.completion_tokens += 1
                            else:
                                metrics.reasoning += text
                            yield {"type": kind, "text": text}
                        usage = event.get("usage")
                        if isinstance(usage, dict):
                            metrics.usage_reported = True
                            metrics.prompt_tokens = usage.get("prompt_tokens")
                            metrics.completion_tokens = int(
                                usage.get("completion_tokens") or metrics.completion_tokens
                            )
        except httpx.HTTPError as exc:
            metrics.ok = False
            metrics.status = 0
            metrics.error = f"API front unreachable: {type(exc).__name__}"
        except LocalAIError as exc:
            metrics.ok = False
            metrics.status = 0
            metrics.error = exc.message
        end = self.clock()
        metrics.latency_ms = (end - started) * 1000
        if first is not None and metrics.completion_tokens > 1 and end > first:
            metrics.tokens_per_s = (metrics.completion_tokens - 1) / (end - first)
        yield {
            "type": "done",
            "metrics": metrics.to_dict(),
            "text": metrics.text,
            "reasoning": metrics.reasoning,
        }

    def run_chat(self, body: Mapping[str, Any]) -> RunMetrics:
        """Whole answer and metrics (no-JavaScript playground, benchmarks)."""
        done: dict[str, Any] = {}
        for event in self.stream_chat(body):
            if event["type"] == "done":
                done = event
        m = done.get("metrics") or {}
        return RunMetrics(
            model=str(m.get("model", "")),
            ok=bool(m.get("ok")),
            status=int(m.get("status", 0)),
            error=m.get("error"),
            ttft_ms=m.get("ttft_ms"),
            latency_ms=m.get("latency_ms") or 0.0,
            prompt_tokens=m.get("prompt_tokens"),
            completion_tokens=m.get("completion_tokens") or 0,
            tokens_per_s=m.get("tokens_per_s"),
            text=str(done.get("text", "")),
            reasoning=str(done.get("reasoning", "")),
            usage_reported=bool(m.get("usage_reported")),
        )


def _error_text(raw: bytes) -> str:
    try:
        data = json.loads(raw)
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message", err))[:500]
        return str(err or data)[:500]
    except ValueError:
        return raw.decode("utf-8", "replace")[:500]


def _sse(lines: Iterator[str]) -> Iterator[dict[str, Any]]:
    for line in lines:
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _deltas(event: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    for choice in event.get("choices") or []:
        delta = choice.get("delta") if isinstance(choice, dict) else None
        if not isinstance(delta, dict):
            continue
        for key in ("reasoning_content", "reasoning"):
            if isinstance(delta.get(key), str) and delta[key]:
                yield "reasoning", delta[key]
        if isinstance(delta.get("content"), str) and delta["content"]:
            yield "delta", delta["content"]


def build_body(
    model: str, prompt: str, system: str | None, params: Mapping[str, Any]
) -> dict[str, Any]:
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    body: dict[str, Any] = {"model": model, "messages": messages}
    for key in GEN_KEYS:
        value = params.get(key)
        if value is not None and value != "":
            body[key] = value
    stop = params.get("stop")
    if stop:
        body["stop"] = list(stop)
    return body


def parse_generation(form: Mapping[str, str]) -> dict[str, Any]:
    """Generation parameters typed in a form (empty = not sent: presets/defaults apply)."""
    out: dict[str, Any] = {}
    ranges = {
        "temperature": (0.0, 2.0, float),
        "top_p": (0.0, 1.0, float),
        "top_k": (0, 1000, int),
        "min_p": (0.0, 1.0, float),
        "presence_penalty": (-2.0, 2.0, float),
        "frequency_penalty": (-2.0, 2.0, float),
        "max_tokens": (1, 131072, int),
        "seed": (0, 2**32 - 1, int),
    }
    for key, (low, high, cast) in ranges.items():
        raw = (form.get(key) or "").strip()
        if not raw:
            continue
        try:
            value = cast(raw)
        except ValueError:
            raise UsageError(
                gettext("%(key)s: not a number: %(value)s", key=key, value=repr(raw))
            ) from None
        if not low <= value <= high:
            raise UsageError(
                gettext(
                    "%(key)s: must be between %(low)s and %(high)s", key=key, low=low, high=high
                )
            )
        out[key] = value
    effort = (form.get("reasoning_effort") or "").strip()
    if effort:
        if effort not in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
            raise UsageError(gettext("reasoning_effort: unknown value"))
        out["reasoning_effort"] = effort
    stops = [s for s in (form.get("stop") or "").splitlines() if s.strip()][:4]
    if stops:
        out["stop"] = [s[:64] for s in stops]
    return out


def client_for(
    ctx: AppContext, tokens: TokenStore, *, demo: bool, transport: httpx.BaseTransport | None = None
) -> InferenceClient:
    port = ctx.settings.api_front.internal_port
    base = f"http://127.0.0.1:{port}"
    if transport is not None:
        return InferenceClient(base, InternalToken(ctx, tokens), transport)
    if demo:
        return InferenceClient(base, None, demo_transport())
    return InferenceClient(base, InternalToken(ctx, tokens))


def path_of(ctx: AppContext) -> Path:
    return ctx.paths.state / "web" / TOKEN_FILE


__all__ = [
    "InferenceClient",
    "InternalToken",
    "RunMetrics",
    "build_body",
    "client_for",
    "demo_transport",
    "parse_generation",
]
