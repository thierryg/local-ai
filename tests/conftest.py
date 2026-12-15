"""Shared fixtures.

* ``fake_root`` relocates every path under a temporary directory (``LOCAL_AI_ROOT``).
* ``FakeRunner`` records argument vectors instead of executing them; scripted results are
  matched by argv prefix.
* ``app_ctx`` is a fully wired AppContext using both, so services run their real logic
  without touching the host.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from local_ai_infra.core.console import Console, Verbosity
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.runner import CommandResult, CommandRunner

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass
class FakeRunner(CommandRunner):
    """CommandRunner double. ``script[(prefix...)] = (rc, stdout, stderr)``."""

    calls: list[tuple[str, ...]] = field(default_factory=list)
    script: dict[tuple[str, ...], tuple[int, str, str]] = field(default_factory=dict)
    available: set[str] = field(default_factory=set)

    def which(self, program: str) -> str | None:
        return f"/usr/bin/{program}" if program in self.available else None

    def run(self, argv: Sequence[str], **kwargs: Any) -> CommandResult:
        args = tuple(str(a) for a in argv)
        if self.dry_run and kwargs.get("mutating", True):
            self.console.dry("would run: " + " ".join(args))
            return CommandResult(args, 0, dry_run=True)
        self.calls.append(args)
        rc, out, err = 0, "", ""
        best = -1
        for prefix, value in self.script.items():
            if args[: len(prefix)] == prefix and len(prefix) > best:
                rc, out, err = value
                best = len(prefix)
        if kwargs.get("check", True) and rc != 0:
            raise CommandError(list(args), rc, err)
        return CommandResult(args, rc, out, err)


@pytest.fixture
def fake_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("LOCAL_AI_ROOT", str(root))
    monkeypatch.setenv("NO_COLOR", "1")
    return root


@pytest.fixture
def console_stream() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
def console(console_stream: io.StringIO) -> Console:
    return Console(verbosity=Verbosity.DEBUG, stream=console_stream, out=io.StringIO())


@pytest.fixture
def fake_runner(console: Console) -> FakeRunner:
    return FakeRunner(console)


@pytest.fixture
def app_ctx(fake_root: Path, console: Console, fake_runner: FakeRunner) -> AppContext:
    return AppContext(
        console=console,
        paths=Paths(fake_root),
        runner=fake_runner,
        interactive=False,
    )
