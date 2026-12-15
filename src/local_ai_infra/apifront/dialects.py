"""Error envelopes in the dialect the client speaks.

* OpenAI: ``{"error": {"message", "type", "param", "code"}}``.
* Anthropic: ``{"type": "error", "error": {"type", "message"}}`` with the error types of
  https://docs.anthropic.com/en/api/errors (verified 2026-12-15, docs/research/clients.md §2).

``/v1/messages*`` is always Anthropic; ``/v1/models`` is Anthropic when the request carries
``anthropic-version`` (the Anthropic SDKs always send it); everything else is OpenAI.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal

Dialect = Literal["openai", "anthropic"]

_ANTHROPIC_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    405: "invalid_request_error",
    413: "request_too_large",
    415: "invalid_request_error",
    429: "rate_limit_error",
    501: "api_error",
    502: "api_error",
    503: "overloaded_error",
    504: "api_error",
}
_OPENAI_TYPES = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    405: "invalid_request_error",
    413: "invalid_request_error",
    415: "invalid_request_error",
    429: "rate_limit_exceeded",
    501: "not_implemented",
    502: "upstream_error",
    503: "service_unavailable",
    504: "upstream_timeout",
}


def dialect_for(path: str, headers: Mapping[str, str]) -> Dialect:
    if path.startswith("/v1/messages"):
        return "anthropic"
    if path.startswith("/v1/models") and "anthropic-version" in headers:
        return "anthropic"
    return "openai"


def error_body(dialect: Dialect, status: int, message: str, code: str | None = None) -> bytes:
    if dialect == "anthropic":
        payload: dict[str, object] = {
            "type": "error",
            "error": {"type": _ANTHROPIC_TYPES.get(status, "api_error"), "message": message},
        }
    else:
        payload = {
            "error": {
                "message": message,
                "type": _OPENAI_TYPES.get(status, "api_error"),
                "param": None,
                "code": code,
            }
        }
    return json.dumps(payload).encode("utf-8")
