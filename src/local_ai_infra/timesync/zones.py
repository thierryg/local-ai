"""IANA time zone helpers: allow-list, grouping by region, offsets and abbreviations.

The allow-list is :func:`zoneinfo.available_timezones` (system tz database, or the
``tzdata`` package): a zone name is never used to build a path before it was found there.
"""

from __future__ import annotations

import datetime as dt
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

REGIONS: tuple[str, ...] = (
    "Africa",
    "America",
    "Antarctica",
    "Arctic",
    "Asia",
    "Atlantic",
    "Australia",
    "Europe",
    "Indian",
    "Pacific",
)
"""Canonical areas of the tz database (legacy aliases such as ``US/Eastern`` stay valid but
are not offered in the lists)."""


@lru_cache(maxsize=1)
def all_zones() -> frozenset[str]:
    return frozenset(available_timezones())


def is_valid_zone(name: str) -> bool:
    if not isinstance(name, str) or not name or ".." in name or name.startswith("/"):
        return False
    return name in all_zones() or name == "UTC"


@lru_cache(maxsize=1)
def canonical_zones() -> tuple[str, ...]:
    zones = {z for z in all_zones() if z.split("/", 1)[0] in REGIONS and "/" in z}
    return ("UTC", *sorted(zones))


def list_zones(filter_text: str | None = None, *, include_all: bool = False) -> list[str]:
    """Zone names, optionally filtered (case-insensitive substring, ``_`` matches a space)."""
    source = sorted(all_zones() | {"UTC"}) if include_all else list(canonical_zones())
    if not filter_text:
        return source
    needle = filter_text.strip().lower().replace(" ", "_")[:64]
    return [z for z in source if needle in z.lower()]


def grouped_zones(filter_text: str | None = None) -> list[tuple[str, list[str]]]:
    """``[(region, [zones...]), ...]`` for a ``<select>`` with ``<optgroup>`` elements."""
    groups: dict[str, list[str]] = {}
    for zone in list_zones(filter_text):
        region = zone.split("/", 1)[0] if "/" in zone else "UTC"
        groups.setdefault(region, []).append(zone)
    order = ["UTC", *REGIONS]
    return [(r, groups[r]) for r in order if r in groups]


def format_offset(offset: dt.timedelta | None) -> str:
    """``+01:00`` / ``-03:30`` / ``+00:00``."""
    if offset is None:
        return "+00:00"
    minutes = int(offset.total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    hours, mins = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}:{mins:02d}"


def zone_details(name: str | None, now: dt.datetime | None = None) -> dict[str, Any]:
    """Local time, abbreviation, UTC offset and DST state of ``name`` (UTC when unknown)."""
    tz: dt.tzinfo
    try:
        tz = ZoneInfo(name) if name and is_valid_zone(name) else dt.UTC
    except (ZoneInfoNotFoundError, ValueError):
        tz = dt.UTC
    moment = (now or dt.datetime.now(dt.UTC)).astimezone(tz)
    dst = moment.dst()
    return {
        "name": name if tz is not dt.UTC else (name if name == "UTC" else "UTC"),
        "abbreviation": moment.tzname() or "UTC",
        "utc_offset": format_offset(moment.utcoffset()),
        "dst": bool(dst and dst.total_seconds()),
        "local_time": moment.strftime("%Y-%m-%d %H:%M:%S"),
        "iso": moment.isoformat(timespec="seconds"),
    }


__all__ = [
    "REGIONS",
    "all_zones",
    "canonical_zones",
    "format_offset",
    "grouped_zones",
    "is_valid_zone",
    "list_zones",
    "zone_details",
]
