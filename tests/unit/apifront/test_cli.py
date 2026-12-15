"""`local-ai api ...` through typer.testing.CliRunner (front faked with httpx.MockTransport)."""

from __future__ import annotations

import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import api as cli_api
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode
from tests.unit.apifront.conftest import ANTHROPIC_CHUNKS, CLIENT_TOKEN, OPENAI_CHUNKS


def root_app(app_ctx: AppContext) -> typer.Typer:
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = app_ctx

    root.add_typer(cli_api.app, name="api")
    return root


def fake_front(
    *, count_tokens: int = 501, anthropic: list[bytes] | None = None
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        key = request.headers.get("x-api-key", "")
        if CLIENT_TOKEN not in (auth.removeprefix("Bearer "), key):
            return httpx.Response(401, json={"error": {"message": "invalid"}})
        path = request.url.path
        if path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "qwen3-coder"}]})
        if path == "/v1/chat/completions":
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=b"".join(OPENAI_CHUNKS))  # fmt: skip
        if path == "/v1/messages":
            assert request.url.query == b"beta=true"
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=b"".join(anthropic or ANTHROPIC_CHUNKS))  # fmt: skip
        if path == "/v1/messages/count_tokens":
            return httpx.Response(count_tokens, json={"input_tokens": 4})
        return httpx.Response(404)

    return handler


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    path = tmp_path / "token"
    path.write_text(CLIENT_TOKEN + "\n")
    return path


def patch_client(monkeypatch: pytest.MonkeyPatch, handler: Callable[..., httpx.Response]) -> None:
    def factory(verify: bool | str = True, timeout: float = 60.0) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout)

    monkeypatch.setattr(cli_api, "http_client", factory)


def test_api_test_passes_and_never_prints_the_token(
    app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch, token_file: Path
) -> None:
    patch_client(monkeypatch, fake_front())
    app_ctx.console.json_mode = True
    out = CliRunner().invoke(root_app(app_ctx), ["api", "test", "--token-file", str(token_file)])
    assert out.exit_code == 0, out.output
    stream = app_ctx.console._out
    assert isinstance(stream, io.StringIO)
    result: dict[str, Any] = json.loads(stream.getvalue())
    status = {c["check"]: c["status"] for c in result["checks"]}
    assert status == {
        "auth rejects unknown token": "ok",
        "GET /v1/models": "ok",
        "OpenAI chat stream": "ok",
        "Anthropic messages stream": "ok",
        "Anthropic count_tokens": "absent",
    }
    assert CLIENT_TOKEN not in stream.getvalue() + out.output


def test_api_test_fails_on_truncated_anthropic_stream(
    app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch, token_file: Path
) -> None:
    patch_client(monkeypatch, fake_front(anthropic=ANTHROPIC_CHUNKS[:-2]))
    out = CliRunner().invoke(root_app(app_ctx), ["api", "test", "--token-file", str(token_file)])
    assert out.exit_code == int(ExitCode.VERIFY)


def test_api_models_and_status(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = {
        "ready": True,
        "upstreams": [{"name": "llama.cpp", "runtime": "llama.cpp", "up": True}],
        "routes": [{"model": "qwen3-coder", "upstream": "llama.cpp", "shadowed": []}],
        "aliases": {"claude-*": "qwen3-coder"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert request.url.port == 8081
        if request.url.path == "/internal/routes":
            return httpx.Response(200, json=snapshot)
        if request.url.path == "/readyz":
            return httpx.Response(503, json={"ready": False, "models": 0})
        return httpx.Response(200, json={"status": "ok"})

    patch_client(monkeypatch, handler)
    runner = CliRunner()
    models = runner.invoke(root_app(app_ctx), ["api", "models"])
    assert models.exit_code == 0, models.output
    status = runner.invoke(root_app(app_ctx), ["api", "status"])
    assert status.exit_code == int(ExitCode.DEGRADED)


def test_api_models_when_front_is_down(
    app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    patch_client(monkeypatch, handler)
    out = CliRunner().invoke(root_app(app_ctx), ["api", "models"])
    assert out.exit_code == int(ExitCode.NETWORK)


def test_api_test_without_token(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(app_ctx.paths.root / "home"))
    monkeypatch.delenv("LOCAL_AI_TOKEN_FILE", raising=False)
    out = CliRunner().invoke(root_app(app_ctx), ["api", "test"])
    assert out.exit_code == int(ExitCode.USAGE)
