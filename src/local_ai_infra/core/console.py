"""Operator-facing output: colors, verbosity, JSON mode.

Design rules
------------
* Human-readable messages go to **stderr**; machine-readable results (``--json``) go to
  **stdout** as a single JSON document, so ``local-ai ... --json | jq`` always works.
* Color is never the only carrier of information: every status line starts with a text
  marker (``[ OK ]``, ``[WARN]``, ``[FAIL]``...).
* Color is disabled when ``NO_COLOR`` is set (https://no-color.org), when ``TERM=dumb``,
  when the stream is not a TTY, or with ``--no-color``. ``FORCE_COLOR`` forces it on.
* Secrets never reach the console: callers pass values through :func:`redact` first, and
  :class:`Console` redacts known token patterns as a last line of defense.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import IntEnum
from typing import IO, Any

from rich.console import Console as RichConsole
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Table
from rich.theme import Theme


class Verbosity(IntEnum):
    QUIET = 0
    NORMAL = 1
    VERBOSE = 2
    DEBUG = 3


THEME = Theme(
    {
        "ok": "bold green",
        "warn": "bold yellow",
        "fail": "bold red",
        "info": "bold cyan",
        "step": "bold blue",
        "dim": "dim",
        "key": "bold",
        "skip": "magenta",
    }
)

# Patterns that look like credentials. Used as a last-resort filter on everything printed.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\blai_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*)[^\s'\",]{6,}"),
)
REDACTED = "***REDACTED***"


def redact(text: str) -> str:
    """Replace substrings that look like credentials with a placeholder."""
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def color_enabled(stream: IO[str], *, no_color_flag: bool = False) -> bool:
    """Decide whether ANSI colors may be written to ``stream``."""
    if no_color_flag or os.environ.get("NO_COLOR", "") != "":
        return False
    if os.environ.get("FORCE_COLOR", "") not in ("", "0"):
        return True
    if os.environ.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


@dataclass(frozen=True)
class _Marker:
    text: str
    style: str


MARKERS: Mapping[str, _Marker] = {
    "ok": _Marker("[ OK ]", "ok"),
    "warn": _Marker("[WARN]", "warn"),
    "fail": _Marker("[FAIL]", "fail"),
    "info": _Marker("[INFO]", "info"),
    "step": _Marker("[ >> ]", "step"),
    "skip": _Marker("[SKIP]", "skip"),
    "dry": _Marker("[DRY ]", "warn"),
}


class Console:
    """Single entry point for everything the tool prints.

    Instances are cheap; tests create one with ``Console(stream=io.StringIO())``.
    """

    def __init__(
        self,
        *,
        verbosity: Verbosity = Verbosity.NORMAL,
        json_mode: bool = False,
        no_color: bool = False,
        stream: IO[str] | None = None,
        out: IO[str] | None = None,
    ) -> None:
        self.verbosity = verbosity
        self.json_mode = json_mode
        self._stream = stream if stream is not None else sys.stderr
        self._out = out if out is not None else sys.stdout
        self.color = color_enabled(self._stream, no_color_flag=no_color)
        self._log: IO[str] | None = None
        self.log_path: str | None = None
        self._rich = RichConsole(
            file=self._stream,
            theme=THEME,
            no_color=not self.color,
            force_terminal=self.color,
            highlight=False,
            soft_wrap=True,
            emoji=False,
        )

    # -- persistent log ----------------------------------------------------------------
    def attach_log(self, path: str) -> None:
        """Mirror every status line (all levels, uncolored, redacted) to a log file.

        The file is created with mode 0640 and lines are timestamped in UTC (ISO 8601).
        """
        os.makedirs(os.path.dirname(path), mode=0o750, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o640)
        self._log = os.fdopen(fd, "a", encoding="utf-8")
        self.log_path = path

    def detach_log(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None

    def _to_log(self, label: str, message: str) -> None:
        if self._log is not None:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            for line in redact(message).splitlines() or [""]:
                self._log.write(f"{stamp} {label} {line}\n")
            self._log.flush()

    # -- status lines ----------------------------------------------------------------
    def _line(self, kind: str, message: str, min_level: Verbosity) -> None:
        marker = MARKERS[kind]
        self._to_log(marker.text, message)
        if self.verbosity < min_level:
            return
        self._rich.print(
            f"[{marker.style}]{marker.text}[/{marker.style}] {_escape(redact(message))}"
        )

    def step(self, message: str) -> None:
        self._line("step", message, Verbosity.NORMAL)

    def ok(self, message: str) -> None:
        self._line("ok", message, Verbosity.NORMAL)

    def info(self, message: str) -> None:
        self._line("info", message, Verbosity.NORMAL)

    def skip(self, message: str) -> None:
        self._line("skip", message, Verbosity.NORMAL)

    def dry(self, message: str) -> None:
        self._line("dry", message, Verbosity.NORMAL)

    def warn(self, message: str) -> None:
        # Warnings are shown even in quiet mode: they are actionable.
        self._line("warn", message, Verbosity.QUIET)

    def fail(self, message: str, *, hint: str | None = None) -> None:
        self._line("fail", message, Verbosity.QUIET)
        if hint:
            self._rich.print(f"       [dim]hint:[/dim] {_escape(redact(hint))}")

    def verbose(self, message: str) -> None:
        self._to_log("[VERB]", message)
        if self.verbosity >= Verbosity.VERBOSE:
            self._rich.print(f"[dim]       {_escape(redact(message))}[/dim]")

    def debug(self, message: str) -> None:
        self._to_log("[DBUG]", message)
        if self.verbosity >= Verbosity.DEBUG:
            self._rich.print(f"[dim]debug: {_escape(redact(message))}[/dim]")

    def heading(self, title: str) -> None:
        self._to_log("[====]", title)
        if self.verbosity >= Verbosity.NORMAL:
            self._rich.rule(f"[key]{_escape(title)}[/key]", align="left")

    # -- structured output -----------------------------------------------------------
    def table(
        self,
        title: str,
        columns: Sequence[str],
        rows: Sequence[Sequence[Any]],
    ) -> None:
        """Print a table for humans (ignored in JSON mode: use :meth:`result`)."""
        if self.json_mode or self.verbosity < Verbosity.NORMAL:
            return
        table = Table(title=title, title_justify="left", header_style="key")
        for column in columns:
            table.add_column(column, overflow="fold")
        for row in rows:
            table.add_row(*(_escape(redact(str(cell))) for cell in row))
        self._rich.print(table)

    def kv(self, title: str, data: Mapping[str, Any]) -> None:
        """Print key/value pairs for humans."""
        self.table(title, ("Key", "Value"), [(k, _fmt(v)) for k, v in data.items()])

    def result(self, payload: Mapping[str, Any] | Sequence[Any]) -> None:
        """Emit the machine-readable result (stdout). Only written in JSON mode."""
        if self.json_mode:
            text = json.dumps(payload, indent=2, sort_keys=True, default=str)
            self._out.write(redact(text) + "\n")
            self._out.flush()

    def print(self, renderable: Any) -> None:
        """Print an arbitrary Rich renderable (human mode only)."""
        if not self.json_mode and self.verbosity >= Verbosity.NORMAL:
            self._rich.print(renderable)

    # -- progress --------------------------------------------------------------------
    @contextmanager
    def progress(self, *, transfer: bool = False) -> Iterator[Progress]:
        """Progress bars; disabled (but still usable) in quiet/JSON/non-TTY mode."""
        columns: list[Any] = [SpinnerColumn(), TextColumn("{task.description}"), BarColumn()]
        if transfer:
            columns += [DownloadColumn(), TransferSpeedColumn(), TimeRemainingColumn()]
        disable = self.json_mode or self.verbosity < Verbosity.NORMAL or not self.color
        with Progress(*columns, console=self._rich, disable=disable, transient=True) as bar:
            yield bar

    @property
    def rich(self) -> RichConsole:
        return self._rich


def _escape(text: str) -> str:
    """Escape Rich markup in data so a model name like ``[foo]`` prints verbatim."""
    return text.replace("[", r"\[")


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "-"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value) or "-"
    return str(value)
