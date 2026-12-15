"""Backend contract (Strategy pattern): one class per firewall manager.

A backend never touches objects it does not own:

=============  ===========================================================================
Backend        Objects owned by local-ai
=============  ===========================================================================
nftables       table ``inet local_ai`` (+ ``local-ai-firewall.service`` that reloads it)
iptables       chains ``LOCAL-AI`` / ``LOCAL-AI-OUT`` (IPv4 + IPv6) and their jump rules
firewalld      services ``local-ai-*`` and the rich rules that reference them
ufw            rules whose comment starts with ``local-ai``
=============  ===========================================================================
"""

from __future__ import annotations

import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.firewall.policy import Policy

OK, WARN, FAIL, SKIP = "OK", "WARN", "FAIL", "SKIP"
LOG_PREFIX = "local-ai-drop"
PERSIST_UNIT = "local-ai-firewall.service"


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str

    @property
    def ok(self) -> bool:
        return self.status in (OK, SKIP)

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


@dataclass
class Rendered:
    """Exact changes a backend would make: files to write and commands to run, in order."""

    backend: str
    files: dict[Path, str] = field(default_factory=dict)
    commands: list[list[str]] = field(default_factory=list)
    checks: list[list[str]] = field(default_factory=list)
    """Read-only validation commands run before any change (``nft -c -f``...)."""
    persist_files: dict[Path, str] = field(default_factory=dict)
    """Written only after the operator confirmed (boot persistence)."""
    notes: list[str] = field(default_factory=list)
    enable: bool = False

    def preview(self) -> str:
        lines: list[str] = []
        for path, text in self.files.items():
            lines.append(f"# file {path}")
            lines += text.rstrip("\n").splitlines()
        for argv in self.checks:
            lines.append("# check: " + " ".join(_quote(a) for a in argv))
        for argv in self.commands:
            lines.append(" ".join(_quote(a) for a in argv))
        for path in self.persist_files:
            lines.append(f"# after confirmation: write {path} and enable {PERSIST_UNIT}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "files": {str(k): v for k, v in self.files.items()},
            "commands": self.commands,
            "checks": self.checks,
            "persist_files": {str(k): v for k, v in self.persist_files.items()},
            "notes": self.notes,
            "enable": self.enable,
        }


def _quote(arg: str) -> str:
    if arg and all(c.isalnum() or c in "-_./:=,@%+" for c in arg):
        return arg
    return "'" + arg.replace("'", "'\"'\"'") + "'"


class Backend(ABC):
    name: str = ""
    tool: str = ""
    """Program that must exist for the backend to work."""
    tracked_files: tuple[str, ...] = ()
    """Absolute host paths (globs allowed) snapshotted and restored on rollback."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    # -- helpers ------------------------------------------------------------------------
    def host(self, absolute: str) -> Path:
        return self.ctx.paths.host(absolute)

    def probe(self, argv: list[str], *, timeout: float = 30.0) -> tuple[int, str]:
        """Run a read-only command; (returncode, stdout). Missing program -> (127, '')."""
        if "/" not in argv[0] and self.ctx.cmd.which(argv[0]) is None:
            return 127, ""
        try:
            res = self.ctx.cmd.run(argv, mutating=False, check=False, timeout=timeout)
        except CommandError as exc:
            return exc.returncode, ""
        return res.returncode, res.stdout

    def available(self) -> bool:
        return self.ctx.cmd.which(self.tool) is not None

    # -- snapshot / restore -------------------------------------------------------------
    def snapshot_commands(self) -> dict[str, list[str]]:
        """``{file name: argv}`` whose output is saved in the snapshot directory."""
        return {}

    def snapshot(self, dest: Path) -> dict[str, str | None]:
        """Save the current state under ``dest``; return ``{tracked path: copy or None}``."""
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name, argv in self.snapshot_commands().items():
            rc, out = self.probe(argv)
            (dest / name).write_text(out if rc == 0 else f"# {' '.join(argv)}: exit {rc}\n")
        tracked: dict[str, str | None] = {}
        for pattern in self.tracked_files:
            for path in self._expand(pattern):
                absolute = "/" + str(path.relative_to(self.ctx.paths.root))
                copy = dest / "files" / absolute.lstrip("/")
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, copy)
                tracked[absolute] = str(copy)
        return tracked

    def _expand(self, pattern: str) -> list[Path]:
        base = self.ctx.paths.root
        return sorted(p for p in base.glob(pattern.lstrip("/")) if p.is_file())

    def restore_files(self, tracked: dict[str, str | None], touched: list[str]) -> list[str]:
        """Put tracked files back; remove files created since the snapshot."""
        done: list[str] = []
        current = {
            "/" + str(p.relative_to(self.ctx.paths.root))
            for pattern in self.tracked_files
            for p in self._expand(pattern)
        }
        for absolute in sorted(current | set(tracked) | set(touched)):
            target = self.host(absolute)
            copy = tracked.get(absolute)
            if copy is not None and Path(copy).exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(copy, target)
                done.append(f"restored {absolute}")
            elif (
                absolute not in tracked
                and target.exists()
                and (absolute in touched or self._ours(absolute))
            ):
                target.unlink()
                done.append(f"removed {absolute}")
        return done

    def _ours(self, absolute: str) -> bool:
        return "local-ai" in Path(absolute).name

    # -- strategy -----------------------------------------------------------------------
    @abstractmethod
    def render(self, policy: Policy, *, enable: bool = False) -> Rendered: ...

    @abstractmethod
    def apply(self, tx: Transaction, rendered: Rendered) -> None: ...

    @abstractmethod
    def restore(self, snapshot: Path, state: dict[str, Any]) -> list[str]:
        """Return to the snapshot (only local-ai objects + what this operation enabled)."""

    @abstractmethod
    def verify(self, policy: Policy) -> list[Check]: ...

    @abstractmethod
    def remove(self, tx: Transaction) -> list[str]: ...

    @abstractmethod
    def status(self) -> dict[str, Any]: ...

    def persist(self, tx: Transaction, rendered: Rendered) -> None:  # noqa: B027 - optional hook
        """Boot persistence after confirmation (managers with their own store: nothing)."""

    def check(self, rendered: Rendered) -> None:
        """Validate the rendered changes without applying them (raise on error)."""
        for argv in rendered.checks:
            self.ctx.cmd.run(
                argv,
                mutating=False,
                hint="the generated rules were rejected by the firewall tool: nothing changed",
            )


__all__ = [
    "FAIL",
    "LOG_PREFIX",
    "OK",
    "PERSIST_UNIT",
    "SKIP",
    "WARN",
    "Backend",
    "Check",
    "Rendered",
]
