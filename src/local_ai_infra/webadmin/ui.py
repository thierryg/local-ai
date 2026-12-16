"""Presentation helpers: Jinja filters and server-side SVG sparklines.

Sparklines are rendered on the server as inline SVG using only presentation attributes and
CSS classes (no ``style=`` attribute), so they comply with the CSP (no ``unsafe-inline``).
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from typing import Any

from local_ai_infra.i18n import format_datetime, format_decimal, gettext


def human_bytes(value: Any) -> str:
    if value is None or value == "":
        return "-"
    try:
        size = float(value)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{format_decimal(size, 1)} {unit}"
        size /= 1024
    return f"{format_decimal(size, 1)} TiB"  # pragma: no cover


def human_rate(value: Any) -> str:
    return "-" if value is None else human_bytes(value) + "/s"


def pct(value: Any, digits: int = 0) -> str:
    if value is None:
        return "-"
    try:
        return f"{format_decimal(float(value), digits)} %"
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
            return f"{format_decimal(num / scale, 1)}{suffix}"
    return f"{num:.0f}" if num == int(num) else format_decimal(num, 1)


def timestamp(value: Any) -> str:
    """Epoch seconds in the display time zone and the current language's format (for a
    ``<time>`` element with the UTC value in its tooltip, use the ``time_tag`` filter)."""
    if value is None or value == "":
        return "-"
    if isinstance(value, (int, float)):
        return format_datetime(value)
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
    title = escape(label or gettext("trend"))
    if len(points) < 2:
        text = escape(gettext("%(label)s: collecting data", label=label or gettext("trend")))
        return (
            f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{text}"></svg>'
        )
    top = maximum if maximum is not None else max(points) or 1.0
    top = max(top, *points, 1e-09)
    step = width / (len(points) - 1)
    coords = " ".join(
        f"{i * step:.1f},{height - 2 - (height - 4) * (v / top):.1f}" for i, v in enumerate(points)
    )
    last = points[-1]
    summary = escape(gettext("%(label)s: last %(last)s, min %(min)s, max %(max)s",
                             label=label or gettext("trend"), last=f"{last:.0f}",
                             min=f"{min(points):.0f}", max=f"{max(points):.0f}"))  # fmt: skip
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'role="img" aria-label="{summary}"><title>{title}</title>'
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
