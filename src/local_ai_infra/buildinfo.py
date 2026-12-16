"""Provenance of the installed build: the git commit a release wheel was built from.

``scripts/build_release.py`` exports a commit of the reference repository with
``git archive`` (no uncommitted file can enter the wheel) and writes
``local_ai_infra/_build_info.json`` into that export before building. A wheel built from a
working tree has no such file: :func:`build_info` then returns an empty mapping and
``local-ai --version`` reports the version alone.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

BUILD_INFO = "_build_info.json"
KEYS = ("commit", "describe", "committed", "built", "ref")


def build_info() -> dict[str, str]:
    """``{"commit", "describe", "committed", "built", "ref"}`` or ``{}`` (not a release build)."""
    try:
        text = (resources.files("local_ai_infra") / BUILD_INFO).read_text(encoding="utf-8")
        data: Any = json.loads(text)
    except (FileNotFoundError, OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: str(data[k]) for k in KEYS if k in data}


def version_line(version: str) -> str:
    """``local-ai 0.1.0.dev0 (commit 5bd0920, built 2026-12-16T17:50:00Z)``."""
    info = build_info()
    if not info.get("commit"):
        return f"local-ai {version}"
    parts = [f"commit {info.get('describe') or info['commit'][:12]}"]
    if info.get("built"):
        parts.append(f"built {info['built']}")
    return f"local-ai {version} ({', '.join(parts)})"
