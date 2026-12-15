"""Application context: the dependency-injection root.

One :class:`AppContext` is built by the CLI from global options and passed explicitly to
services. Nothing in the code base reads global state (``sys.argv``, ``os.environ``) except
through this object, which keeps services testable with fakes.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import AbortedError, PermissionDeniedError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.runner import CommandRunner
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.settings import Settings, load_settings


@dataclass
class AppContext:
    console: Console
    paths: Paths = field(default_factory=Paths.from_env)
    runner: CommandRunner | None = None
    config_file: Path | None = None
    dry_run: bool = False
    assume_yes: bool = False
    force: bool = False
    rollback: bool = True
    interactive: bool | None = None

    def __post_init__(self) -> None:
        if self.runner is None:
            self.runner = CommandRunner(self.console, dry_run=self.dry_run)
        if self.interactive is None:
            self.interactive = sys.stdin.isatty() and not self.console.json_mode

    @property
    def cmd(self) -> CommandRunner:
        if self.runner is None:  # pragma: no cover - set in __post_init__
            raise RuntimeError("AppContext.runner not initialized")
        return self.runner

    @cached_property
    def settings(self) -> Settings:
        return load_settings(self.config_file or self.paths.config_file)

    def start_operation_log(self, name: str) -> str | None:
        """Mirror the console to ``/var/log/local-ai/<name>-<UTC timestamp>.log``.

        Called by every mutating command (install, models install, runtime start...). In
        dry-run mode nothing is written. Returns the log path.
        """
        if self.dry_run or self.console.log_path is not None:
            return self.console.log_path
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        path = self.paths.logs / f"{name}-{stamp}.log"
        try:
            self.console.attach_log(str(path))
        except PermissionError:
            self.console.warn(f"cannot write {path}: operation log disabled (not root?)")
            return None
        self.console.info(f"operation log: {path}")
        return str(path)

    def transaction(self, name: str) -> Transaction:
        return Transaction(
            self.paths,
            self.console,
            self.cmd,
            name=name,
            dry_run=self.dry_run,
            overwrite=self.force,
            rollback_on_error=self.rollback,
        )

    # -- privileges -----------------------------------------------------------------
    def is_root(self) -> bool:
        return os.geteuid() == 0

    def require_root(self, action: str) -> None:
        """Mutating host actions need root, unless relocated under LOCAL_AI_ROOT or dry-run."""
        if self.dry_run or self.is_root() or self.paths.root != Path("/"):
            return
        raise PermissionDeniedError(
            f"{action} requires root privileges",
            hint="re-run with sudo, or use --dry-run to preview the changes",
        )

    # -- confirmations --------------------------------------------------------------
    def confirm(self, question: str, *, critical: bool = False) -> None:
        """Ask for confirmation; raise :class:`AbortedError` when declined.

        * ``--yes`` answers ordinary questions.
        * Critical questions (security-relevant: exposing the API on the network,
          allowing pickle files...) are never answered implicitly in non-interactive mode
          unless ``--yes`` is given; the question is still printed so logs show it.
        """
        if self.dry_run:
            self.console.dry(f"would ask: {question}")
            return
        if self.assume_yes:
            label = "critical confirmation" if critical else "confirmation"
            self.console.warn(f"{label} given by --yes: {question}")
            return
        if not self.interactive:
            raise AbortedError(
                f"confirmation required in non-interactive mode: {question}",
                hint="re-run interactively, or pass --yes after reviewing the plan (--dry-run)",
            )
        prompt = f"{question} [y/N] "
        self.console.rich.print(f"[warn]?[/warn] {prompt}", end="")
        answer = sys.stdin.readline().strip().lower()
        if answer not in ("y", "yes", "o", "oui"):
            raise AbortedError("declined by operator")
