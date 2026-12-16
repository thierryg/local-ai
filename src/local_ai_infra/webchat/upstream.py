"""Calls from the chat service to the API front (decision C-4, D-02).

The chat service never talks to a runtime. It calls ``http://127.0.0.1:<api_front.internal_port>``
with the **gateway token** (scope ``chat-gateway``) and ``X-Local-AI-User: <chat user>``; the
API front checks the user is enabled, applies the user's allowed models and labels usage
``chat:<user>``.

The token is read on every call from ``$CREDENTIALS_DIRECTORY/chat-gateway-token`` (systemd
``LoadCredential=``) or, outside systemd, ``/etc/local-ai/tokens/chat-gateway.token``, so a
rotated token is picked up without a restart. It is never logged nor sent to the browser.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from local_ai_infra.core.paths import Paths
from local_ai_infra.webchat.frontends.base import USER_HEADER
from local_ai_infra.webchat.gateway import read_gateway_token

log = logging.getLogger("local_ai.webchat")

MAX_UPSTREAM_ERROR = 300


class UpstreamError(Exception):
    """The API front refused or failed; ``message`` is safe to show to the user."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class ChatTurn:
    role: str
    content: str


def _error_text(status: int, body: bytes) -> str:
    detail = ""
    try:
        data = json.loads(body)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            detail = str(err.get("message") or "")
        elif isinstance(err, str):
            detail = err
        elif isinstance(data, dict):
            detail = str(data.get("detail") or "")
    except (ValueError, TypeError):
        detail = ""
    detail = " ".join(detail.split())[:MAX_UPSTREAM_ERROR]
    if status in (401, 403):
        prefix = "the model service refused the request"
    elif status == 404:
        prefix = "model not found"
    elif status == 429:
        prefix = "too many requests, try again in a moment"
    else:
        prefix = f"the model service failed (HTTP {status})"
    return f"{prefix}: {detail}" if detail else prefix


class ApiFrontClient:
    """Thin async client of the API front. ``transport`` lets tests inject a fake."""

    def __init__(
        self,
        base_url: str,
        token: Callable[[], str | None],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        connect_timeout: float = 5.0,
        read_timeout: float = 900.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._transport = transport
        self._timeout = httpx.Timeout(connect=connect_timeout, read=read_timeout, write=60, pool=10)
        self._http: httpx.AsyncClient | None = None

    @property
    def _client(self) -> httpx.AsyncClient:
        """The HTTP client, (re)created on first use after :meth:`aclose`."""
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                base_url=self.base_url,
                transport=self._transport,
                trust_env=False,  # never through an HTTP(S)_PROXY: loopback only
                follow_redirects=False,
                timeout=self._timeout,
            )
        return self._http

    @classmethod
    def from_paths(cls, paths: Paths, base_url: str, **kwargs: Any) -> ApiFrontClient:
        return cls(base_url, lambda: read_gateway_token(paths), **kwargs)

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    def _headers(self, username: str) -> dict[str, str]:
        token = self._token()
        if not token:
            raise UpstreamError("the chat gateway token is missing (ask an administrator)", 503)
        return {"Authorization": f"Bearer {token}", USER_HEADER: username}

    async def models(self, username: str) -> list[str]:
        """Model ids the API front lets ``username`` use (sorted)."""
        try:
            response = await self._client.get(
                "/v1/models", headers=self._headers(username), timeout=10.0
            )
        except httpx.HTTPError as exc:
            log.warning("API front unreachable: %s", type(exc).__name__)
            raise UpstreamError("the model service is unreachable", 503) from exc
        if response.status_code != 200:
            raise UpstreamError(_error_text(response.status_code, response.content))
        try:
            data = response.json().get("data", [])
            ids = {str(item["id"]) for item in data if isinstance(item, dict) and "id" in item}
        except (ValueError, AttributeError, TypeError) as exc:
            raise UpstreamError("the model service returned an invalid model list") from exc
        return sorted(ids)

    async def stream_chat(
        self, username: str, model: str, turns: Sequence[ChatTurn]
    ) -> AsyncIterator[str]:
        """Yield text deltas of ``/v1/chat/completions`` (``stream: true``)."""
        body = {
            "model": model,
            "stream": True,
            "messages": [{"role": t.role, "content": t.content} for t in turns],
        }
        headers = {**self._headers(username), "Accept": "text/event-stream"}
        try:
            async with self._client.stream(
                "POST", "/v1/chat/completions", json=body, headers=headers
            ) as response:
                if response.status_code != 200:
                    raw = await response.aread()
                    raise UpstreamError(_error_text(response.status_code, raw[:65536]))
                async for delta in _sse_deltas(response.aiter_lines()):
                    yield delta
        except httpx.HTTPError as exc:
            log.warning("API front stream failed: %s", type(exc).__name__)
            raise UpstreamError("the connection to the model service was lost", 502) from exc


async def _sse_deltas(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    """Text of OpenAI ``chat.completion.chunk`` events (``data: {...}`` ... ``[DONE]``)."""
    async for line in lines:
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            return
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if "error" in event:
            err = event["error"]
            message = err.get("message") if isinstance(err, dict) else str(err)
            raise UpstreamError(f"the model failed: {str(message)[:MAX_UPSTREAM_ERROR]}")
        for choice in event.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or {}
            content = delta.get("content") if isinstance(delta, dict) else None
            if isinstance(content, str) and content:
                yield content
