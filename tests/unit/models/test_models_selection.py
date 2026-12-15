"""Model selection for the installer (interactive and unattended)."""

from __future__ import annotations

import io
from collections.abc import Iterator

from local_ai_infra.core.context import AppContext
from local_ai_infra.models import load_catalog, select_models_interactively
from local_ai_infra.models.estimator import GIB
from tests.unit.models.conftest import write_config


def answers(*lines: str) -> Iterator[str]:
    yield from (line + "\n" for line in lines)


def test_non_interactive_returns_configured_selection(app_ctx: AppContext) -> None:
    write_config(
        app_ctx, "models:\n  selected:\n    - id: qwen3.5-9b\n      quantization: Q4_K_M\n"
    )
    selected = select_models_interactively(app_ctx, load_catalog(app_ctx), None)
    assert [(s.id, s.quantization) for s in selected] == [("qwen3.5-9b", "Q4_K_M")]


def test_non_interactive_empty_selection_warns(
    app_ctx: AppContext, console_stream: io.StringIO
) -> None:
    app_ctx.assume_yes = True
    assert select_models_interactively(app_ctx, load_catalog(app_ctx), None) == []
    assert "[WARN] no model selected" in console_stream.getvalue()
    assert "--yes" in console_stream.getvalue()


def test_interactive_filter_then_pick(app_ctx: AppContext, console_stream: io.StringIO) -> None:
    app_ctx.interactive = True
    feed = answers("reranker", "x", "9", "1,3")
    selected = select_models_interactively(
        app_ctx,
        load_catalog(app_ctx),
        {"vram_bytes": 24 * GIB, "ram_bytes": 64 * GIB},
        read_line=lambda: next(feed),
    )
    out = console_stream.getvalue()
    assert "invalid answer" in out
    assert "choose numbers between 1 and 3" in out
    assert "estimates, not guarantees" in out
    assert [s.id for s in selected] == ["bge-reranker-v2-m3", "qwen3-reranker-0.6b"]


def test_interactive_empty_answer_selects_nothing(app_ctx: AppContext) -> None:
    app_ctx.interactive = True
    assert (
        select_models_interactively(app_ctx, load_catalog(app_ctx), None, read_line=lambda: "\n")
        == []
    )
