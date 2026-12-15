"""Fixtures for runtime tests: deterministic arch, fake devices, HTTP mock."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.runtimes import base, devices

ANY_ADDRESS = "0.0.0.0"  # noqa: S104 - used to assert the binding is refused

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def x86_64(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devices, "machine_arch", lambda: "x86_64")


@pytest.fixture
def ctx(app_ctx: AppContext) -> AppContext:
    """AppContext with systemctl available (FakeRunner) and --yes."""
    app_ctx.runner.available.add("systemctl")  # type: ignore[union-attr]
    app_ctx.assume_yes = True
    return app_ctx


@pytest.fixture
def mock_http(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], None]:
    def install(handler: Handler) -> None:
        def client(timeout: float = 5.0) -> httpx.Client:
            return httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout)

        monkeypatch.setattr(base, "http_client", client)

    return install


def make_dev(root: Path, *names: str) -> None:
    for name in names:
        path = root / "dev" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
