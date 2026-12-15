"""Parser for os-release(5) files."""

from __future__ import annotations

import shlex
from pathlib import Path


def parse_os_release(text: str) -> dict[str, str]:
    """Parse ``KEY=value`` lines with shell quoting rules, as specified by os-release(5).

    Invalid lines are ignored (the format is not executable shell; we never source it).
    """
    data: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if not key.replace("_", "").isalnum():
            continue
        try:
            parts = shlex.split(value, posix=True)
        except ValueError:
            continue
        data[key] = parts[0] if parts else ""
    return data


def read_os_release(path: Path) -> dict[str, str]:
    return parse_os_release(path.read_text(encoding="utf-8"))
