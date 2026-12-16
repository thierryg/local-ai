"""AI console of the admin web app: everything an AI engineer tunes on the local stack.

Pages (all also available as JSON under ``/admin/api/ai/...``; every POST is
CSRF-protected and audited):

==========================  =====================================================================
``/admin/ai/overview``      KPIs (Prometheus when available), runtime health, alerts, changes
``/admin/ai/runtimes``      typed runtime parameter editor (llama.cpp, vLLM, Ollama)
``/admin/ai/presets``       per-model generation defaults applied by the API front, profiles
``/admin/ai/adapters``      LoRA adapters (fine-tuning): register, attach, detach, remove
``/admin/ai/routing``       aliases, default model, enabled models, API front limits
``/admin/ai/playground``    prompt one model or compare up to three, with TTFT and tokens/s
``/admin/ai/benchmarks``    short load tests (background jobs), history and comparison
``/admin/ai/planner``       interactive memory planner (VRAM/RAM estimate per GPU)
``/admin/ai/hardware``      live GPU view and host tuning proposals (apply/revert as jobs)
``/admin/ai/history``       versioned configuration, diffs, rollback, export/import
==========================  =====================================================================

Every configuration change goes through :mod:`.changes` (diff preview, Transaction,
restart, health check + ``/v1/models`` probe, automatic rollback, history, audit).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI
from fastapi.responses import Response

from local_ai_infra.i18n import N_
from local_ai_infra.webadmin.ai.context import AiConsole
from local_ai_infra.webadmin.navigation import register_nav

if TYPE_CHECKING:
    from local_ai_infra.webadmin.app import WebState

NAV_ENTRIES: tuple[tuple[str, str, str, str, int], ...] = (
    # Labels are translated where the sidebar is rendered (base.html: _(item.label)).
    ("ai-overview", N_("AI overview"), "/admin/ai/overview", "overview", 20),
    ("ai-params", N_("Runtime parameters"), "/admin/ai/runtimes", "inference", 15),
    ("ai-presets", N_("Model presets"), "/admin/ai/presets", "inference", 30),
    ("ai-adapters", N_("Adapters (fine-tuning)"), "/admin/ai/adapters", "inference", 35),
    ("ai-routing", N_("Routing & limits"), "/admin/ai/routing", "inference", 40),
    ("ai-playground", N_("Playground"), "/admin/ai/playground", "inference", 50),
    ("ai-bench", N_("Benchmarks"), "/admin/ai/benchmarks", "inference", 60),
    ("ai-hardware", N_("GPU live & tuning"), "/admin/ai/hardware", "hardware", 20),
    ("ai-planner", N_("Memory planner"), "/admin/ai/planner", "hardware", 30),
    ("ai-history", N_("Configuration history"), "/admin/ai/history", "operations", 30),
)


def register(
    app: FastAPI,
    state: WebState,
    *,
    render: Callable[..., Response],
    confirm_page: Callable[..., Response | None],
    submit_job: Callable[..., str],
) -> AiConsole:
    """Add the AI console pages and APIs; returns the console context (``app.state.ai``)."""
    from local_ai_infra.webadmin.ai import (  # noqa: PLC0415
        views_config,
        views_models,
        views_tools,
    )

    console = AiConsole(state)
    app.state.ai = console
    for key, label, href, section, order in NAV_ENTRIES:
        register_nav(key, label, href, section=section, order=order)
    deps: dict[str, Any] = {
        "render": render,
        "confirm_page": confirm_page,
        "submit_job": submit_job,
    }
    helpers = views_config.register(app, console, **deps)
    views_models.register(app, console, helpers, render=render)
    views_tools.register(app, console, **deps)
    return console


__all__ = ["AiConsole", "register"]
