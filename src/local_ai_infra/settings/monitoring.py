"""Monitoring stack settings (decision D-04)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from local_ai_infra.settings.base import StrictModel


class MonitoringSettings(StrictModel):
    enabled: bool = True
    stack: Literal["prometheus-grafana", "exporters-only", "none"] = "prometheus-grafana"
    logs: Literal["loki-alloy", "journald-only"] = "loki-alloy"
    """Log pipeline: journald/files -> Grafana Alloy -> Loki -> Grafana, or journald only.

    Promtail is EOL since 2026-03-02; Alloy is its replacement (observability.md §1)."""
    agent_port: int = Field(default=9464, ge=1, le=65535)
    """Port of the local-ai metrics agent (synthetic probes, per-model attribution)."""
    agent_bind: str = "127.0.0.1"
    allow_non_loopback: bool = False
    """Must be true for the agent or any stack component to listen on a non-loopback address."""
    probe_interval_seconds: int = Field(default=300, ge=30)
    probe_max_tokens: int = Field(default=32, ge=1, le=1024)
    node_exporter: bool = True
    gpu_exporter: Literal["auto", "dcgm", "amd", "none"] = "auto"
    smartctl_exporter: bool = True
    prometheus_retention: str = Field(default="30d", pattern=r"^[0-9]+(h|d|w|y)$")
    loki_retention: str = Field(default="744h", pattern=r"^[0-9]+h$")
