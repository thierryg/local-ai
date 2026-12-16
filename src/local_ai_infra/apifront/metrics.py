"""Prometheus metrics of the API front (``/metrics`` on the internal port only).

Same exposition helpers as the metrics agent (``monitoring.prometheus``). Label values are
bounded: ``client`` is a console token label, ``model`` is a routable model or ``unknown``,
``endpoint`` is a route template. Names verified against docs/research/observability.md
naming rules (``local_ai_*`` prefix, base units, ``_total`` counters) on 2026-12-15.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from local_ai_infra.monitoring.prometheus import (
    Counter,
    Gauge,
    Histogram,
    MetricFamily,
    Registry,
)

DURATION_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 900.0)
TTFT_BUCKETS = (0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0)


class ApiMetrics:
    def __init__(self) -> None:
        self.registry = Registry()
        r = self.registry
        self.requests = r.register(
            Counter(
                "local_ai_api_requests_total",
                "Requests handled by the API front",
                ("client", "model", "endpoint", "status"),
            )
        )
        self.duration = r.register(
            Histogram(
                "local_ai_api_request_duration_seconds",
                "Request duration through the API front (until the last byte)",
                ("model", "endpoint"),
                DURATION_BUCKETS,
            )
        )
        self.ttft = r.register(
            Histogram(
                "local_ai_api_ttft_seconds",
                "Time to the first upstream response byte (first SSE event when streaming)",
                ("model", "endpoint"),
                TTFT_BUCKETS,
            )
        )
        self.tokens = r.register(
            Counter(
                "local_ai_api_tokens_total",
                "Tokens reported by upstream usage fields",
                ("client", "model", "type"),
            )
        )
        self.preset_clamps = r.register(
            Counter(
                "local_ai_api_preset_clamps_total",
                "Client generation values clamped into a model preset's allowed range",
                ("model", "key"),
            )
        )
        self.in_flight = r.register(
            Gauge("local_ai_api_in_flight_requests", "Requests being proxied", ("endpoint",))
        )
        self._in_flight: dict[str, int] = {}

    def add_upstream_callback(self, callback: Callable[[], Iterable[MetricFamily]]) -> None:
        self.registry.add_callback(callback)

    def begin(self, endpoint: str) -> None:
        self._in_flight[endpoint] = self._in_flight.get(endpoint, 0) + 1
        self.in_flight.set({"endpoint": endpoint}, self._in_flight[endpoint])

    def end(self, endpoint: str) -> None:
        self._in_flight[endpoint] = max(0, self._in_flight.get(endpoint, 0) - 1)
        self.in_flight.set({"endpoint": endpoint}, self._in_flight[endpoint])

    def render(self) -> str:
        return self.registry.render()
