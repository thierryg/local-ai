"""Safe execution of external commands.

* Commands are **argument vectors**, never shell strings: no ``shell=True`` anywhere.
* ``dry_run`` prints what would run and returns a synthetic success for mutating calls;
  read-only probes (``mutating=False``) still execute so plans reflect reality.
* Environment values listed in ``secret_env`` are passed to the child but never logged.
* Every call has a timeout; a timeout is reported as a :class:`CommandError` (exit 124).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import CommandError

DEFAULT_TIMEOUT = 600.0


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass
class CommandRunner:
    """Run commands with logging, timeouts and dry-run support.

    Tests replace it with :class:`FakeRunner` (``tests/unit/conftest.py``) to assert on the
    exact argument vectors an operation would execute.
    """

    console: Console
    dry_run: bool = False
    base_env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))

    def which(self, program: str) -> str | None:
        return shutil.which(program, path=self.base_env.get("PATH"))

    def run(
        self,
        argv: Sequence[str],
        *,
        mutating: bool = True,
        check: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        hint: str | None = None,
    ) -> CommandResult:
        args = tuple(str(a) for a in argv)
        if not args:
            raise ValueError("empty argv")
        shown = " ".join(args)
        if self.dry_run and mutating:
            self.console.dry(f"would run: {shown}")
            return CommandResult(args, 0, dry_run=True)
        self.console.debug(f"exec: {shown}")
        child_env = dict(self.base_env)
        child_env.update(env or {})
        child_env.update(secret_env or {})
        try:
            proc = subprocess.run(  # noqa: S603 - argv list, no shell
                args,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=child_env,
                check=False,
            )
        except FileNotFoundError as exc:
            raise CommandError(list(args), 127, str(exc), hint=hint) from exc
        except subprocess.TimeoutExpired as exc:
            raise CommandError(list(args), 124, f"timeout after {timeout:.0f}s", hint=hint) from exc
        result = CommandResult(args, proc.returncode, proc.stdout, proc.stderr)
        if check and not result.ok:
            raise CommandError(list(args), proc.returncode, proc.stderr, hint=hint)
        return result
