"""Wiring between :class:`~local_ai_infra.core.context.AppContext` and the monitoring code.

Command handlers call these functions; they never build samplers or agents themselves.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import NetworkError
from local_ai_infra.monitoring.agent import MetricsAgent, ModelEntry, discover_models
from local_ai_infra.monitoring.collectors import (
    RuntimeProcessCollector,
    RuntimesSection,
    Sampler,
    build_collectors,
)
from local_ai_infra.monitoring.gpu import GpuProbe
from local_ai_infra.monitoring.normalize import NormalizedSample, normalize
from local_ai_infra.monitoring.probe import ProbeClient, ProbeTarget, read_token_file
from local_ai_infra.monitoring.prometheus import ParsedMetrics, parse_text
from local_ai_infra.monitoring.stack import CATALOG_KEY
from local_ai_infra.monitoring.stack.catalog import load_catalog
from local_ai_infra.monitoring.stack.health import (
    CheckResult,
    Endpoint,
    check_all,
    runtime_endpoints,
    stack_endpoints,
)
from local_ai_infra.monitoring.tls import DEFAULT_STATUS_FILE, read_status

RUNTIME_ATTRS = {"llama.cpp": "llama_cpp", "vllm": "vllm", "ollama": "ollama"}


def make_sampler(ctx: AppContext, sections: Sequence[str], *, gpu: bool = True) -> Sampler:
    need_gpu = gpu and any(name in ("gpu", "runtimes") for name in sections)
    return Sampler(
        build_collectors(sections),
        proc_root=ctx.paths.host("/proc"),
        sys_root=ctx.paths.host("/sys"),
        model_store=ctx.paths.models,
        gpu_probe=GpuProbe() if need_gpu else None,
    )


def load_token(ctx: AppContext, path: Path | None) -> str | None:
    if path is None:
        return None
    token = read_token_file(path)
    if token.loose_permissions:
        ctx.console.warn(f"token file {path} is readable by group/others: chmod 600 it")
    return token.token


def enabled_runtimes(ctx: AppContext) -> list[tuple[str, str]]:
    """(runtime, base URL) of every enabled runtime."""
    out = []
    for runtime, attr in RUNTIME_ATTRS.items():
        cfg = getattr(ctx.settings.runtimes, attr)
        if cfg.enabled:
            out.append((runtime, f"http://{cfg.host}:{cfg.port}"))
    return out


def probe_inventory(
    ctx: AppContext, token: str | None, transport: httpx.BaseTransport | None = None
) -> tuple[list[ProbeTarget], list[ModelEntry]]:
    """Probe targets: configured models of enabled runtimes, else loaded models (discovery)."""
    settings = ctx.settings
    targets: list[ProbeTarget] = []
    models: list[ModelEntry] = []
    with httpx.Client(transport=transport, timeout=5.0) as client:
        for runtime, base in enabled_runtimes(ctx):
            configured = [
                m
                for m in settings.models.selected
                if (m.runtime or settings.runtimes.default) == runtime
            ]
            for m in configured:
                name = m.alias or m.id
                targets.append(ProbeTarget(base, name, runtime, token))
                models.append(
                    ModelEntry(
                        name,
                        runtime,
                        base,
                        "configured",
                        m.quantization or "",
                        str(m.context_length or ""),
                    )
                )
            if configured:
                continue
            for name in discover_models(client, runtime, base, token):
                targets.append(ProbeTarget(base, name, runtime, token))
                models.append(ModelEntry(name, runtime, base, "discovered"))
    return targets, models


@dataclass
class _RuntimeReader:
    sampler: Sampler
    lock: threading.Lock

    def __call__(self) -> RuntimesSection:
        with self.lock:
            section = self.sampler.sample().sections[RuntimeProcessCollector.name]
        if not isinstance(section, RuntimesSection):  # pragma: no cover - programming error
            raise TypeError("runtime collector returned an unexpected section")
        return section


def build_agent(
    ctx: AppContext,
    *,
    token_file: Path | None,
    transport: httpx.BaseTransport | None = None,
    interval: float | None = None,
) -> MetricsAgent:
    token = load_token(ctx, token_file)
    settings = ctx.settings.monitoring
    targets, models = probe_inventory(ctx, token, transport)
    sampler = Sampler(
        [RuntimeProcessCollector()],
        proc_root=ctx.paths.host("/proc"),
        sys_root=ctx.paths.host("/sys"),
        gpu_probe=GpuProbe(),
    )
    return MetricsAgent(
        targets,
        probe_client=ProbeClient(transport=transport, max_tokens=settings.probe_max_tokens),
        runtime_reader=_RuntimeReader(sampler, threading.Lock()),
        models=models,
        interval_seconds=interval or settings.probe_interval_seconds,
        discover=lambda: probe_inventory(ctx, token, transport),
        tls_status=lambda: read_status(ctx.paths.host(str(DEFAULT_STATUS_FILE))),
    )


def stack_ports(ctx: AppContext) -> dict[str, int]:
    catalog = load_catalog()
    ports = {name: catalog[key].port for name, key in CATALOG_KEY.items()}
    ports["agent"] = ctx.settings.monitoring.agent_port
    return ports


def stack_status(
    ctx: AppContext, transport: httpx.BaseTransport | None = None
) -> list[tuple[Endpoint, CheckResult]]:
    endpoints = stack_endpoints(stack_ports(ctx)) + runtime_endpoints(ctx.settings)
    results = check_all(endpoints, transport=transport)
    return list(zip(endpoints, results, strict=True))


def scrape(
    url: str,
    *,
    runtime: str | None = None,
    token: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> tuple[ParsedMetrics, list[NormalizedSample]]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with httpx.Client(transport=transport, timeout=10.0) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise NetworkError(f"cannot scrape {url}: {exc}") from exc
    if response.status_code != 200:
        raise NetworkError(
            f"cannot scrape {url}: HTTP {response.status_code}",
            hint="llama-server needs --metrics, SGLang --enable-metrics, OVMS --metrics_enable",
        )
    parsed = parse_text(response.text)
    return parsed, normalize(parsed, runtime)
