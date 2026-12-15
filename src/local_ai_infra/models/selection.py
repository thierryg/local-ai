"""Interactive model selection used by the installer.

``inventory_summary`` (from the hardware inventory) may carry ``vram_bytes`` (usable GPU
memory, all GPUs) and ``ram_bytes`` (system RAM). Without it the fit column shows ``?``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.models.catalog import Catalog, license_info
from local_ai_infra.models.estimator import Fit, check_fit, human_bytes
from local_ai_infra.models.schema import CATEGORIES, CatalogEntry
from local_ai_infra.settings.models import ModelSelection

FIT_LABELS = {
    "fits-vram": "fits VRAM",
    "fits-vram+ram": "needs CPU offload",
    "does-not-fit": "does not fit",
    "unknown": "?",
}


def _capacity(summary: Mapping[str, Any] | None) -> tuple[int, int] | None:
    if not summary:
        return None
    vram, ram = summary.get("vram_bytes"), summary.get("ram_bytes")
    if not isinstance(vram, int) and not isinstance(ram, int):
        return None
    return (vram if isinstance(vram, int) else 0, ram if isinstance(ram, int) else 0)


def fit_for(ctx: AppContext, entry: CatalogEntry, summary: Mapping[str, Any] | None) -> Fit | None:
    capacity = _capacity(summary)
    if capacity is None:
        return None
    return check_fit(
        entry,
        vram_bytes=capacity[0],
        ram_bytes=capacity[1],
        safety_margin=ctx.settings.models.vram_safety_margin,
    )


def _rows(
    ctx: AppContext, entries: list[CatalogEntry], summary: Mapping[str, Any] | None
) -> tuple[list[tuple[str, ...]], dict[str, Fit | None]]:
    rows: list[tuple[str, ...]] = []
    fits: dict[str, Fit | None] = {}
    for number, entry in enumerate(entries, start=1):
        fit = fit_for(ctx, entry, summary)
        fits[entry.id] = fit
        verdict = FIT_LABELS[fit.verdict] if fit else "?"
        if fit and fit.recommendation and fit.verdict != "fits-vram":
            verdict += f" ({fit.recommendation})"
        size = fit.estimate.high if fit else None
        rows.append(
            (
                str(number),
                entry.id,
                entry.category,
                f"{entry.parameters / 1e9:.1f}B" if entry.parameters else "?",
                human_bytes(size) if size else "?",
                license_info(entry).license_class,
                verdict,
            )
        )
    return rows, fits


def select_models_interactively(
    ctx: AppContext,
    catalog: Catalog,
    inventory_summary: dict[str, Any] | None,
    *,
    read_line: Callable[[], str] = sys.stdin.readline,
) -> list[ModelSelection]:
    """Let the operator pick models; non-interactive mode returns the configured selection."""
    configured = list(ctx.settings.models.selected)
    if not ctx.interactive:
        if not configured:
            ctx.console.warn(
                "no model selected (models.selected is empty): nothing will be installed"
                + (" (--yes given)" if ctx.assume_yes else "")
            )
        return configured
    category: str | None = None
    while True:
        entries = [e for e in catalog.filter(category=category) if e.curated]
        rows, fits = _rows(ctx, entries, inventory_summary)
        ctx.console.table(
            "Models" + (f" ({category})" if category else ""),
            ("#", "Id", "Category", "Params", "Est. memory (high)", "License", "Fit"),
            rows,
        )
        ctx.console.info("memory figures are estimates, not guarantees")
        ctx.console.rich.print(
            "[info]?[/info] numbers to select (e.g. 1,3), a category to filter "
            f"({', '.join(CATEGORIES)}, all), or empty for none: ",
            end="",
        )
        answer = read_line().strip().lower()
        if not answer:
            return []
        if answer in CATEGORIES or answer == "all":
            category = None if answer == "all" else answer
            continue
        try:
            picks = sorted({int(p) for p in answer.replace(" ", ",").split(",") if p})
        except ValueError:
            ctx.console.warn(f"invalid answer: {answer!r}")
            continue
        if not picks or any(p < 1 or p > len(entries) for p in picks):
            ctx.console.warn(f"choose numbers between 1 and {len(entries)}")
            continue
        selections = []
        for p in picks:
            entry = entries[p - 1]
            fit = fits.get(entry.id)
            selections.append(
                ModelSelection.model_validate(
                    {
                        "id": entry.id,
                        "quantization": fit.suggested_quantization if fit else None,
                        "context_length": fit.suggested_context if fit else None,
                    }
                )
            )
        ctx.console.ok("selected: " + ", ".join(s.id for s in selections))
        return selections
