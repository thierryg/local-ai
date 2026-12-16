"""Render the files each component needs on the host (pure functions, unit-tested).

Production paths are fixed (``/opt/local-ai``, ``/etc/local-ai``, ``/var/lib/local-ai``);
:class:`~local_ai_infra.core.paths.Paths` only relocates WHERE files are written (tests,
containers), never what the units and configs reference.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import yaml

from local_ai_infra.monitoring.stack.catalog import read_asset, render_template
from local_ai_infra.settings import Settings

OPT = "/opt/local-ai"
ETC = "/etc/local-ai"
STATE = "/var/lib/local-ai"
MONITORING_ETC = f"{ETC}/monitoring"
MONITORING_USER = "local-ai-mon"

# Prometheus job -> component (or runtime settings attribute) that makes it relevant.
JOB_COMPONENT = {
    "prometheus": "prometheus",
    "alertmanager": "alertmanager",
    "node": "node-exporter",
    "smartctl": "smartctl-exporter",
    "dcgm": "dcgm-exporter",
    "amd-gpu": "amd-metrics-exporter",
    "local-ai-agent": "agent",
    "loki": "loki",
    "alloy": "alloy",
    "grafana": "grafana",
}
JOB_RUNTIME = {"vllm": "vllm", "llama-cpp": "llama_cpp"}
"""Runtime jobs kept only when the runtime is enabled (SGLang has no settings yet: dropped)."""

RUNTIME_KEY_CREDENTIAL = "runtime-api-key"
"""systemd credential of Prometheus holding the runtimes' API key (``api.token``)."""
PROMETHEUS_CREDENTIALS = "/run/credentials/local-ai-prometheus.service"


def scrapes_with_runtime_key(settings: Settings) -> bool:
    """llama.cpp started with ``--api-key-file`` also protects ``/metrics`` (HTTP 401 without
    the key). Prometheus then reads the key through ``LoadCredential=``: systemd copies the
    0600 root file for this service only, so the monitoring account never gets the
    ``local-ai`` group (which would expose every token)."""
    return bool(settings.security.require_token and settings.runtimes.llama_cpp.enabled)


def llama_metrics_model(settings: Settings) -> str | None:
    """Served name whose llama.cpp metrics Prometheus scrapes (router mode needs one).

    Only the first model served by llama.cpp: in router mode a request naming a model that
    is not loaded may load it, so scraping every model would keep them all in memory (and
    evict each other when ``models_max`` is lower)."""
    for sel in settings.models.selected:
        if sel.runtime in (None, "llama.cpp", "llamacpp", "llama-cpp"):
            return sel.alias or sel.id
    return None


AGENT_PROBE_CREDENTIAL = "probe-token"
"""Name the metrics agent reads (``$CREDENTIALS_DIRECTORY/probe-token``, monitoring/probe.py)."""


def agent_credentials(settings: Settings) -> str:
    """``LoadCredential=`` line of the metrics agent unit: its synthetic probes call the
    runtimes directly, which require the runtime API key when ``require_token`` is set
    (llama.cpp answered "Invalid API Key" every probe interval and the probe stayed at 0)."""
    if not settings.security.require_token:
        return ""
    return f"LoadCredential={AGENT_PROBE_CREDENTIAL}:{ETC}/tokens/api.token"


def prometheus_credentials(settings: Settings) -> str:
    """``LoadCredential=`` line of the Prometheus unit (empty when nothing needs a key)."""
    if not scrapes_with_runtime_key(settings):
        return ""
    return f"LoadCredential={RUNTIME_KEY_CREDENTIAL}:{ETC}/tokens/api.token"


@dataclass(frozen=True)
class RenderedFile:
    path: str
    """Absolute production path, e.g. ``/etc/local-ai/monitoring/loki/loki-config.yaml``."""
    content: str
    mode: int = 0o644


def render_prometheus(settings: Settings, components: Sequence[str]) -> str:
    data = yaml.safe_load(read_asset("monitoring/prometheus/prometheus.yml"))
    kept = []
    for job in data["scrape_configs"]:
        name = job["job_name"]
        if name in JOB_COMPONENT:
            if JOB_COMPONENT[name] not in components:
                continue
            if name == "local-ai-agent":
                port = settings.monitoring.agent_port
                job["static_configs"][0]["targets"] = [f"127.0.0.1:{port}"]
        elif name == "local-ai-api":
            front = settings.api_front
            if not front.enabled:
                continue
            job["static_configs"][0]["targets"] = [f"127.0.0.1:{front.internal_port}"]
        elif name in JOB_RUNTIME:
            runtime = getattr(settings.runtimes, JOB_RUNTIME[name])
            if not runtime.enabled:
                continue
            job["static_configs"][0]["targets"] = [f"{runtime.host}:{runtime.port}"]
            if name == "llama-cpp" and (model := llama_metrics_model(settings)):
                # Router mode: /metrics answers 400 "model name is missing" without ?model=.
                job["params"] = {"model": [model]}
            if name == "llama-cpp" and scrapes_with_runtime_key(settings):
                job["authorization"] = {
                    "type": "Bearer",
                    "credentials_file": f"{PROMETHEUS_CREDENTIALS}/{RUNTIME_KEY_CREDENTIAL}",
                }
        else:
            continue
        kept.append(job)
    data["scrape_configs"] = kept
    if "alertmanager" not in components:
        data.pop("alerting", None)
    header = (
        "# Rendered by `local-ai monitoring install` from monitoring/prometheus/prometheus.yml.\n"
        "# Edit /etc/local-ai/config.yaml and re-run the install instead of this file.\n"
    )
    return header + yaml.safe_dump(data, sort_keys=False)


def render_loki(settings: Settings) -> str:
    text = read_asset("monitoring/loki/loki-config.yaml")
    return re.sub(
        r"(?m)^(\s*retention_period:\s*)\S+",
        lambda m: m.group(1) + settings.monitoring.loki_retention,
        text,
    )


def component_files(name: str, settings: Settings, components: Sequence[str]) -> list[RenderedFile]:
    """Configuration files of one component (not units, not binaries)."""
    m = MONITORING_ETC
    if name == "prometheus":
        return [
            RenderedFile(f"{m}/prometheus/prometheus.yml", render_prometheus(settings, components)),
            RenderedFile(
                f"{m}/prometheus/rules/local-ai.rules.yml",
                read_asset("monitoring/prometheus/rules/local-ai.rules.yml"),
            ),
        ]
    if name == "alertmanager":
        return [
            RenderedFile(
                f"{m}/alertmanager/alertmanager.yml",
                read_asset("monitoring/alertmanager/alertmanager.yml"),
            )
        ]
    if name == "loki":
        return [RenderedFile(f"{m}/loki/loki-config.yaml", render_loki(settings))]
    if name == "alloy":
        return [
            RenderedFile(f"{m}/alloy/config.alloy", read_asset("monitoring/alloy/config.alloy"))
        ]
    if name == "grafana":
        files = [
            RenderedFile(f"{m}/grafana/grafana.ini", read_asset("monitoring/grafana/grafana.ini")),
            RenderedFile(
                f"{m}/grafana/provisioning/dashboards/local-ai.yml",
                read_asset("monitoring/grafana/provisioning/dashboards/local-ai.yml"),
            ),
            RenderedFile(
                f"{m}/grafana/dashboards/local-ai-overview.json",
                read_asset("monitoring/grafana/dashboards/local-ai-overview.json"),
            ),
        ]
        datasources = yaml.safe_load(
            read_asset("monitoring/grafana/provisioning/datasources/local-ai.yml")
        )
        if "loki" not in components:
            datasources["datasources"] = [
                d for d in datasources["datasources"] if d.get("type") != "loki"
            ]
        else:
            files.append(
                RenderedFile(
                    f"{m}/grafana/dashboards/local-ai-logs.json",
                    read_asset("monitoring/grafana/dashboards/local-ai-logs.json"),
                )
            )
        files.append(
            RenderedFile(
                f"{m}/grafana/provisioning/datasources/local-ai.yml",
                "# Rendered by `local-ai monitoring install`.\n"
                + yaml.safe_dump(datasources, sort_keys=False),
            )
        )
        return files
    return []


UNIT_FILES = {
    "node-exporter": "local-ai-node-exporter.service",
    "smartctl-exporter": "local-ai-smartctl-exporter.service",
    "dcgm-exporter": "local-ai-dcgm-exporter.service",
    "amd-metrics-exporter": "local-ai-amd-metrics-exporter.service",
    "agent": "local-ai-agent.service",
    "prometheus": "local-ai-prometheus.service",
    "alertmanager": "local-ai-alertmanager.service",
    "loki": "local-ai-loki.service",
    "alloy": "local-ai-alloy.service",
    "grafana": "local-ai-grafana.service",
}


def render_unit(name: str, values: Mapping[str, str]) -> str:
    base = {"OPT": OPT, "ETC": ETC, "STATE": STATE, "USER": MONITORING_USER}
    return render_template(read_asset(f"systemd/{UNIT_FILES[name]}"), base | dict(values))
