"""Fixtures for the models package: a fake Hugging Face / Ollama server (no network).

``FakeServer`` is an ``httpx.MockTransport`` handler with a route table keyed by
``(host, path)``. Routes return a fixed response or call a function; every request is
recorded so tests can assert on headers (User-Agent, Authorization, Range).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.models import http as http_mod
from local_ai_infra.models.http import HttpClient
from local_ai_infra.settings import load_settings
from tests.conftest import FIXTURES

MODEL_FIXTURES = FIXTURES / "models"
HF = "huggingface.co"
OLLAMA = "registry.ollama.ai"
SHA_A = "a" * 40
SHA_B = "b" * 40

Handler = Callable[[httpx.Request], httpx.Response]


def fixture_json(name: str) -> Any:
    return json.loads((MODEL_FIXTURES / name).read_text(encoding="utf-8"))


@dataclass
class FakeServer:
    routes: dict[tuple[str, str], httpx.Response | Handler | list[Any]] = field(
        default_factory=dict
    )
    requests: list[httpx.Request] = field(default_factory=list)

    def add(self, host: str, path: str, response: httpx.Response | Handler | list[Any]) -> None:
        self.routes[(host, path)] = response

    def json(
        self,
        host: str,
        path: str,
        payload: Any,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.add(host, path, httpx.Response(status, json=payload, headers=headers))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get((request.url.host, request.url.path))
        if route is None:
            return httpx.Response(404, json={"error": "not found"})
        if isinstance(route, list):  # sequence of responses, last one repeats
            item = route.pop(0) if len(route) > 1 else route[0]
            result: httpx.Response = item(request) if callable(item) else item
            return result
        if callable(route):
            return route(request)
        return route

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def client(self, console: Any, *, token: str | None = None) -> HttpClient:
        return HttpClient(
            console, token=token, token_host=HF, sleep=lambda _s: None, transport=self.transport()
        )

    def paths_requested(self) -> list[str]:
        return [r.url.path for r in self.requests]


def serve_bytes(content: bytes, *, honor_range: bool = True) -> Handler:
    """Handler serving ``content`` with optional HTTP Range support."""

    def handler(request: httpx.Request) -> httpx.Response:
        header = request.headers.get("Range")
        if header and honor_range:
            start = int(header.removeprefix("bytes=").split("-")[0])
            body = content[start:]
            return httpx.Response(
                206,
                content=body,
                headers={"Content-Range": f"bytes {start}-{len(content) - 1}/{len(content)}"},
            )
        return httpx.Response(200, content=content)

    return handler


def lfs_entry(path: str, content: bytes) -> dict[str, Any]:
    return {
        "type": "file",
        "oid": hashlib.sha1(  # noqa: S324 - git blob id, not security
            f"blob {len(content)}\0".encode() + content
        ).hexdigest(),
        "size": len(content),
        "path": path,
        "lfs": {"oid": hashlib.sha256(content).hexdigest(), "size": len(content), "pointerSize": 1},
    }


def blob_entry(path: str, content: bytes) -> dict[str, Any]:
    return {
        "type": "file",
        "oid": hashlib.sha1(  # noqa: S324 - git blob id, not security
            f"blob {len(content)}\0".encode() + content
        ).hexdigest(),
        "size": len(content),
        "path": path,
    }


def safetensors_bytes(payload: bytes = b"\x00" * 64) -> bytes:
    header = b'{"w":{"dtype":"BF16","shape":[32],"data_offsets":[0,64]}}'
    return len(header).to_bytes(8, "little") + header + payload


def gguf_bytes(size: int = 256) -> bytes:
    return b"GGUF\x03\x00\x00\x00" + b"\x01" * (size - 8)


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def no_hf_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HF_TOKEN", raising=False)


@pytest.fixture
def patched_transport(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch, no_hf_token: None
) -> FakeServer:
    """Route every HttpClient built by services (and the CLI) to ``server``."""
    monkeypatch.setattr(http_mod, "TRANSPORT_FACTORY", [server.transport])
    monkeypatch.setattr("local_ai_infra.models.http.time.sleep", lambda _s: None)
    return server


def write_config(ctx: AppContext, text: str) -> None:
    """Write /etc/local-ai/config.yaml under the fake root and reload settings."""
    path = ctx.paths.config_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    ctx.__dict__["settings"] = load_settings(path, environ={})


def add_repo(
    server: FakeServer,
    repo: str,
    sha: str,
    files: dict[str, bytes],
    *,
    info: dict[str, Any] | None = None,
    lfs: tuple[str, ...] = (".safetensors", ".gguf", ".bin", ".pth"),
) -> None:
    """Serve a complete synthetic repository (info, tree, resolve) on the fake HF host."""
    payload = {
        "_id": "0" * 24,
        "id": repo,
        "sha": sha,
        "gated": False,
        "cardData": {"license": "apache-2.0"},
        "tags": ["license:apache-2.0"],
        "createdAt": "2026-01-01T00:00:00.000Z",
        "lastModified": "2026-01-02T00:00:00.000Z",
    }
    payload.update(info or {})
    server.json(HF, f"/api/models/{repo}", payload)
    server.json(HF, f"/api/models/{repo}/revision/{sha}", payload)
    tree = [
        lfs_entry(path, data) if path.endswith(lfs) else blob_entry(path, data)
        for path, data in files.items()
    ]
    server.json(HF, f"/api/models/{repo}/tree/{sha}", tree)
    for path, data in files.items():
        server.add(HF, f"/{repo}/resolve/{sha}/{path}", serve_bytes(data))


@pytest.fixture
def store_root(app_ctx: AppContext) -> Path:
    return app_ctx.paths.models
