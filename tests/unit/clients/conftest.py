"""Fixtures for client tests: a temporary HOME, a token file and a fake backend."""

from __future__ import annotations

from pathlib import Path

import pytest
from clients_fakes import SECRET, FakeBackend

from local_ai_infra.clients.base import Endpoint, TokenRef


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home" / "user"
    path.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(path))
    return path


@pytest.fixture
def token_file(home: Path) -> Path:
    path = home / ".config" / "local-ai" / "token"
    path.parent.mkdir(parents=True)
    path.write_text(SECRET + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


@pytest.fixture
def token_ref(token_file: Path) -> TokenRef:
    return TokenRef(token_file)


@pytest.fixture
def endpoint() -> Endpoint:
    return Endpoint.from_url("https://127.0.0.1:8443", 32768)


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()
