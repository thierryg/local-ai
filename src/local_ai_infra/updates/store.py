"""Files of the updates subsystem (all JSON, written atomically).

Root writes (``local-ai-update.service``, ``local-ai-update-config.service``), the console
(user ``local-ai``) only reads, except the request directory it writes into:

* ``/var/lib/local-ai/updates/state.json``: last run summary, "since" timestamps (reboot
  required, held security updates), restore data (native timers disabled, zypper locks).
* ``/var/lib/local-ai/updates/history/<id>.json``: one report per run (kept: :data:`KEEP`).
* ``/var/lib/local-ai/updates/pending.json``: cached list of pending packages (refresh).
* ``/var/lib/local-ai/updates/changelogs/<name>.json``: cached changelogs.
* ``/var/lib/local-ai/updates/requests/<id>.json|.log``: results and progress of console
  requests (configure, refresh, changelog, reboot, run).
* ``/var/lib/local-ai/web/update-requests/``: requests written by the console (untrusted).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import stat
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import UsageError
from local_ai_infra.core.transaction import atomic_write

if TYPE_CHECKING:
    from local_ai_infra.core.paths import Paths

KEEP = 200
"""Reports kept in the history (about seven months of daily runs)."""
ID_RE = re.compile(r"^\d{8}T\d{6}Z-[a-f0-9]{6}$")
REQUEST_ID_RE = re.compile(r"^[a-f0-9]{16}$")
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_~-]{0,127}(:[a-z0-9_-]{1,16})?$")
"""Package names accepted from the console (also checked against the pending list)."""
MAX_REQUEST_BYTES = 64 * 1024
FILE_MODE = 0o644
DIR_MODE = 0o755


def now_iso(moment: dt.datetime | None = None) -> str:
    return (moment or dt.datetime.now(dt.UTC)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: Any) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    except ValueError:
        return None


def new_id() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)


def base_dir(paths: Paths) -> Path:
    return paths.state / "updates"


def history_dir(paths: Paths) -> Path:
    return base_dir(paths) / "history"


def results_dir(paths: Paths) -> Path:
    return base_dir(paths) / "requests"


def changelog_dir(paths: Paths) -> Path:
    return base_dir(paths) / "changelogs"


def request_dir(paths: Paths) -> Path:
    """Written by the console user, read (untrusted) by the root units."""
    return paths.state / "web" / "update-requests"


def state_file(paths: Paths) -> Path:
    return base_dir(paths) / "state.json"


def pending_file(paths: Paths) -> Path:
    return base_dir(paths) / "pending.json"


def log_dir(paths: Paths) -> Path:
    return paths.logs


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    atomic_write(path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode(), FILE_MODE)


# -- state ------------------------------------------------------------------------------------
def load_state(paths: Paths) -> dict[str, Any]:
    return read_json(state_file(paths)) or {}


def save_state(paths: Paths, data: dict[str, Any]) -> None:
    write_json(state_file(paths), data)


def update_state(paths: Paths, **values: Any) -> dict[str, Any]:
    data = load_state(paths)
    for key, value in values.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    save_state(paths, data)
    return data


# -- history ----------------------------------------------------------------------------------
def save_report(paths: Paths, report: dict[str, Any]) -> Path:
    rid = str(report["id"])
    if not ID_RE.match(rid):
        raise ValueError(f"invalid report id {rid!r}")
    path = history_dir(paths) / f"{rid}.json"
    write_json(path, report)
    prune(paths)
    return path


def prune(paths: Paths, keep: int = KEEP) -> None:
    files = sorted(history_dir(paths).glob("*.json"))
    for old in files[:-keep] if len(files) > keep else []:
        with contextlib.suppress(OSError):
            old.unlink()


def list_reports(paths: Paths, limit: int = 50) -> list[dict[str, Any]]:
    """Newest first, summaries only (no package lists)."""
    out = []
    for path in sorted(history_dir(paths).glob("*.json"), reverse=True)[: max(limit, 0)]:
        data = read_json(path)
        if data is None:
            continue
        out.append(summary(data))
    return out


def summary(report: dict[str, Any]) -> dict[str, Any]:
    packages = report.get("packages") or {}
    return {
        "id": report.get("id"),
        "started": report.get("started"),
        "finished": report.get("finished"),
        "duration_s": report.get("duration_s"),
        "trigger": report.get("trigger"),
        "actor": report.get("actor"),
        "scope": report.get("scope"),
        "mode": report.get("mode"),
        "mechanism": report.get("mechanism"),
        "dry_run": report.get("dry_run"),
        "result": report.get("result"),
        "changed": len(packages.get("upgraded") or [])
        + len(packages.get("installed") or [])
        + len(packages.get("removed") or []),
        "reboot_required": (report.get("reboot") or {}).get("required"),
        "errors": (report.get("errors") or [])[:3],
    }


def load_report(paths: Paths, rid: str) -> dict[str, Any] | None:
    if not ID_RE.match(rid):
        return None
    return read_json(history_dir(paths) / f"{rid}.json")


def last_report(paths: Paths) -> dict[str, Any] | None:
    files = sorted(history_dir(paths).glob("*.json"))
    return read_json(files[-1]) if files else None


# -- locking ----------------------------------------------------------------------------------
@contextlib.contextmanager
def run_lock(paths: Paths) -> Iterator[bool]:
    """Exclusive, non-blocking lock of one updates run/request; yields False when busy."""
    lock = base_dir(paths) / "run.lock"
    lock.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


# -- untrusted input --------------------------------------------------------------------------
def read_untrusted(path: Path, limit: int = MAX_REQUEST_BYTES) -> bytes:
    """Read a file from a directory the console user controls: no symlink, regular, bounded."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError as exc:
        raise UsageError(f"{path.name}: missing") from exc
    except OSError as exc:
        raise UsageError(f"{path.name}: refused ({exc.strerror})") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise UsageError(f"{path.name}: not a regular file of at most {limit} bytes")
        return handle.read(limit + 1)[:limit]


def append_log(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, FILE_MODE)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(time.strftime("%H:%M:%S ", time.gmtime()) + line + "\n")


__all__ = [
    "ID_RE",
    "KEEP",
    "PACKAGE_RE",
    "REQUEST_ID_RE",
    "append_log",
    "base_dir",
    "changelog_dir",
    "history_dir",
    "last_report",
    "list_reports",
    "load_report",
    "load_state",
    "new_id",
    "now_iso",
    "parse_iso",
    "pending_file",
    "prune",
    "read_json",
    "read_untrusted",
    "request_dir",
    "results_dir",
    "run_lock",
    "save_report",
    "save_state",
    "state_file",
    "summary",
    "update_state",
    "write_json",
]
