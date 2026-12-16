"""Shared state of the AI console pages (``app.state.ai``); tests override the transports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.webadmin.ai.bench import BenchStore
from local_ai_infra.webadmin.ai.changes import (
    ApplyWorkflow,
    IacMarkers,
    PendingChanges,
    backend_for,
    drift,
    history_for,
    load_iac,
)
from local_ai_infra.webadmin.ai.inference import InferenceClient, client_for

if TYPE_CHECKING:
    from local_ai_infra.webadmin.app import WebState

PROMETHEUS_URL = "http://127.0.0.1:9090"
"""Prometheus of the monitoring stack (monitoring/prometheus/prometheus.yml, loopback)."""


@dataclass
class AiConsole:
    state: WebState
    pending: PendingChanges = field(default_factory=PendingChanges)
    inference_transport: httpx.BaseTransport | None = None
    """Tests: fake API front. ``None`` = the real one (or the demo upstream in demo mode)."""
    prometheus_transport: httpx.BaseTransport | None = None
    prometheus_url: str = PROMETHEUS_URL
    sleep: Any = None

    def __post_init__(self) -> None:
        self.history = history_for(self.state.ctx)
        self.bench = BenchStore(self.state.ctx.paths.state / "web" / "benchmarks")

    @property
    def ctx(self) -> Any:
        return self.state.ctx

    @property
    def demo(self) -> bool:
        from local_ai_infra.webadmin.services import RuntimesAdapter  # noqa: PLC0415

        return not isinstance(self.state.services.runtimes, RuntimesAdapter)

    def client(self) -> InferenceClient:
        return client_for(
            self.ctx, self.state.tokens, demo=self.demo, transport=self.inference_transport
        )

    def workflow(self) -> ApplyWorkflow:
        import time  # noqa: PLC0415

        return ApplyWorkflow(
            self.ctx,
            backend_for(self.ctx, self.state.services),
            self.history,
            health_timeout=self.state.health_timeout,
            health_interval=self.state.health_interval,
            sleep=self.sleep or time.sleep,
        )

    def iac(self) -> IacMarkers:
        return load_iac(self.ctx)

    def drift(self) -> list[str]:
        try:
            return drift(self.ctx, self.history)
        except (LocalAIError, OSError):
            return []

    def snapshot(self) -> dict[str, Any]:
        try:
            return self.state.latest_snapshot()
        except (LocalAIError, OSError):
            return {}

    def served_models(self) -> list[str]:
        """Names clients can request (served models, aliases), best effort."""
        names: list[str] = []
        try:
            for r in self.state.services.runtimes.list():
                if r.get("served_model"):
                    names.append(str(r["served_model"]))
        except LocalAIError:
            pass
        try:
            for m in self.state.services.models.installed():
                names.append(str(m.get("alias") or m["id"]))
        except LocalAIError:
            pass
        return list(dict.fromkeys(names))


__all__ = ["PROMETHEUS_URL", "AiConsole"]
