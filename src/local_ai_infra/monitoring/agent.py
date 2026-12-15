"""The local-ai metrics agent: what the reused exporters do not provide (decision D-04).

* Periodic synthetic streaming probes per (runtime, model) -> ``local_ai_probe_*``.
* Model inventory -> ``local_ai_model_info``.
* TLS certificates served by Caddy (status file of the check timer) ->
  ``local_ai_tls_cert_*``.
* Per-process / per-model resource attribution of inference runtimes, evaluated at scrape
  time -> ``local_ai_runtime_process_*``, ``local_ai_runtime_gpu_memory_bytes``.

Host metrics (CPU, RAM, PSI, disks, network) and GPU device metrics are deliberately NOT
exported: node_exporter and the vendor GPU exporter own them.

The HTTP endpoint is stdlib ``http.server`` in a thread, loopback-only unless
``monitoring.allow_non_loopback`` is set. It serves ``GET /metrics`` and ``GET /healthz``.
"""

from __future__ import annotations

import ipaddress
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

from local_ai_infra import __version__
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.monitoring.collectors import RuntimesSection
from local_ai_infra.monitoring.probe import ERROR_CLASSES, ProbeClient, ProbeResult, ProbeTarget
from local_ai_infra.monitoring.prometheus import (
    CONTENT_TYPE,
    Counter,
    Gauge,
    Histogram,
    MetricFamily,
    Registry,
)
from local_ai_infra.monitoring.tls import tls_families

ITL_BUCKETS = (0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5)
TPS_HELP = "Decode throughput of the last synthetic probe (tokens/s)"


def check_bind_address(host: str, *, allow_non_loopback: bool) -> None:
    """Refuse a non-loopback listen address unless explicitly allowed by settings."""
    if host == "localhost":
        return
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError as exc:
        raise ConfigError(f"listen address must be an IP address, got {host!r}") from exc
    if not loopback and not allow_non_loopback:
        raise ConfigError(
            f"refusing to expose the metrics agent on non-loopback address {host}",
            hint="set monitoring.allow_non_loopback: true in /etc/local-ai/config.yaml "
            "and protect the port with a firewall",
        )


def parse_listen(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdigit() or not 0 < int(port) < 65536:
        raise ConfigError(f"invalid listen address {value!r}", hint="use HOST:PORT")
    return host.strip("[]") or "127.0.0.1", int(port)


@dataclass(frozen=True)
class ModelEntry:
    model: str
    runtime: str
    endpoint: str
    source: str
    """``configured`` (settings.models.selected) or ``discovered`` (runtime API)."""
    quantization: str = ""
    context_length: str = ""


class MetricsAgent:
    def __init__(
        self,
        targets: Sequence[ProbeTarget],
        *,
        probe_client: ProbeClient,
        runtime_reader: Callable[[], RuntimesSection] | None = None,
        models: Sequence[ModelEntry] = (),
        interval_seconds: float = 300.0,
        wall_clock: Callable[[], float] = time.time,
        discover: Callable[[], tuple[list[ProbeTarget], list[ModelEntry]]] | None = None,
        tls_status: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self.targets = list(targets)
        self.discover = discover
        self.tls_status = tls_status
        self.probe_client = probe_client
        self.runtime_reader = runtime_reader
        self.models = list(models)
        self.interval = interval_seconds
        self.wall_clock = wall_clock
        self.last_results: list[ProbeResult] = []
        self._lock = threading.Lock()
        labels = ("runtime", "model", "endpoint")
        r = self.registry = Registry()
        self.ttft = r.register(
            Histogram("local_ai_probe_ttft_seconds", "Synthetic probe time to first token", labels)
        )
        self.itl = r.register(
            Histogram(
                "local_ai_probe_inter_token_latency_seconds",
                "Synthetic probe gap between streamed chunks",
                labels,
                ITL_BUCKETS,
            )
        )
        self.e2e = r.register(
            Histogram("local_ai_probe_e2e_seconds", "Synthetic probe end-to-end latency", labels)
        )
        self.tps = r.register(Gauge("local_ai_probe_tokens_per_second", TPS_HELP, labels))
        self.requests = r.register(
            Counter("local_ai_probe_requests_total", "Synthetic probes run", labels)
        )
        self.errors = r.register(
            Counter(
                "local_ai_probe_errors_total",
                "Synthetic probes failed, by error class",
                (*labels, "error"),
            )
        )
        self.success = r.register(
            Gauge("local_ai_probe_success", "1 if the last probe succeeded, else 0", labels)
        )
        self.last_run = r.register(
            Gauge(
                "local_ai_probe_last_run_timestamp_seconds",
                "UNIX time of the last probe",
                labels,
            )
        )
        self.completion_tokens = r.register(
            Gauge("local_ai_probe_completion_tokens", "Tokens generated by the last probe", labels)
        )
        info = r.register(Gauge("local_ai_agent_info", "Agent build information", ("version",)))
        info.set({"version": __version__}, 1)
        self.model_info = r.register(
            Gauge(
                "local_ai_model_info",
                "Models known to the agent (value is always 1)",
                ("model", "runtime", "endpoint", "source", "quantization", "context_length"),
            )
        )
        self.set_models(self.models)
        self._init_series(self.targets)
        r.add_callback(self._runtime_families)
        if tls_status is not None:
            r.add_callback(lambda: tls_families(tls_status()))

    def _init_series(self, targets: Iterable[ProbeTarget]) -> None:
        """Pre-create counters at 0 so ``rate()``/``increase()`` work from the first error."""
        for target in targets:
            labels = self._labels(target)
            self.requests.inc(labels, 0)
            for error in ERROR_CLASSES:
                self.errors.inc(labels | {"error": error}, 0)

    def refresh(self) -> None:
        """Re-discover loaded models (runtimes load and unload them over time)."""
        if self.discover is None:
            return
        targets, models = self.discover()
        with self._lock:
            self.targets = targets
        self._init_series(targets)
        self.set_models(models)

    @staticmethod
    def _labels(target: ProbeTarget) -> dict[str, str]:
        return {"runtime": target.runtime, "model": target.model, "endpoint": target.url}

    def set_models(self, models: Iterable[ModelEntry]) -> None:
        self.models = list(models)
        self.model_info.clear()
        for m in self.models:
            self.model_info.set(
                {
                    "model": m.model,
                    "runtime": m.runtime,
                    "endpoint": m.endpoint,
                    "source": m.source,
                    "quantization": m.quantization,
                    "context_length": m.context_length,
                },
                1,
            )

    # -- probes -------------------------------------------------------------------------
    def record(self, result: ProbeResult, target: ProbeTarget) -> None:
        labels = self._labels(target)
        self.requests.inc(labels)
        self.last_run.set(labels, self.wall_clock())
        self.success.set(labels, 1 if result.ok else 0)
        if not result.ok:
            self.errors.inc(labels | {"error": result.error_class or "transport"})
            return
        if result.ttft_seconds is not None:
            self.ttft.observe(labels, result.ttft_seconds)
        if result.e2e_seconds is not None:
            self.e2e.observe(labels, result.e2e_seconds)
        for gap in result.inter_token_latencies:
            self.itl.observe(labels, gap)
        if result.tokens_per_second is not None:
            self.tps.set(labels, result.tokens_per_second)
        if result.completion_tokens is not None:
            self.completion_tokens.set(labels, result.completion_tokens)

    def probe_once(self) -> list[ProbeResult]:
        results = []
        with self._lock:
            targets = list(self.targets)
        for target in targets:
            result = self.probe_client.run(target)
            self.record(result, target)
            results.append(result)
        with self._lock:
            self.last_results = results
        return results

    def run_probes(self, stop: threading.Event) -> None:
        """Probe every ``interval`` seconds until ``stop`` is set (first run immediately)."""
        while not stop.is_set():
            self.refresh()
            self.probe_once()
            stop.wait(self.interval)

    # -- scrape-time attribution -------------------------------------------------------
    def _runtime_families(self) -> list[MetricFamily]:
        if self.runtime_reader is None:
            return []
        section = self.runtime_reader()
        rss = MetricFamily(
            "local_ai_runtime_process_resident_bytes",
            "gauge",
            "Resident memory of inference runtime processes",
        )
        cpu = MetricFamily(
            "local_ai_runtime_process_cpu_percent",
            "gauge",
            "CPU use of inference runtime processes since the previous scrape (100 = 1 core)",
        )
        gpu = MetricFamily(
            "local_ai_runtime_gpu_memory_bytes",
            "gauge",
            "GPU memory used by inference runtime processes (NVML/amdsmi)",
        )
        attribution = MetricFamily(
            "local_ai_runtime_gpu_attribution_available",
            "gauge",
            "1 if per-process GPU memory could be read (vendor binding present)",
        )
        attribution.add({}, 1 if section.gpu_attribution else 0)
        for proc in section.processes:
            labels = {
                "runtime": proc.runtime,
                "model": proc.model or "",
                "pid": str(proc.pid),
                "process": proc.name,
            }
            if proc.rss_bytes is not None:
                rss.add(labels, proc.rss_bytes)
            if proc.cpu_percent is not None:
                cpu.add(labels, proc.cpu_percent)
            if proc.gpu_memory_bytes is not None:
                gpu.add(labels, proc.gpu_memory_bytes)
        return [rss, cpu, gpu, attribution]

    def render(self) -> str:
        return self.registry.render()


# -- HTTP -----------------------------------------------------------------------------------
def route(agent: MetricsAgent, method: str, path: str) -> tuple[int, str, bytes]:
    """Pure request routing (unit-tested without sockets)."""
    clean = path.split("?", 1)[0]
    if method not in ("GET", "HEAD"):
        return 405, "text/plain; charset=utf-8", b"method not allowed\n"
    if clean == "/metrics":
        return 200, CONTENT_TYPE, agent.render().encode("utf-8")
    if clean in ("/healthz", "/-/healthy"):
        return 200, "text/plain; charset=utf-8", b"ok\n"
    if clean == "/":
        return (
            200,
            "text/html; charset=utf-8",
            (
                b"<html><head><title>local-ai agent</title></head><body>"
                b'<h1>local-ai metrics agent</h1><p><a href="/metrics">/metrics</a></p>'
                b"</body></html>\n"
            ),
        )
    return 404, "text/plain; charset=utf-8", b"not found\n"


def make_handler(agent: MetricsAgent) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"local-ai-agent/{__version__}"
        sys_version = ""

        def _reply(self) -> None:
            status, ctype, body = route(agent, self.command, self.path)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 405:
                self.send_header("Allow", "GET, HEAD")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = _reply

        def log_message(self, format: str, *args: Any) -> None:
            """Silence per-request stderr logging (journald would fill with scrapes)."""

    return Handler


class AgentServer:
    """Owns the HTTP server thread and the probe thread."""

    def __init__(self, agent: MetricsAgent, host: str, port: int) -> None:
        self.agent = agent
        self.httpd = ThreadingHTTPServer((host, port), make_handler(agent))
        self.httpd.daemon_threads = True
        self.stop_event = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def address(self) -> tuple[str, int]:
        host, port = self.httpd.server_address[:2]
        return str(host), int(port)

    def start(self, *, probes: bool = True) -> None:
        serve = threading.Thread(target=self.httpd.serve_forever, name="agent-http", daemon=True)
        serve.start()
        self._threads.append(serve)
        if probes and (self.agent.targets or self.agent.discover is not None):
            loop = threading.Thread(
                target=self.agent.run_probes,
                args=(self.stop_event,),
                name="agent-probes",
                daemon=True,
            )
            loop.start()
            self._threads.append(loop)

    def stop(self) -> None:
        self.stop_event.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        for thread in self._threads:
            thread.join(timeout=5)


# -- target discovery -----------------------------------------------------------------------
def discover_models(
    client: httpx.Client, runtime: str, base_url: str, token: str | None = None
) -> list[str]:
    """Models currently LOADED by a runtime (probing an unloaded model would load it).

    * vLLM/SGLang: ``/v1/models`` lists only served models.
    * Ollama: ``/api/ps`` lists loaded models (``/api/tags`` would list everything on disk).
    * llama.cpp: ``/v1/models``; in router mode only entries whose status is ``loaded``.
    """
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    base = base_url.rstrip("/")
    try:
        if runtime == "ollama":
            data = client.get(f"{base}/api/ps", headers=headers).raise_for_status().json()
            return [str(m["name"]) for m in data.get("models", []) if "name" in m]
        data = client.get(f"{base}/v1/models", headers=headers).raise_for_status().json()
    except (httpx.HTTPError, ValueError, AttributeError):
        return []
    models = []
    for entry in data.get("data", []) if isinstance(data, dict) else []:
        if not isinstance(entry, dict) or "id" not in entry:
            continue
        status = entry.get("status")
        if isinstance(status, dict) and status.get("value") not in (None, "loaded"):
            continue
        models.append(str(entry["id"]))
    return models
