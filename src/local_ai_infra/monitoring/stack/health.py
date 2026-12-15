"""Readiness checks of stack components and runtimes (read-only HTTP GETs on loopback).

Readiness endpoints (upstream docs, verified 2026-12-15): Prometheus and Alertmanager
``/-/ready``, Loki ``/ready``, Alloy ``/-/ready``, Grafana ``/api/health``; exporters and the
agent answer ``/metrics`` (agent: ``/healthz``). Runtimes: vLLM/llama.cpp ``/metrics``
(llama.cpp answers 404/501 without ``--metrics``), Ollama ``/api/version`` (no metrics).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from typing import Any

import httpx

from local_ai_infra.settings import Settings


@dataclass(frozen=True)
class Endpoint:
    name: str
    url: str
    kind: str
    """``stack`` (installed by local-ai) or ``runtime``."""
    note: str = ""


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


READY_PATHS: dict[str, str] = {
    "node-exporter": "/metrics",
    "smartctl-exporter": "/metrics",
    "dcgm-exporter": "/metrics",
    "amd-metrics-exporter": "/metrics",
    "agent": "/healthz",
    "prometheus": "/-/ready",
    "alertmanager": "/-/ready",
    "loki": "/ready",
    "alloy": "/-/ready",
    "grafana": "/api/health",
}


def stack_endpoints(ports: dict[str, int]) -> list[Endpoint]:
    return [
        Endpoint(name, f"http://127.0.0.1:{ports[name]}{path}", "stack")
        for name, path in READY_PATHS.items()
        if name in ports
    ]


def runtime_endpoints(settings: Settings) -> list[Endpoint]:
    rts = settings.runtimes
    out = []
    if rts.llama_cpp.enabled:
        out.append(
            Endpoint(
                "llama.cpp",
                f"http://{rts.llama_cpp.host}:{rts.llama_cpp.port}/metrics",
                "runtime",
                "needs llama-server --metrics",
            )
        )
    if rts.vllm.enabled:
        out.append(Endpoint("vllm", f"http://{rts.vllm.host}:{rts.vllm.port}/metrics", "runtime"))
    if rts.ollama.enabled:
        out.append(
            Endpoint(
                "ollama",
                f"http://{rts.ollama.host}:{rts.ollama.port}/api/version",
                "runtime",
                "no /metrics upstream: probes and process metrics only",
            )
        )
    return out


def check_endpoint(
    client: httpx.Client, endpoint: Endpoint, clock: Callable[[], float] = time.perf_counter
) -> CheckResult:
    start = clock()
    try:
        response = client.get(endpoint.url)
    except httpx.ConnectError:
        return CheckResult(endpoint.name, False, "connection refused (not running?)", endpoint.url)
    except httpx.TimeoutException:
        return CheckResult(endpoint.name, False, "timeout", endpoint.url)
    except httpx.HTTPError as exc:
        return CheckResult(endpoint.name, False, f"error: {exc}", endpoint.url)
    elapsed_ms = (clock() - start) * 1000
    if response.status_code == 200:
        detail = f"HTTP 200 in {elapsed_ms:.0f} ms"
        if endpoint.note:
            detail += f" ({endpoint.note})"
        return CheckResult(endpoint.name, True, detail, endpoint.url)
    detail = f"HTTP {response.status_code}"
    if endpoint.name == "llama.cpp" and response.status_code in (404, 501):
        detail += ": /metrics disabled, start llama-server with --metrics"
    return CheckResult(endpoint.name, False, detail, endpoint.url)


def check_prometheus_targets(client: httpx.Client, base_url: str) -> list[CheckResult]:
    """One result per active scrape target, from ``/api/v1/targets``."""
    url = base_url.rstrip("/") + "/api/v1/targets?state=active"
    try:
        data = client.get(url).raise_for_status().json()
    except (httpx.HTTPError, ValueError) as exc:
        return [CheckResult("prometheus targets", False, f"cannot list targets: {exc}", url)]
    results = []
    for target in data.get("data", {}).get("activeTargets", []):
        labels = target.get("labels", {})
        name = f"target {labels.get('job', '?')} {labels.get('instance', '?')}"
        health = target.get("health", "unknown")
        detail = health if health == "up" else f"{health}: {target.get('lastError', '')}".strip()
        results.append(CheckResult(name, health == "up", detail, target.get("scrapeUrl")))
    return results


def check_all(
    endpoints: Sequence[Endpoint],
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 2.0,
) -> list[CheckResult]:
    with httpx.Client(transport=transport, timeout=timeout) as client:
        return [check_endpoint(client, e) for e in endpoints]
