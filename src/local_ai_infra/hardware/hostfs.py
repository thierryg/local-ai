"""Read-only access to host facts for probes.

Every ``/proc`` and ``/sys`` path goes through :meth:`ProbeEnv.path`, which maps it under
``ctx.paths.root``; unit tests therefore run the real probes against fake trees. Readers
never raise for a missing or unreadable file: they return ``None`` and the caller records an
"unknown" reason.

Python bindings (NVML, AMD SMI) and ``psutil`` query the *running* host, so they are used
only when the root is ``/`` (:attr:`ProbeEnv.live`).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError
from local_ai_infra.core.runner import CommandResult, CommandRunner

PROBE_TIMEOUT = 20.0


@dataclass(frozen=True)
class ProbeEnv:
    root: Path
    runner: CommandRunner
    is_root: bool
    models_path: Path
    """Absolute path of the model store *under* ``root``."""

    @classmethod
    def from_context(cls, ctx: AppContext) -> ProbeEnv:
        return cls(
            root=ctx.paths.root,
            runner=ctx.cmd,
            is_root=ctx.is_root(),
            models_path=ctx.paths.models,
        )

    @property
    def live(self) -> bool:
        """True when probing the running host (not a relocated fake tree)."""
        return self.root == Path("/")

    # -- paths ---------------------------------------------------------------------------
    def path(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    def host_absolute(self, path: Path) -> str:
        """Inverse of :meth:`path`: ``<root>/var/lib/x`` -> ``/var/lib/x``."""
        try:
            rel = path.relative_to(self.root)
        except ValueError:
            return str(path)
        return "/" + str(rel) if str(rel) != "." else "/"

    def exists(self, absolute: str) -> bool:
        return self.path(absolute).exists()

    def read(self, absolute: str | Path) -> str | None:
        target = absolute if isinstance(absolute, Path) else self.path(absolute)
        try:
            return target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            # Missing file, permission denied, or EINVAL (e.g. ``speed`` of a down link).
            return None

    def read_str(self, absolute: str | Path) -> str | None:
        text = self.read(absolute)
        if text is None:
            return None
        text = text.strip()
        return text or None

    def read_int(self, absolute: str | Path, base: int = 10) -> int | None:
        text = self.read_str(absolute)
        if text is None:
            return None
        try:
            return int(text, base)
        except ValueError:
            return None

    def read_bytes(self, absolute: str | Path) -> bytes | None:
        target = absolute if isinstance(absolute, Path) else self.path(absolute)
        try:
            return target.read_bytes()
        except OSError:
            return None

    def listdir(self, absolute: str | Path) -> list[str]:
        target = absolute if isinstance(absolute, Path) else self.path(absolute)
        try:
            return sorted(os.listdir(target))
        except OSError:
            return []

    def link_name(self, absolute: str | Path) -> str | None:
        """Basename of a symlink target (``.../driver`` -> ``nvidia``)."""
        target = absolute if isinstance(absolute, Path) else self.path(absolute)
        try:
            return Path(os.readlink(target)).name
        except OSError:
            return None

    def link_target(self, absolute: str | Path) -> str | None:
        """Raw symlink target (``/etc/localtime`` -> ``/usr/share/zoneinfo/UTC``)."""
        target = absolute if isinstance(absolute, Path) else self.path(absolute)
        try:
            return os.readlink(target)
        except OSError:
            return None

    def accessible(self, absolute: str) -> bool:
        """True when the current user can open the device node read/write."""
        return os.access(self.path(absolute), os.R_OK | os.W_OK)

    # -- commands ------------------------------------------------------------------------
    def has_program(self, program: str) -> bool:
        return self.runner.which(program) is not None

    def run(self, argv: Sequence[str], *, timeout: float = PROBE_TIMEOUT) -> CommandResult | None:
        """Run a read-only probe; ``None`` when the program is missing or times out."""
        if not self.has_program(argv[0]):
            return None
        try:
            return self.runner.run(argv, mutating=False, check=False, timeout=timeout)
        except CommandError:
            return None


def parse_kv(text: str, sep: str = ":") -> dict[str, str]:
    """Parse ``key<sep> value`` lines (first occurrence wins)."""
    data: dict[str, str] = {}
    for line in text.splitlines():
        key, found, value = line.partition(sep)
        if found:
            data.setdefault(key.strip(), value.strip())
    return data
