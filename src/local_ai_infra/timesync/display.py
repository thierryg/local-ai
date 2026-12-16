"""Display time zone and the compact clock badge of both web UIs.

* :func:`display_timezone`: ``time.timezone`` from the configuration file, else the host's
  time zone, else UTC. Called on every page render, so it runs **no command**: it reads the
  configuration file and ``/etc/localtime`` / ``/etc/timezone`` and caches the answer until
  one of their ``stat`` signatures changes (a change made by the console's root service is
  picked up at the next request).
* :func:`time_badge` feeds ``_time_status.html`` (admin console and chat). The chat variant
  shows the time and time zone only (no NTP internals). The admin variant adds an OK/WARN
  badge from ``timedatectl show`` (``NTPSynchronized``), cached 60 s.
* :func:`install_template_globals` registers ``time_badge()`` in a Jinja2 environment.
"""

from __future__ import annotations

import datetime as dt
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import yaml

from local_ai_infra.timesync import parsers
from local_ai_infra.timesync.detect import timedatectl_show, timezone_from_files
from local_ai_infra.timesync.zones import format_offset, is_valid_zone

if TYPE_CHECKING:
    from jinja2 import Environment

    from local_ai_infra.core.context import AppContext

BADGE_SYNC_TTL = 60.0
_lock = threading.Lock()
_zone_cache: dict[str, tuple[tuple[Any, ...], str | None]] = {}
_sync_cache: dict[str, tuple[float, bool | None]] = {}


def _signature(path: Path) -> tuple[Any, ...]:
    try:
        st = os.lstat(path)
    except OSError:
        return (None,)
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _config_path(ctx: Any) -> Path:
    explicit = getattr(ctx, "config_file", None)
    return Path(explicit) if explicit else Path(ctx.paths.config_file)


def configured_zone(path: Path) -> str | None:
    """``time.timezone`` of a configuration file (``None``: absent, invalid or unreadable)."""
    try:
        data = yaml.safe_load(path.read_text("utf-8")) or {}
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return None
    section = data.get("time") if isinstance(data, dict) else None
    zone = section.get("timezone") if isinstance(section, dict) else None
    return zone if isinstance(zone, str) and is_valid_zone(zone) else None


def _env_zone() -> str | None:
    zone = os.environ.get("LOCAL_AI__TIME__TIMEZONE")
    return zone if zone and is_valid_zone(zone) else None


def display_zone_name(ctx: AppContext) -> str | None:
    config = _config_path(ctx)
    files = (config, ctx.paths.host("/etc/localtime"), ctx.paths.host("/etc/timezone"))
    key = str(config) + "|" + str(ctx.paths.root)
    signature = (*(_signature(p) for p in files), _env_zone())
    with _lock:
        cached = _zone_cache.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]
    zone = _env_zone() or configured_zone(config) or timezone_from_files(ctx)[0]
    with _lock:
        _zone_cache[key] = (signature, zone)
    return zone


def display_timezone(ctx: AppContext) -> ZoneInfo:
    """Time zone the UIs render timestamps in (configured, else host, else UTC).

    Returns a :class:`zoneinfo.ZoneInfo` (``ZoneInfo("UTC")`` as the last resort)."""
    zone = display_zone_name(ctx)
    try:
        return ZoneInfo(zone or "UTC")
    except (ValueError, OSError):
        return ZoneInfo("UTC")


def _kernel_synchronized(ctx: AppContext, clock: Callable[[], float]) -> bool | None:
    key = str(ctx.paths.root)
    now = clock()
    with _lock:
        cached = _sync_cache.get(key)
        if cached is not None and now - cached[0] < BADGE_SYNC_TTL:
            return cached[1]
    value = parsers.yes_no(timedatectl_show(ctx).get("NTPSynchronized"))
    with _lock:
        _sync_cache[key] = (now, value)
    return value


def clear_caches() -> None:
    with _lock:
        _zone_cache.clear()
        _sync_cache.clear()


def time_badge(
    ctx: AppContext,
    *,
    chat: bool = False,
    now: dt.datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Context of ``_time_status.html``.

    Keys: ``time`` (``HH:MM``), ``date``, ``iso`` (UTC ISO 8601, for ``<time datetime>``),
    ``zone`` (IANA name), ``abbreviation`` (``CET``), ``utc_offset`` (``+01:00``); admin
    only: ``sync`` (``ok`` / ``warn`` / ``unknown``)."""
    tz = display_timezone(ctx)
    moment = (now or dt.datetime.now(dt.UTC)).astimezone(tz)
    data: dict[str, Any] = {
        "time": moment.strftime("%H:%M"),
        "date": moment.strftime("%Y-%m-%d"),
        "iso": moment.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "zone": str(getattr(tz, "key", "UTC")),
        "abbreviation": moment.tzname() or "UTC",
        "utc_offset": format_offset(moment.utcoffset()),
    }
    if not chat:
        synced = _kernel_synchronized(ctx, clock)
        data["sync"] = "ok" if synced else ("warn" if synced is False else "unknown")
    return data


def install_template_globals(env: Environment, ctx: AppContext, *, chat: bool = False) -> None:
    """``{{ time_badge() }}`` for the ``_time_status.html`` partial (never raises)."""

    def badge() -> dict[str, Any] | None:
        try:
            return time_badge(ctx, chat=chat)
        except Exception:  # noqa: BLE001 - a header badge must never break a page
            return None

    env.globals["time_badge"] = badge


__all__ = [
    "clear_caches",
    "configured_zone",
    "display_timezone",
    "display_zone_name",
    "install_template_globals",
    "time_badge",
]
