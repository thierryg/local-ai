"""Check cache (``/var/lib/local-ai/components/check-cache.json``).

The page, the summary and the daily e-mail read the cache only: an unreachable source never
fails a page. A failed check keeps the previous candidates and records the error with the
attempt time, so the console shows "unknown, last checked <time>".
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.model import Status
from local_ai_infra.core.transaction import atomic_write

if TYPE_CHECKING:
    from local_ai_infra.core.paths import Paths

CACHE_FILE = "check-cache.json"
CACHE_VERSION = 1


def state_dir(paths: Paths) -> Path:
    return paths.state / "components"


def cache_file(paths: Paths) -> Path:
    return state_dir(paths) / CACHE_FILE


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_hours(stamp: str | None, now: dt.datetime | None = None) -> float | None:
    if not stamp:
        return None
    try:
        when = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ((now or dt.datetime.now(dt.UTC)) - when).total_seconds() / 3600


class CheckCache:
    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def for_paths(cls, paths: Paths) -> CheckCache:
        return cls(cache_file(paths))

    def load(self) -> dict[str, Status]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
            return {}
        out: dict[str, Status] = {}
        for item in data.get("items") or []:
            with contextlib.suppress(KeyError, TypeError, ValueError):
                status = Status.from_dict(item)
                out[status.component] = status
        return out

    def meta(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in data.items() if k != "items"} if isinstance(data, dict) else {}

    def save(self, items: dict[str, Status], *, checked_at: str | None = None) -> None:
        payload = {
            "version": CACHE_VERSION,
            "checked_at": checked_at or now_iso(),
            "items": [s.to_dict() for s in sorted(items.values(), key=lambda s: s.component)],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        atomic_write(self.path, json.dumps(payload, indent=1, sort_keys=True).encode(), 0o640)
        with contextlib.suppress(OSError):  # keep the directory owner (service account)
            info = self.path.parent.stat()
            if os.geteuid() == 0:
                os.chown(self.path, info.st_uid, info.st_gid)


__all__ = ["CACHE_FILE", "CheckCache", "age_hours", "cache_file", "now_iso", "state_dir"]
