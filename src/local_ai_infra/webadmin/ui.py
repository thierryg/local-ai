"""Presentation helpers: Jinja filters and server-side SVG sparklines.

Sparklines are rendered on the server as inline SVG using only presentation attributes and
CSS classes (no ``style=`` attribute), so they comply with the CSP (no ``unsafe-inline``).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from html import escape
from typing import Any


def human_bytes(value: Any) -> str:
    if value is None or value == "":
        return "-"
    try:
        size = float(value)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"  # pragma: no cover


def human_rate(value: Any) -> str:
    return "-" if value is None else human_bytes(value) + "/s"


def pct(value: Any, digits: int = 0) -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):.{digits}f} %"
    except (TypeError, ValueError):
        return str(value)


def number(value: Any) -> str:
    if value is None:
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    for suffix, scale in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("k", 1e3)):
        if abs(num) >= scale:
            return f"{num / scale:.1f}{suffix}"
    return f"{num:.0f}" if num == int(num) else f"{num:.1f}"


def timestamp(value: Any) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(float(value), tz=dt.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    return str(value)


def ratio(used: Any, total: Any) -> float | None:
    try:
        return 100.0 * float(used) / float(total) if total else None
    except (TypeError, ValueError):
        return None


def level(value: Any, warn: float = 80.0, crit: float = 95.0) -> str:
    """Severity class for a percentage (always shown with text, never color alone)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "unknown"
    return "crit" if v >= crit else "warn" if v >= warn else "ok"


def sparkline(
    values: Sequence[float | None],
    *,
    width: int = 160,
    height: int = 32,
    maximum: float | None = 100.0,
    label: str = "",
) -> str:
    points = [v for v in values if v is not None]
    title = escape(label or "trend")
    if len(points) < 2:
        return (
            f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{title}: collecting data"></svg>'
        )
    top = maximum if maximum is not None else max(points) or 1.0
    top = max(top, *points, 1e-09)
    step = width / (len(points) - 1)
    coords = " ".join(
        f"{i * step:.1f},{height - 2 - (height - 4) * (v / top):.1f}" for i, v in enumerate(points)
    )
    last = points[-1]
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'role="img" aria-label="{title}: last {last:.0f}, min {min(points):.0f}, '
        f'max {max(points):.0f}"><title>{title}</title>'
        f'<polyline class="spark-line" fill="none" points="{coords}"/></svg>'
    )


FILTERS = {
    "bytes": human_bytes,
    "rate": human_rate,
    "pct": pct,
    "num": number,
    "ts": timestamp,
    "level": level,
}
