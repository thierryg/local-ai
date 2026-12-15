"""Filesystem layout of an installation.

All absolute paths derive from one root (``/`` in production). Setting
``LOCAL_AI_ROOT=/some/dir`` relocates the whole tree, which is how unit tests and
container-based integration tests run the real code without touching the host.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP = "local-ai"


@dataclass(frozen=True)
class Paths:
    """Resolved locations. Construct with :meth:`Paths.from_env`."""

    root: Path

    @classmethod
    def from_env(cls) -> Paths:
        return cls(Path(os.environ.get("LOCAL_AI_ROOT", "/")).resolve())

    def _p(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    @property
    def etc(self) -> Path:
        """Operator configuration (``config.yaml``, ``models.yaml``, ``tokens/``)."""
        return self._p(f"/etc/{APP}")

    @property
    def config_file(self) -> Path:
        return self.etc / "config.yaml"

    @property
    def state(self) -> Path:
        """Mutable state: installed components, lock files, journal (mode 0750)."""
        return self._p(f"/var/lib/{APP}")

    @property
    def models(self) -> Path:
        """Model store (``<runtime-neutral>/<repo>/<sha>/files``)."""
        return self.state / "models"

    @property
    def models_lock(self) -> Path:
        return self.state / "models.lock"

    @property
    def journal(self) -> Path:
        """Per-operation change journals used for rollback."""
        return self.state / "journal"

    @property
    def backups(self) -> Path:
        return self._p(f"/var/backups/{APP}")

    @property
    def logs(self) -> Path:
        return self._p(f"/var/log/{APP}")

    @property
    def cache(self) -> Path:
        return self._p(f"/var/cache/{APP}")

    @property
    def opt(self) -> Path:
        """Runtime binaries and virtual environments managed by the tool."""
        return self._p(f"/opt/{APP}")

    @property
    def systemd_units(self) -> Path:
        return self._p("/etc/systemd/system")

    @property
    def os_release(self) -> Path:
        etc = self._p("/etc/os-release")
        return etc if etc.exists() else self._p("/usr/lib/os-release")

    def host(self, absolute: str) -> Path:
        """Map any absolute host path under the root (``/proc``, ``/sys``...)."""
        return self._p(absolute)
