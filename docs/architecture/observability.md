# Observability architecture: metrics and logs

Summary of the monitoring design (decision D-04). The full reference, including the metric
catalog, alert rules and dashboards, is [docs/monitoring/architecture.md](../monitoring/architecture.md).
Status: **Unit tested**. Live sampling and NVML were run read-only on a real host. The stack
has not yet been installed on a host.

## 1. Metrics pipeline

```mermaid
flowchart LR
    subgraph SOURCES["Sources (all on 127.0.0.1)"]
        NODE["node_exporter :9100<br/>CPU, RAM, PSI, disk, network, systemd"]
        SMART["smartctl_exporter :9633<br/>NVMe / SATA health"]
        DCGM["DCGM exporter :9400<br/>NVIDIA, container"]
        AMD["AMD device-metrics exporter :5000<br/>container"]
        LLAMA["llama-server /metrics :9931"]
        VLLM["vLLM /metrics :8000"]
        AGENT["local-ai agent :9464<br/>synthetic TTFT / ITL / tokens/s probes,<br/>model inventory, per-process GPU and RAM"]
    end
    PROM["Prometheus :9090<br/>scrape, recording rules local_ai_runtime_*,<br/>alert rules, retention monitoring.prometheus_retention"]
    AM["Alertmanager :9093"]
    GRAF["Grafana :3000<br/>dashboards local-ai-overview, local-ai-logs"]
    RECV["Receivers: webhook, SMTP (operator-configured)"]
    CLI["local-ai monitoring status / scrape / probe"]
    WEB["Web console /admin/gpu, /admin/usage"]

    NODE --> PROM
    SMART --> PROM
    DCGM --> PROM
    AMD --> PROM
    LLAMA --> PROM
    VLLM --> PROM
    AGENT --> PROM
    AGENT -->|"streaming probe, optional probe token"| LLAMA
    PROM --> AM --> RECV
    PROM --> GRAF
    CLI -.-> LLAMA
    CLI -.-> PROM
    WEB -.-> PROM
```

Why the agent exists: Ollama exposes no metrics endpoint, llama.cpp exposes counters but no
TTFT histogram, and no exporter attributes GPU memory to the model that uses it
([research README §3](../research/README.md#3-findings-that-change-the-initial-specification),
finding 8). The agent measures latency from the client side with a short streaming request
(`monitoring.probe_interval_seconds`, default 300 s, `monitoring.probe_max_tokens`, default 32).

Alert rules shipped in `monitoring/prometheus/rules/local-ai.rules.yml`:
`LocalAITargetDown`, `LocalAIGpuMemoryHigh`, `LocalAIGpuTemperatureHigh`, `LocalAIGpuXidError`,
`LocalAINodeMemoryPressure`, `LocalAINodeIoPressure`, `LocalAIDiskFreeLow`,
`LocalAINvmeCriticalWarning`, `LocalAIKvCacheSaturated`, `LocalAIProbeTtftHigh`,
`LocalAIProbeErrors`, `LocalAIProbeStale`.

## 2. Logs pipeline

```mermaid
flowchart LR
    subgraph EMIT["Emitters"]
        U["systemd units local-ai-*.service, ollama.service"]
        OPLOG["Operation logs /var/log/local-ai/*.log<br/>install, models-install, tune...<br/>uncolored, timestamped, secrets redacted"]
        AUDIT["/var/log/local-ai/web-audit.log<br/>JSON lines"]
    end
    J["journald"]
    ALLOY["Grafana Alloy :12345<br/>loki.source.journal + loki.source.file<br/>loki.process relabeling"]
    LOKI["Loki :3100<br/>retention monitoring.loki_retention"]
    GRAF["Grafana :3000<br/>Explore, local-ai-logs dashboard"]
    JC["journalctl -u UNIT<br/>local-ai runtime logs NAME"]

    U --> J --> ALLOY
    OPLOG --> ALLOY
    AUDIT --> ALLOY
    ALLOY --> LOKI --> GRAF
    J --> JC
```

With `monitoring.logs: journald-only`, Alloy and Loki are not installed. Logs then stay in
journald and in `/var/log/local-ai`. Promtail is not used: it reached end of life on
2026-03-02.

## 3. Install and health

`local-ai monitoring install` (or the installer stage apply) downloads each component from
its pinned URL in `config/monitoring-versions.toml` and verifies the SHA-256 or the image
digest. It installs each component under `/opt/local-ai/<component>/<version>` with a
`current` symlink, writes `/etc/local-ai/monitoring/`, and starts the unit. The DCGM exporter
is skipped, with the reason shown in the plan, when no container engine or NVIDIA Container
Toolkit is present.

`local-ai monitoring status` checks each component on its loopback port. During
installation, a monitoring check failure is a warning (exit 14). It never rolls back the
runtimes ([installation](../installation/installation.md#why-optional-checks-do-not-roll-back)).
