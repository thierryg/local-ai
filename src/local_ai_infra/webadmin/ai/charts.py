"""Inline SVG charts (no CDN, no inline style: CSP ``style-src 'self'``).

Colors come from CSS classes (``.viz-s1``..``.viz-s3`` in admin.css, light and dark steps of
the validated reference palette, first three slots only: they pass the all-pairs checks).
Every mark carries a ``<title>`` (native hover tooltip); every chart is paired with a
table view in the template, so identity never relies on color alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

from markupsafe import Markup

MAX_SERIES = 3


def _nice(value: float) -> float:
    if value <= 0:
        return 1.0
    exp = 10.0 ** len(str(int(value))) / 10.0
    for step in (1.0, 2.0, 2.5, 5.0, 10.0):
        if step * exp >= value:
            return float(step * exp)
    return float(10 * exp)  # pragma: no cover


def _fmt(value: float) -> str:
    if value >= 100:
        return f"{value:.0f}"
    if value >= 10:
        return f"{value:.1f}"
    return f"{value:.2f}"


def grouped_bars(
    categories: Sequence[str],
    series: Sequence[tuple[str, Sequence[float | None]]],
    *,
    unit: str,
    title: str,
    width: int = 640,
    height: int = 240,
) -> Markup:
    """Vertical grouped bars: one group per category, one bar per series (<= 3)."""
    series = list(series)[:MAX_SERIES]
    values = [v for _, vals in series for v in vals if v is not None]
    top = _nice(max(values) if values else 1.0)
    left, right, bottom, head = 48, 8, 28, 12
    plot_w, plot_h = width - left - right, height - bottom - head
    group_w = plot_w / max(1, len(categories))
    bar_w = max(6.0, min(28.0, (group_w - 12) / max(1, len(series)) - 2))
    parts = [
        f'<svg class="viz" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(title)}" width="100%" preserveAspectRatio="xMinYMin meet">'
    ]
    for i in range(5):
        y = head + plot_h - plot_h * i / 4
        parts.append(
            f'<line class="viz-grid" x1="{left}" x2="{width - right}" y1="{y:.1f}" y2="{y:.1f}"/>'
        )
        parts.append(
            f'<text class="viz-axis" x="{left - 6}" y="{y + 4:.1f}" '
            f'text-anchor="end">{_fmt(top * i / 4)}</text>'
        )
    for gi, cat in enumerate(categories):
        gx = left + gi * group_w
        total = len(series) * (bar_w + 2)
        start = gx + (group_w - total) / 2
        for si, (name, vals) in enumerate(series):
            v = vals[gi] if gi < len(vals) else None
            if v is None:
                continue
            h = plot_h * v / top
            x = start + si * (bar_w + 2)
            y = head + plot_h - h
            parts.append(
                f'<rect class="viz-s{si + 1}" x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
                f'height="{max(h, 1):.1f}" rx="2"><title>{escape(name)} · {escape(cat)}: '
                f"{_fmt(v)} {escape(unit)}</title></rect>"
            )
        parts.append(
            f'<text class="viz-axis" x="{gx + group_w / 2:.1f}" y="{height - 8}" '
            f'text-anchor="middle">{escape(cat)}</text>'
        )
    parts.append(f'<text class="viz-axis" x="4" y="10">{escape(unit)}</text></svg>')
    return Markup("".join(parts))  # noqa: S704 - built from escaped strings and numbers


def lines(
    series: Sequence[tuple[str, Sequence[float]]],
    *,
    unit: str,
    title: str,
    x_label: str = "s",
    width: int = 640,
    height: int = 200,
) -> Markup:
    """Line chart over a shared integer x (seconds), one line per series (<= 3)."""
    series = [(n, list(v)) for n, v in list(series)[:MAX_SERIES]]
    n = max((len(v) for _, v in series), default=0)
    values = [x for _, v in series for x in v]
    top = _nice(max(values) if values else 1.0)
    left, right, bottom, head = 48, 8, 24, 12
    plot_w, plot_h = width - left - right, height - bottom - head
    parts = [
        f'<svg class="viz" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(title)}" width="100%" preserveAspectRatio="xMinYMin meet">'
    ]
    for i in range(5):
        y = head + plot_h - plot_h * i / 4
        parts.append(
            f'<line class="viz-grid" x1="{left}" x2="{width - right}" y1="{y:.1f}" y2="{y:.1f}"/>'
        )
        parts.append(
            f'<text class="viz-axis" x="{left - 6}" y="{y + 4:.1f}" '
            f'text-anchor="end">{_fmt(top * i / 4)}</text>'
        )
    step = plot_w / max(1, n - 1)
    for si, (name, vals) in enumerate(series):
        if not vals:
            continue
        pts = " ".join(
            f"{left + i * step:.1f},{head + plot_h - plot_h * v / top:.1f}"
            for i, v in enumerate(vals)
        )
        parts.append(
            f'<polyline class="viz-line viz-s{si + 1}" points="{pts}">'
            f"<title>{escape(name)}</title></polyline>"
        )
        for i, v in enumerate(vals):
            cx, cy = left + i * step, head + plot_h - plot_h * v / top
            parts.append(
                f'<circle class="viz-hit" cx="{cx:.1f}" cy="{cy:.1f}" r="6">'
                f"<title>{escape(name)} · {i}{x_label}: {_fmt(v)} {escape(unit)}"
                "</title></circle>"
            )
    if n:
        parts.append(f'<text class="viz-axis" x="{left}" y="{height - 6}">0{x_label}</text>')
        parts.append(
            f'<text class="viz-axis" x="{width - right}" y="{height - 6}" '
            f'text-anchor="end">{n - 1}{x_label}</text>'
        )
    parts.append(f'<text class="viz-axis" x="4" y="10">{escape(unit)}</text></svg>')
    return Markup("".join(parts))  # noqa: S704 - built from escaped strings and numbers


def meter_bar(
    parts: Sequence[tuple[str, float, str]],
    total: float,
    *,
    title: str,
    width: int = 640,
    height: int = 28,
) -> Markup:
    """Horizontal stacked bar (weights / KV / overhead vs capacity), labels in the table."""
    total = max(total, sum(v for _, v, _ in parts), 1.0)
    out = [
        f'<svg class="viz" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(title)}" width="100%" preserveAspectRatio="none">',
        f'<rect class="viz-track" x="0" y="4" width="{width}" height="{height - 8}" rx="4"/>',
    ]
    x = 0.0
    for name, value, css in parts:
        w = width * value / total
        if w <= 0:
            continue
        out.append(
            f'<rect class="{escape(css)}" x="{x:.1f}" y="4" width="{max(w - 2, 1):.1f}" '
            f'height="{height - 8}" rx="3"><title>{escape(name)}</title></rect>'
        )
        x += w
    out.append("</svg>")
    return Markup("".join(out))  # noqa: S704 - built from escaped strings and numbers


__all__ = ["grouped_bars", "lines", "meter_bar"]
