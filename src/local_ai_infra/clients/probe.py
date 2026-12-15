"""Backend capability probe: API conformance only, NOT a client validation.

Implements layer A of the client test plan (docs/research/clients.md §6.1, verified
2026-12-15): which wire protocols the local server really speaks (OpenAI Chat Completions,
OpenAI Responses, Anthropic Messages), whether streaming follows the expected event
sequence, whether tool calls round-trip, and whether the token is enforced. Passing these
checks proves only that the backend speaks the protocol subset under test; each client sends
its own headers, beta fields and tool schemas, so a client is validated only by running it
(``local-ai clients test``).

Runtime facts (docs/research/runtimes.md §16): llama.cpp, vLLM, SGLang, LMDeploy and Ollama
(>= 0.14.0, without count_tokens) serve ``/v1/messages``; llama.cpp, vLLM, SGLang and
TensorRT-LLM document ``/v1/responses``. The probe measures instead of trusting labels.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

import httpx

from local_ai_infra.clients.base import SMOKE_PROMPT, Api, ClientAdapter, SupportLevel

ANTHROPIC_VERSION = "2023-06-01"
DISCLAIMER = "API conformance only - not a client validation"

WEATHER_TOOL_OPENAI = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}
WEATHER_TOOL_ANTHROPIC = {
    "name": "get_weather",
    "description": "Get the current weather for a city.",
    "input_schema": {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    },
}
TOOL_PROMPT = "What is the weather in Paris? Use the get_weather tool."
TOOL_RESULT = "18 C, sunny"

ANTHROPIC_STREAM_ORDER = (
    "message_start",
    "content_block_start",
    "content_block_delta",
    "content_block_stop",
    "message_delta",
    "message_stop",
)


class Status(StrEnum):
    PASS = "pass"  # noqa: S105 - a status, not a password
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


class Compatibility(StrEnum):
    COMPATIBLE = "compatible"
    PARTIAL = "partial"
    NOT_COMPATIBLE = "not-compatible"
    UNKNOWN = "unknown"


@dataclass
class CheckResult:
    name: str
    status: Status
    detail: str = ""
    api: str | None = None


#: Check that proves a protocol is served, and its streaming / tools checks.
API_CHECKS: dict[Api, tuple[str, str | None, str | None]] = {
    Api.OPENAI_CHAT: ("chat", "chat_stream", "chat_tools"),
    Api.OPENAI_RESPONSES: ("responses", "responses_stream", None),
    Api.ANTHROPIC_MESSAGES: ("messages", "messages_stream", "messages_tools"),
}


@dataclass
class BackendCapabilities:
    url: str
    model: str | None
    checks: list[CheckResult] = field(default_factory=list)
    probed_at: str = ""
    disclaimer: str = DISCLAIMER

    def status(self, name: str) -> Status | None:
        for check in self.checks:
            if check.name == name:
                return check.status
        return None

    def passed(self, name: str | None) -> bool:
        return name is not None and self.status(name) in (Status.PASS, Status.WARN)

    def api_available(self, api: Api) -> bool:
        return self.passed(API_CHECKS[api][0])

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["apis"] = {api.value: self.api_available(api) for api in Api}
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> BackendCapabilities:
        checks = [
            CheckResult(c["name"], Status(c["status"]), c.get("detail", ""), c.get("api"))
            for c in data.get("checks", [])
        ]
        return cls(data["url"], data.get("model"), checks, data.get("probed_at", ""))


def derive_compatibility(
    adapter: ClientAdapter, caps: BackendCapabilities | None
) -> tuple[Compatibility, list[str]]:
    """Client compatibility with a probed backend (protocol level only)."""
    if not adapter.supported:
        return Compatibility.NOT_COMPATIBLE, [adapter.explain()]
    if caps is None:
        return Compatibility.UNKNOWN, ["backend not probed: run `local-ai clients check-backend`"]
    required = adapter.required_api
    main, stream, tools = API_CHECKS[required]
    if not caps.api_available(required):
        alternatives = [
            api.value
            for api, level in adapter.support.items()
            if api is not required and level is SupportLevel.NATIVE and caps.api_available(api)
        ]
        reason = f"backend does not serve {required.value} ({main} check failed)"
        if alternatives:
            return Compatibility.PARTIAL, [
                reason,
                f"client also speaks {', '.join(alternatives)} natively (manual configuration)",
            ]
        return Compatibility.NOT_COMPATIBLE, [reason]
    issues: list[str] = []
    if adapter.needs_streaming and stream is not None and not caps.passed(stream):
        issues.append(f"streaming check {stream} did not pass")
    if adapter.needs_tools and tools is not None and not caps.passed(tools):
        issues.append(f"tool-calling check {tools} did not pass")
    if required is Api.ANTHROPIC_MESSAGES and caps.status("count_tokens") is not Status.PASS:
        # Optional for Claude Code: it falls back to an estimate (clients.md §3.2).
        note = "count_tokens absent (optional: client estimates context usage)"
        return (Compatibility.PARTIAL if issues else Compatibility.COMPATIBLE), [*issues, note]
    return (Compatibility.PARTIAL if issues else Compatibility.COMPATIBLE), issues


# -- SSE ---------------------------------------------------------------------------------
@dataclass
class SseEvent:
    event: str | None
    data: str


def parse_sse(lines: Iterable[str]) -> Iterator[SseEvent]:
    """Minimal text/event-stream parser (event + data fields)."""
    event: str | None = None
    data: list[str] = []
    for raw in lines:
        line = raw.rstrip("\r")
        if not line:
            if data or event:
                yield SseEvent(event, "\n".join(data))
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "event":
            event = value
        elif name == "data":
            data.append(value)
    if data or event:
        yield SseEvent(event, "\n".join(data))


class ProbeFailure(Exception):
    """A check failed (or must be reported as WARN/SKIP)."""

    def __init__(self, detail: str, status: Status = Status.FAIL) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status = status


# -- probe --------------------------------------------------------------------------------
class BackendProbe:
    """Run the conformance checks against ``base_url`` (server root, without ``/v1``)."""

    def __init__(
        self,
        base_url: str,
        token: str | None,
        *,
        model: str | None = None,
        transport: httpx.BaseTransport | None = None,
        verify: bool | str = True,
        timeout: float = 120.0,
        max_tokens: int = 128,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.model = model
        self.max_tokens = max_tokens
        self._client = httpx.Client(
            base_url=self.base_url,
            transport=transport,
            verify=verify,
            timeout=timeout,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> BackendProbe:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- helpers ----------------------------------------------------------------------
    def _headers(self, *, auth: str = "bearer", anthropic: bool = False) -> dict[str, str]:
        headers = {"content-type": "application/json"}
        if self._token and auth == "bearer":
            headers["authorization"] = f"Bearer {self._token}"
        elif self._token and auth == "x-api-key":
            headers["x-api-key"] = self._token
        if anthropic:
            headers["anthropic-version"] = ANTHROPIC_VERSION
        return headers

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        if response.status_code in (404, 405):
            raise ProbeFailure(f"HTTP {response.status_code}: endpoint not served")
        if response.status_code >= 400:
            raise ProbeFailure(f"HTTP {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except json.JSONDecodeError as exc:
            kind = response.headers.get("content-type", "?")
            raise ProbeFailure(f"non-JSON response ({kind}): proxy error page?") from exc

    def _post(self, path: str, body: dict[str, Any], **headers: Any) -> Any:
        return self._json(self._client.post(path, json=body, headers=self._headers(**headers)))

    def _stream(self, path: str, body: dict[str, Any], **headers: Any) -> list[SseEvent]:
        with self._client.stream(
            "POST", path, json=body, headers=self._headers(**headers)
        ) as response:
            if response.status_code >= 400:
                response.read()
                self._json(response)
            ctype = response.headers.get("content-type", "")
            if "text/event-stream" not in ctype:
                raise ProbeFailure(f"stream content-type is {ctype!r}, not text/event-stream")
            return list(parse_sse(response.iter_lines()))

    def _need_model(self) -> str:
        if not self.model:
            raise ProbeFailure("no model available (pass --model)", Status.SKIP)
        return self.model

    # -- checks -----------------------------------------------------------------------
    def check_models(self) -> str:
        data = self._json(self._client.get("/v1/models", headers=self._headers()))
        ids = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
        if not ids:
            raise ProbeFailure("no model listed in /v1/models")
        if self.model is None:
            self.model = str(ids[0])
        elif self.model not in ids:
            raise ProbeFailure(f"model {self.model!r} not listed ({', '.join(map(str, ids))})")
        return f"{len(ids)} model(s): {', '.join(map(str, ids[:5]))}"

    def check_auth_required(self) -> str:
        response = self._client.get("/v1/models")
        if response.status_code in (401, 403):
            return f"request without token rejected (HTTP {response.status_code})"
        raise ProbeFailure(f"request without token got HTTP {response.status_code}, not 401/403")

    def check_chat(self) -> str:
        body = {
            "model": self._need_model(),
            "messages": [{"role": "user", "content": SMOKE_PROMPT}],
            "max_tokens": self.max_tokens,
        }
        data = self._post("/v1/chat/completions", body)
        content = data["choices"][0]["message"].get("content") or ""
        if not content.strip():
            raise ProbeFailure("empty content (reasoning model? raise max_tokens)", Status.WARN)
        return f"answer: {content.strip()[:60]!r}"

    def check_chat_stream(self) -> str:
        body = {
            "model": self._need_model(),
            "messages": [{"role": "user", "content": SMOKE_PROMPT}],
            "max_tokens": self.max_tokens,
            "stream": True,
        }
        events = self._stream("/v1/chat/completions", body)
        if not events or events[-1].data.strip() != "[DONE]":
            raise ProbeFailure("stream did not end with 'data: [DONE]'")
        chunks = [json.loads(e.data) for e in events[:-1]]
        text = "".join(
            (c["choices"][0].get("delta", {}).get("content") or "")
            for c in chunks
            if c.get("choices")
        )
        return f"{len(chunks)} chunk(s), {len(text)} char(s)"

    def check_chat_tools(self) -> str:
        model = self._need_model()
        messages: list[dict[str, Any]] = [{"role": "user", "content": TOOL_PROMPT}]
        body = {
            "model": model,
            "messages": messages,
            "tools": [WEATHER_TOOL_OPENAI],
            "max_tokens": self.max_tokens * 2,
        }
        message = self._post("/v1/chat/completions", body)["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        if not calls:
            raise ProbeFailure("no tool_calls returned (tool parser / chat template?)")
        call = calls[0]
        args = json.loads(call["function"]["arguments"])
        if not isinstance(args, dict):
            raise ProbeFailure("tool arguments are not a JSON object")
        messages += [
            {"role": "assistant", "content": message.get("content"), "tool_calls": calls},
            {"role": "tool", "tool_call_id": call["id"], "content": TOOL_RESULT},
        ]
        follow = self._post(
            "/v1/chat/completions",
            {
                "model": model,
                "messages": messages,
                "tools": [WEATHER_TOOL_OPENAI],
                "max_tokens": self.max_tokens,
            },
        )
        if not isinstance(follow["choices"][0]["message"], dict):
            raise ProbeFailure("tool result round trip returned no message")
        return f"tool_call {call['function']['name']}({json.dumps(args)}) + round trip"

    def _messages_body(self, *, stream: bool = False) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._need_model(),
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": SMOKE_PROMPT}],
        }
        if stream:
            body["stream"] = True
        return body

    def check_messages(self) -> str:
        data = self._post("/v1/messages", self._messages_body(), anthropic=True)
        if data.get("type") != "message":
            raise ProbeFailure(f"unexpected response type {data.get('type')!r}")
        text = "".join(b.get("text", "") for b in data["content"] if b.get("type") == "text")
        if not text.strip():
            raise ProbeFailure("no text block (reasoning model? raise max_tokens)", Status.WARN)
        return f"answer: {text.strip()[:60]!r}"

    def check_messages_x_api_key(self) -> str:
        data = self._post("/v1/messages", self._messages_body(), anthropic=True, auth="x-api-key")
        if data.get("type") != "message":
            raise ProbeFailure("x-api-key authentication not accepted")
        return "x-api-key accepted (ANTHROPIC_API_KEY would work)"

    def check_messages_stream(self) -> str:
        events = self._stream("/v1/messages", self._messages_body(stream=True), anthropic=True)
        names = [e.event or json.loads(e.data).get("type") for e in events]
        names = [n for n in names if n != "ping"]
        if "error" in names:
            raise ProbeFailure("stream contains an error event")
        if not names or names[0] != "message_start" or names[-1] != "message_stop":
            raise ProbeFailure(
                f"stream must start with message_start and end with "
                f"message_stop, got {names[:1]}...{names[-1:]}"
            )
        position = 0
        for expected in ANTHROPIC_STREAM_ORDER:
            try:
                position = names.index(expected, position)
            except ValueError as exc:
                raise ProbeFailure(f"missing or out-of-order event {expected!r}") from exc
        return f"{len(events)} event(s), sequence message_start ... message_stop"

    def check_messages_tools(self) -> str:
        model = self._need_model()
        messages: list[dict[str, Any]] = [{"role": "user", "content": TOOL_PROMPT}]
        body = {
            "model": model,
            "max_tokens": self.max_tokens * 2,
            "tools": [WEATHER_TOOL_ANTHROPIC],
            "messages": messages,
        }
        data = self._post("/v1/messages", body, anthropic=True)
        blocks = [b for b in data.get("content", []) if b.get("type") == "tool_use"]
        if not blocks:
            raise ProbeFailure("no tool_use block returned (tool parser / --jinja?)")
        block = blocks[0]
        if not isinstance(block.get("input"), dict):
            raise ProbeFailure("tool_use.input is not an object")
        messages += [
            {"role": "assistant", "content": data["content"]},
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": block["id"], "content": TOOL_RESULT}
                ],
            },
        ]
        follow = self._post(
            "/v1/messages",
            {
                "model": model,
                "max_tokens": self.max_tokens,
                "tools": [WEATHER_TOOL_ANTHROPIC],
                "messages": messages,
            },
            anthropic=True,
        )
        if follow.get("type") != "message":
            raise ProbeFailure("tool_result round trip did not return a message")
        return f"tool_use {block['name']}({json.dumps(block['input'])}) + tool_result round trip"

    def check_count_tokens(self) -> str:
        body = {
            "model": self._need_model(),
            "messages": [{"role": "user", "content": SMOKE_PROMPT}],
        }
        try:
            data = self._post("/v1/messages/count_tokens", body, anthropic=True)
        except ProbeFailure as exc:
            raise ProbeFailure(
                f"optional endpoint absent or failing: {exc.detail}", Status.WARN
            ) from exc
        if not isinstance(data.get("input_tokens"), int):
            raise ProbeFailure("input_tokens missing", Status.WARN)
        return f"input_tokens={data['input_tokens']}"

    def check_responses(self) -> str:
        body = {
            "model": self._need_model(),
            "input": SMOKE_PROMPT,
            "max_output_tokens": self.max_tokens,
        }
        data = self._post("/v1/responses", body)
        if data.get("object") != "response" or not isinstance(data.get("output"), list):
            raise ProbeFailure("not a Responses API object (object/output)")
        text = "".join(
            part.get("text", "")
            for item in data["output"]
            if item.get("type") == "message"
            for part in item.get("content", [])
            if part.get("type") == "output_text"
        )
        if not text.strip():
            raise ProbeFailure("no output_text (reasoning model? raise max_tokens)", Status.WARN)
        return f"answer: {text.strip()[:60]!r}"

    def check_responses_stream(self) -> str:
        body = {
            "model": self._need_model(),
            "input": SMOKE_PROMPT,
            "max_output_tokens": self.max_tokens,
            "stream": True,
        }
        events = self._stream("/v1/responses", body)
        names = [e.event or json.loads(e.data).get("type") for e in events if e.data]
        if "response.completed" not in names:
            raise ProbeFailure("stream has no response.completed event")
        return f"{len(events)} event(s) ending with response.completed"

    # -- orchestration ----------------------------------------------------------------
    def plan(self) -> list[tuple[str, Api | None, Callable[[], str]]]:
        chat, resp, msg = Api.OPENAI_CHAT, Api.OPENAI_RESPONSES, Api.ANTHROPIC_MESSAGES
        return [
            ("models", None, self.check_models),
            ("auth_required", None, self.check_auth_required),
            ("chat", chat, self.check_chat),
            ("chat_stream", chat, self.check_chat_stream),
            ("chat_tools", chat, self.check_chat_tools),
            ("messages", msg, self.check_messages),
            ("messages_x_api_key", msg, self.check_messages_x_api_key),
            ("messages_stream", msg, self.check_messages_stream),
            ("messages_tools", msg, self.check_messages_tools),
            ("count_tokens", msg, self.check_count_tokens),
            ("responses", resp, self.check_responses),
            ("responses_stream", resp, self.check_responses_stream),
        ]

    def run_check(self, name: str, api: Api | None, func: Callable[[], str]) -> CheckResult:
        label = api.value if api else None
        try:
            return CheckResult(name, Status.PASS, func(), label)
        except ProbeFailure as exc:
            return CheckResult(name, exc.status, exc.detail, label)
        except httpx.HTTPError as exc:
            return CheckResult(name, Status.FAIL, f"{exc.__class__.__name__}: {exc}", label)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            return CheckResult(name, Status.FAIL, f"malformed response: {exc!r}", label)

    def run(self, progress: Callable[[CheckResult], None] | None = None) -> BackendCapabilities:
        caps = BackendCapabilities(
            self.base_url,
            self.model,
            probed_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        for name, api, func in self.plan():
            if (
                api is not None
                and name != API_CHECKS[api][0]
                and not caps.passed(API_CHECKS[api][0])
            ):
                result = CheckResult(name, Status.SKIP, "protocol not served", api.value)
            else:
                result = self.run_check(name, api, func)
            caps.checks.append(result)
            if progress is not None:
                progress(result)
        caps.model = self.model
        return caps
