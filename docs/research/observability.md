# Observability for a local AI inference server: research and audit

**Status:** Phase 1 research. **Accessed / verified:** 2026-12-15.
**Scope:** metrics, logs, and alerting for a single host (or a few hosts) on GNU/Linux running one or more inference runtimes (vLLM, SGLang, llama.cpp, Ollama, and so on) on NVIDIA, AMD, or Intel GPUs.

**Method.** Release tags and dates come from each project's GitHub `releases.atom` feed or the `releases/latest` redirect. Licenses come from the GitHub REST API (`/repos/O/R` → `license.spdx_id`) and, where the API returned `NOASSERTION`, from the LICENSE file itself. Metric names come from upstream docs or source files. Anything not confirmed from a primary source is marked **unverified**.

**Confidence scale:**
- **H:** read directly from a primary source (repo, official docs, or PyPI) on 2026-12-15.
- **M:** primary source read, but it was partial or ambiguous, or the fact comes from a reputable secondary source.
- **L:** secondary source only, or the sources conflict.

---

## 1. Inventory: infrastructure and observability components

| Component | License (exact) | Latest release (date) | Maintenance | What it collects / does | Reuse relevance | Conf. |
|---|---|---|---|---|---|---|
| Prometheus | Apache-2.0 | 3.17.0 (2026-12-10) | Very active (CNCF graduated) | Pull-based TSDB, PromQL, rule evaluation | **Core.** De facto metrics backend; every runtime below exposes Prometheus text format | H |
| Grafana (OSS) | AGPL-3.0 | v13.4.0 (`releases/latest`; date not captured) | Very active | Dashboards and alerting UI | **Core** for visualization. Use it unmodified as a separate process; AGPL obligations only bite if you modify and network-serve it | H (license/tag) |
| Alertmanager | Apache-2.0 | 0.35.1 (2026-11-24) | Active | Alert routing, dedupe, silencing, receivers (email, webhook, …) | **Core** for alerting | H |
| node_exporter | Apache-2.0 | 1.13.1 (2026-11-19) | Active | Host CPU/mem/disk/net/fs, `hwmon`, `nvme`, `pressure` (PSI, on by default), `textfile` (on by default), `systemd`; `drm` (amdgpu only, off by default) | **Core** host exporter. The `textfile` collector is a cheap integration path for a custom agent | H |
| process-exporter (ncabatoff) | MIT | v0.8.7 (2025-04-21) | **Low activity.** Last release about 20 months ago; last push 2025-04-21 | Per-process-group CPU, mem, IO, and threads, grouped from `/proc` by name or cmdline | Optional. Useful for attributing host resources to `vllm`/`llama-server`/`ollama` processes. Treat as low-maintenance | H |
| cAdvisor | Apache-2.0 (LICENSE file; API reports NOASSERTION) | v0.61.1 (2026-11-18) | Active | Per-container CPU/mem/IO/net via cgroups | Only if runtimes run in containers (Docker/Podman) | H |
| NVIDIA DCGM Exporter | Apache-2.0 | 4.10.0 (2026-11-30) | Active | GPU util, memory, clocks, power, energy, temperature, XID errors, ECC/row-remap, PCIe/NVLink, profiling (tensor/DRAM activity) via DCGM | **Core on NVIDIA.** See the breaking-rename warning in §1.1 | H |
| AMD Device Metrics Exporter (`ROCm/device-metrics-exporter`) | Apache-2.0 | v1.5.4 (2026-11-20) | Active, small community (~71 stars) | Temperature, utilization, memory, power, PCIe bandwidth, performance metrics for AMD GPUs (Instinct focus) | **Core on AMD Instinct.** Consumer Radeon support is **unverified** | H (name/license/release); M (scope) |
| Intel XPU Manager / XPU-SMI | MIT | v2.4.0 (2026-11-23) | Active, small (~215 stars) | Intel **data center** GPU telemetry, health, diagnostics; README lists a "Prometheus exporter" | Only for Intel data center GPUs. No official Intel Prometheus exporter for Arc or iGPU was found (**unverified**) | H (README) |
| Netdata Agent | Agent: GPL-3.0-or-later. Dashboard UI: **NCUL1** (Netdata Cloud UI License v1.0, proprietary, free to use) | v2.13.0 (2026-11-19) | Very active | Auto-discovered per-second metrics, built-in ML anomaly detection, NVIDIA collector | Good for ad-hoc troubleshooting. **Not recommended as the reference stack** because the UI is not OSI-licensed and the agent is opinionated about Netdata Cloud. Debian dropped the package over UI licensing (secondary source) | H (GPL), M (NCUL1, via Wikipedia, ScanCode, and the README link) |
| Glances | LGPL-3.0-only (PyPI license expression; COPYING is LGPLv3) | 5.0.0 / v5.0.0.1 (2026-12-05) | Active | top-like TUI/web UI; exports to Prometheus, InfluxDB, and others; NVIDIA GPU plugin | Optional operator TUI. Not a backend | H |
| OpenTelemetry Collector (core / contrib) | Apache-2.0 | core v1.73.0/v0.167.0 (2026-12-09); contrib v0.167.0 (2026-12-10) | Very active (CNCF) | Receivers (prometheus, hostmetrics, otlp, filelog), processors, exporters | Use it when traces or OTLP are needed, or as a single agent that scrapes and forwards. Overkill for a single host | H |
| OTel GenAI semantic conventions | Apache-2.0 | Moved to `open-telemetry/semantic-conventions-genai` (repo shows no releases; schema URL "TODO"). Core semconv v1.46.0 (2026-12-14) | Active | `gen_ai.*` spans, metrics, events | See §3. **All GenAI metrics are still "Development"** | H |
| VictoriaMetrics (single-node) | Apache-2.0 (community edition; enterprise is separate) | v1.158.0 (2026-12-07) | Very active | Prometheus-compatible TSDB, scraping (`vmagent`), lower RAM and disk use | Alternative to Prometheus for long retention on small hosts | H |
| Telegraf | MIT | v1.41.0 (2026-12-14) | Very active | Plugin agent (300+ inputs, incl. `nvidia_smi`, `prometheus`) | Alternative agent. Mostly relevant if InfluxDB is the backend | H |
| InfluxDB 3 Core | MIT OR Apache-2.0 (README) | v3.12.3 (`releases/latest`); v2.10.3 also maintained (2026-12-08) | Active | Time-series DB (Rust, Arrow, Parquet); SQL and InfluxQL | Not recommended here. Enterprise adds "historical query capability", HA, and read replicas, so Core is intentionally limited for long-range queries (docs page). PromQL ecosystem fit is weaker | H (license), M (Core limits) |
| Grafana Loki | AGPL-3.0 | v3.7.11 stable (`releases/latest`); v4.0.0-rc.7 (2026-12-14) pre-release | Very active | Log aggregation, label-indexed | Optional. Useful for runtime logs (OOM, CUDA errors). journald plus `journalctl` is enough for one host | H |
| Grafana Alloy | Apache-2.0 | v1.23.0 (2026-12-14) | Very active | OTel Collector distribution with programmable pipelines; Prometheus scrape; Loki log shipping | Recommended log shipper if Loki is used | H |
| Grafana Agent | Apache-2.0 | v0.44.8 (2026-03-03); repo moved to `grafana-cold-storage/agent` | **EOL 2025-11-01** (LTS through 2025-10-31); no security fixes | n/a | **Do not use.** Migrate to Alloy | H (repo move), M (EOL date, via Grafana Loki docs and search) |
| smartctl_exporter | Apache-2.0 | 0.15.0 (tagged 2026-09-01; GitHub release 2026-10-07) | Moderate | SMART health, temperature, wear, and media errors for NVMe/SATA (wraps `smartctl --json`) | Recommended. Model storage is NVMe-heavy, and drive wear and temperature matter | H |
| PSI (Linux Pressure Stall Information) | Kernel feature | Kernel ≥4.20 with `CONFIG_PSI` | n/a | `/proc/pressure/{cpu,memory,io}` stall ratios | Exposed by node_exporter's `pressure` collector (enabled by default). Memory and IO pressure are early signals for model-loading stalls and swap thrash | H |

### 1.1 Breaking change: DCGM Exporter 4.9.0 and 4.10.0 metric renames

- **dcgm-exporter 4.9.0 (2026-11-06)** renames the 23 default and profiling fields that DCGM 4.7 deprecates. Eleven of them also change units:
  - clocks: MHz → hertz
  - energy: mJ → J
  - utilization: percent → 0–1 ratio
  - framebuffer: MiB → bytes
  - NVLink throughput: MB/s → bytes/s
- 4.9.0 also renames the driver-version label from `DCGM_FI_DRIVER_VERSION` to `DCGM_FI_SYSTEM_DRIVER_VERSION`.
- **4.10.0** renames four more profiling fields (PCIe and NVLink TX/RX).

Current default names (from `etc/default-counters.csv` on `main`) include:
- `DCGM_FI_DEV_GPU_UTIL_RATIO`
- `DCGM_FI_DEV_FB_USED_BYTES`
- `DCGM_FI_DEV_BOARD_POWER_WATTS`
- `DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL`
- `DCGM_FI_DEV_GPU_TEMP_CELSIUS`
- `DCGM_FI_DEV_XID_ERROR`
- `DCGM_FI_PROF_TENSOR_UTIL_RATIO`
- `DCGM_FI_PROF_PCIE_TX_BYTES_PER_SECOND`

**Consequence:** community dashboards built on the old names (`DCGM_FI_DEV_GPU_UTIL`, `DCGM_FI_DEV_FB_USED`, …), including the popular grafana.com dashboard 12239, will show empty panels against exporter ≥4.9.0 unless they have been updated. Before release, the project must either pin the exporter version or ship its own dashboards and alert rules keyed to the new names. (H, from the release notes in the GitHub releases feed.)

---

## 2. Native runtime metrics

| Runtime | License | Latest release (date) | Metrics endpoint | Key metric names (exact) | Conf. |
|---|---|---|---|---|---|
| **vLLM** | Apache-2.0 | v0.35.0 (2026-12-08); v0.36.0rc0 (2026-12-15) | `/metrics` on the API server port, always on | Server: `vllm:num_requests_running`, `vllm:kv_cache_usage_perc`, `vllm:prefix_cache_queries`, `vllm:prefix_cache_hits`, `vllm:prompt_tokens_total`, `vllm:generation_tokens_total`, `vllm:request_success_total`. Request histograms: `vllm:time_to_first_token_seconds`, `vllm:inter_token_latency_seconds`, `vllm:request_time_per_output_token_seconds`, `vllm:e2e_request_latency_seconds`, `vllm:request_queue_time_seconds`, `vllm:request_prefill_time_seconds`, `vllm:request_decode_time_seconds`, `vllm:request_prompt_tokens`, `vllm:request_generation_tokens`. Info: `vllm:cache_config_info`, `vllm:lora_requests_info`. Removed or deprecated: `vllm:cpu_cache_usage_perc`, `vllm:num_requests_swapped`, `vllm:avg_prompt_throughput_toks_per_s`, `vllm:time_in_queue_requests` | H (design doc, "latest" docs). `vllm:num_requests_waiting` appears in the dashboard list; confirm against a live `/metrics` (M) |
| **SGLang** | Apache-2.0 | v1.0.0 (2026-12-04) | `/metrics` with `--enable-metrics` (default port 30000) | `sglang:time_to_first_token_seconds`, `sglang:e2e_request_latency_seconds`, `sglang:request_time_per_output_token_seconds`, `sglang:inter_token_latency_seconds`, `sglang:prompt_tokens_total`, `sglang:generation_tokens_total`, `sglang:token_usage`, `sglang:cache_hit_rate`, `sglang:num_running_reqs`, `sglang:num_queue_reqs`, `sglang:num_used_tokens`, `sglang:gen_throughput`. MFU (`--enable-mfu-metrics`): `sglang:estimated_flops_per_gpu_total`, … | H (docs.sglang.io) |
| **llama.cpp `llama-server`** | MIT | Build tags `bNNNNN` (b13329 on 2026-12-15); `releases/latest` points to v1.1.1 | `/metrics` only with `--metrics` (`LLAMA_ARG_ENDPOINT_METRICS`); `/slots` on by default | `llamacpp:prompt_tokens_total`, `llamacpp:prompt_seconds_total`, `llamacpp:prompt_tokens_seconds`, `llamacpp:tokens_predicted_total`, `llamacpp:tokens_predicted_seconds_total`, `llamacpp:predicted_tokens_seconds`, `llamacpp:requests_processing`, `llamacpp:requests_deferred`, `llamacpp:n_tokens_max`, `llamacpp:n_decode_total`, `llamacpp:n_busy_slots_per_decode`, `llamacpp:spec_decode_*`. **No TTFT histogram.** Note: the **default port is now 9931** (README), not 8080 | H (server README on `master`) |
| **Ollama** | MIT | v0.40.23 (2026-12-14) | **None.** `server/routes.go` on `main` registers no `/metrics` route. PR #18508 ("serve Prometheus metrics at /metrics when OLLAMA_METRICS is set", opened 2026-09-17) is **still open** | Per-response timing fields only (`total_duration`, `load_duration`, `prompt_eval_count`, `prompt_eval_duration`, `eval_count`, `eval_duration` in `/api/generate` and `/api/chat`); `/api/ps` lists loaded models and VRAM | H (source), M (field names: standard API fields, not re-read in full) |
| **TGI** | Apache-2.0 | v3.3.7 (2025-12-19) | `/metrics` (`tgi_*`) | n/a | **Archived 2026-03-21, maintenance mode.** Upstream recommends vLLM, SGLang, llama.cpp, or MLX. **Exclude from scope** | H |

**LiteLLM** (if used as a gateway) also exposes Prometheus metrics via `callbacks: ["prometheus"]`. Examples: `litellm_request_total_latency_metric`, `litellm_llm_api_time_to_first_token_metric`, `litellm_input_tokens_metric`, `litellm_output_tokens_metric`, `litellm_spend_metric`. The docs label only the managed-batch metrics as "Enterprise only". See `api-gateways.md`. (M)

**Observations:**
- vLLM and SGLang are close to the target model: full TTFT, ITL, and E2E histograms. The GenAI semconv `gen_ai.server.*` metrics mirror them conceptually but not in name.
- llama.cpp gives throughput gauges and counters but no latency distributions.
- Ollama gives nothing scrapeable. A local server that standardizes on Ollama **needs** an external measurement (synthetic probes, or a metrics-emitting proxy in front of it).

---

## 3. OpenTelemetry GenAI semantic conventions: status

- The GenAI conventions **moved out of** `open-telemetry/semantic-conventions` into **`open-telemetry/semantic-conventions-genai`**. The old opentelemetry.io page now says "no longer maintained in this repository". The new repo had no tagged release and a "TODO" schema URL on 2026-12-15. (H)
- In `docs/gen-ai/gen-ai-metrics.md`, the whole document is marked **Development**. Metrics:
  - `gen_ai.client.operation.duration`: Histogram, s, Development
  - `gen_ai.server.request.duration`: Histogram, s, Development
  - `gen_ai.server.time_per_output_token`: Histogram, s, Development
  - `gen_ai.server.time_to_first_token`: Histogram, s, Development
  - The same page references other metric families with stability not read: `gen_ai.client.inference.usage.*` counters, `gen_ai.client.inference.operation.*` histograms, and agent metrics `gen_ai.invoke_agent.{duration,inference_calls,tool_calls}`. This partly supersedes the older `gen_ai.client.token.usage`; treat the exact current name as **M**. (H for the four listed; M for the rest.)
- Shared attributes such as `server.address`, `server.port`, and `error.type` are Stable. The `gen_ai.*` attributes are not. (H)
- **Implication:** do not build the project's data model on `gen_ai.*` names as if they were a stable contract. Emit them as an **optional OTLP export** with a version pin. Keep the project's own Prometheus names stable and document the mapping.

---

## 4. Community Grafana dashboards

| Dashboard | ID / URL | Notes | Conf. |
|---|---|---|---|
| NVIDIA DCGM Exporter Dashboard | 12239, <https://grafana.com/grafana/dashboards/12239-nvidia-dcgm-exporter-dashboard/> | Existence and name confirmed. Revision date not shown on the page. Likely uses pre-4.9 metric names (see §1.1); **verify before use** | H (exists), L (compatibility) |
| vLLM (upstream JSON, not a grafana.com ID) | `vllm-project/vllm` → `examples/observability/dashboards/` (Grafana JSON and Perses YAML) | The project's own dashboards; versioned with the code. **Preferred** | H |
| vLLM | 23991, <https://grafana.com/grafana/dashboards/23991-vllm/> | "Monitoring vLLM Inference Server" | M (search result) |
| vLLM Dashboard | 25043, <https://grafana.com/grafana/dashboards/25043-vllm-dashboard/> | Links to JSON in `vllm-project/production-stack` | M |
| vLLM Metrics | 25263, <https://grafana.com/grafana/dashboards/25263-vllm-metrics/> | Used in the AWS EKS AI/ML user guide | M |
| vLLM Monitoring - V1 | 24755, <https://grafana.com/grafana/dashboards/24755> | Korean-language | M |
| Node Exporter Full | 1860 | Widely used. **Unverified** today (not fetched) | L |

---

## 5. Architecture options

| Option | Description | Pros | Cons |
|---|---|---|---|
| A. Native runtime metrics only | Prometheus scrapes vLLM/SGLang/llama.cpp `/metrics` | Zero code; authoritative server-side latency | No host or GPU view; no Ollama; no cross-runtime normalization; no client-perceived latency |
| B. Exporters only | node_exporter + DCGM / AMD exporter + smartctl_exporter (+ process-exporter, cAdvisor) | Mature, maintained, standard dashboards | No token or latency semantics; no per-model attribution |
| C. OTel-first | OTel Collector (or Alloy) with `prometheus`, `hostmetrics`, and OTLP receivers; GenAI semconv | Traces and future-proofing; one agent | GenAI semconv still Development; more moving parts; most local runtimes emit Prometheus, not OTLP |
| D. Custom Python agent only | psutil + NVML + amdsmi + HTTP probes, all in-house | Full control | Reimplements maintained exporters badly; high maintenance; security surface |
| **E. Combination (recommended)** | A + B as the baseline, plus a **thin custom agent** for the gaps, all scraped by Prometheus; Grafana and Alertmanager on top; OTel optional | Reuses maintained components; the custom code stays small and focused | Several daemons to deploy (mitigated by the installer and systemd units) |

### 5.1 Recommendation

Adopt **Option E**.

**Baseline (reuse, do not rewrite):**

1. **Prometheus** (Apache-2.0) as the TSDB, with **Alertmanager** for alerts and **Grafana OSS** (AGPL-3.0, unmodified, separate process) for dashboards. **VictoriaMetrics** single-node is a documented drop-in alternative for long retention or low RAM.
2. **node_exporter** with the default collectors. Keep `pressure` (PSI), `hwmon`, `nvme`, and `textfile` enabled. Add `systemd` (disabled by default) to watch runtime units.
3. GPU exporter by vendor:
   - **DCGM Exporter** on NVIDIA. Pin ≥4.10 and ship dashboards and rules for the new names.
   - **AMD Device Metrics Exporter** on AMD Instinct.
   - Intel XPU Manager's exporter on Intel data center GPUs.
   - For consumer GPUs without an official exporter, the custom agent falls back to NVML or amdsmi directly. This is the only case where it touches GPU telemetry.
4. **smartctl_exporter** for NVMe health.
5. Scrape native runtime `/metrics`. Enable `--enable-metrics` on SGLang and `--metrics` on llama.cpp.
6. Logs: journald by default. Loki + Alloy is the optional profile. **Never Grafana Agent** (EOL).
7. Optional: **process-exporter** for per-process host attribution (accept its low maintenance), or have the agent provide it (see below).

**What the custom agent (`local-ai-infra agent`, Python) should do:**

- **Synthetic client-side probes.** Periodically send a fixed, small, deterministic prompt (seeded, `temperature=0`, fixed `max_tokens`) over the runtime's OpenAI-compatible streaming API. Measure **TTFT, inter-token latency, output tokens/s, E2E latency, and success/error class** as the client experiences them.
  - Expose them as Prometheus histograms, with runtime-neutral names and labels `runtime`, `model`, `endpoint`.
  - This is the **only** way to get comparable latency for Ollama (no `/metrics`) and llama.cpp (no TTFT histogram). It is also an end-to-end availability SLI through the gateway and TLS.
- **Per-model resource attribution.** Join three sources:
  - (a) the model inventory, from each runtime's `/v1/models` and Ollama's `/api/ps` (loaded models, VRAM)
  - (b) process to GPU mapping (NVML `nvmlDeviceGetComputeRunningProcesses` / amdsmi process info → PID → systemd unit or container)
  - (c) per-PID CPU, RSS, and IO from psutil

  Emit `model`-labeled VRAM, host memory, and GPU-utilization share. No exporter does this join: DCGM's per-process view needs job-stats or Kubernetes pod mapping, and node_exporter is host-level.
- **Runtime normalization layer.** Optionally publish **recording rules** (not re-exported metrics) that map `vllm:*`, `sglang:*`, and `llamacpp:*` onto a common set (`lai_tokens_generated_total`, `lai_ttft_seconds`, …) so dashboards work across runtimes. Prefer recording rules over re-scraping and re-emitting.
- **Inventory and info metrics.** Runtime version, model name and revision (HF commit SHA), quantization, context length, driver/CUDA/ROCm versions, as `*_info` gauges.
- **Health and readiness checks** for the CLI (`local-ai-infra status`): aggregate exporter `up`, runtime health endpoints, and probe results.
- **Optional OTLP export** of probe spans and metrics using GenAI semconv names, pinned to a specific semconv version and marked experimental.
- **Delivery:** either an HTTP `/metrics` endpoint (`prometheus-client`, Apache-2.0 AND BSD-2-Clause, v0.26.0) or node_exporter's `textfile` collector for low-frequency inventory data.

**What the custom agent must NOT reimplement:**

- Host metrics (CPU, mem, disk, net, PSI, hwmon, NVMe): node_exporter and smartctl_exporter. psutil is used **only** for the per-PID join, not to re-export host totals.
- GPU telemetry on supported hardware: DCGM Exporter, AMD Device Metrics Exporter, XPU Manager.
  - When the agent must read GPUs directly, use the vendor bindings and never parse `nvidia-smi` or `rocm-smi` text: **nvidia-ml-py** (import name `pynvml`; *not* the deprecated `pynvml` PyPI project) and **amdsmi** (AMD's Python library).
- Server-side latency histograms that vLLM and SGLang already emit.
- A TSDB, alert routing, or dashboards.
- Log shipping.
- Container metrics (cAdvisor).

### 5.2 Baseline alert rules to ship (initial set)

- Runtime `up == 0`
- Probe error ratio above a threshold
- Probe TTFT p95 above an SLO
- `vllm:kv_cache_usage_perc` > 0.95 sustained
- `vllm:num_requests_waiting` (verify name) growing
- GPU temperature or XID errors (DCGM new names)
- FB used ratio > 0.97
- `node_pressure_memory_waiting_seconds_total` rate high (verify exact PSI metric name against node_exporter output)
- NVMe `smartctl` critical warning
- Filesystem holding the model cache > 90%

---

## 6. Open questions and unverified items

- Grafana v13.4.0 release date: not captured. Netdata NCUL1 exact terms were not read from the primary text.
- Exact `node_pressure_*` metric names and the vLLM `num_requests_waiting` gauge need confirming against live output during Phase 2.
- An Intel consumer GPU (Arc/iGPU) Prometheus exporter from Intel: none found (**unverified**).
- Whether dashboard 12239 has been updated for DCGM 4.9 names: **unverified**.
- llama.cpp versioning: `releases/latest` resolves to `v1.1.1` while the feed shows `b13329` build tags. Clarify the scheme in Phase 2.

---

## Sources

All accessed 2026-12-15.

| Org | Title | URL | Type | Date |
|---|---|---|---|---|
| Prometheus | prometheus releases feed | https://github.com/prometheus/prometheus/releases | GitHub releases | 2026-12-10 |
| Prometheus | alertmanager releases | https://github.com/prometheus/alertmanager/releases | GitHub releases | 2026-11-24 |
| Prometheus | node_exporter README (collectors) | https://github.com/prometheus/node_exporter/blob/master/README.md | Repo docs | n/a |
| Prometheus | node_exporter releases | https://github.com/prometheus/node_exporter/releases | GitHub releases | 2026-11-19 |
| Grafana Labs | grafana repo (license, latest tag) | https://github.com/grafana/grafana | Repo | n/a |
| Grafana Labs | Loki migrate to Alloy | https://grafana.com/docs/loki/latest/setup/migrate/migrate-to-alloy/ | Official docs | n/a |
| Grafana Labs | grafana/alloy releases | https://github.com/grafana/alloy/releases | GitHub releases | 2026-12-14 |
| Grafana Labs | grafana/agent (redirects to grafana-cold-storage/agent) | https://github.com/grafana/agent | Repo | n/a |
| Grafana Labs | Dashboard 12239 NVIDIA DCGM Exporter | https://grafana.com/grafana/dashboards/12239-nvidia-dcgm-exporter-dashboard/ | Dashboard listing | n/a |
| Grafana Labs | vLLM dashboards 23991 / 25043 / 25263 / 24755 | https://grafana.com/grafana/dashboards/23991-vllm/ (and the others listed in §4) | Dashboard listings (via search) | n/a |
| ncabatoff | process-exporter | https://github.com/ncabatoff/process-exporter | Repo | 2025-04-21 |
| Google | cAdvisor LICENSE, releases | https://github.com/google/cadvisor | Repo | 2026-11-18 |
| NVIDIA | dcgm-exporter releases (4.9.0 / 4.10.0 notes) | https://github.com/NVIDIA/dcgm-exporter/releases | GitHub releases | 2026-11-06 / 2026-11-30 |
| NVIDIA | dcgm-exporter default-counters.csv | https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv | Repo file | n/a |
| AMD | ROCm/device-metrics-exporter README | https://github.com/ROCm/device-metrics-exporter | Repo | 2026-11-20 |
| Intel | intel/xpumanager README | https://github.com/intel/xpumanager | Repo | 2026-11-23 |
| Netdata | netdata repo / LICENSE | https://github.com/netdata/netdata | Repo | 2026-11-19 |
| Wikipedia | Netdata (license field: GPLv3+ agent, NCUL1 UI) | https://en.wikipedia.org/wiki/Netdata | Secondary | n/a |
| AboutCode | ScanCode LicenseDB: netdata-ncul1 | https://scancode-licensedb.aboutcode.org/netdata-ncul1.html | License DB | n/a |
| N. Hennion | glances | https://github.com/nicolargo/glances | Repo | 2026-12-05 |
| OpenTelemetry | opentelemetry-collector releases | https://github.com/open-telemetry/opentelemetry-collector/releases | GitHub releases | 2026-12-09 |
| OpenTelemetry | GenAI metrics (moved notice) | https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-metrics/ | Official docs | n/a |
| OpenTelemetry | semantic-conventions-genai: gen-ai-metrics.md | https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-metrics.md | Spec | n/a |
| OpenTelemetry | semantic-conventions releases | https://github.com/open-telemetry/semantic-conventions/releases | GitHub releases | 2026-12-14 |
| VictoriaMetrics | VictoriaMetrics releases | https://github.com/VictoriaMetrics/VictoriaMetrics/releases | GitHub releases | 2026-12-07 |
| InfluxData | telegraf releases | https://github.com/influxdata/telegraf/releases | GitHub releases | 2026-12-14 |
| InfluxData | influxdb README (InfluxDB 3 Core, license) | https://github.com/influxdata/influxdb | Repo | n/a |
| InfluxData | InfluxDB 3 Core docs | https://docs.influxdata.com/influxdb3/core/ | Official docs | n/a |
| Grafana Labs | loki releases | https://github.com/grafana/loki/releases | GitHub releases | 2026-12-14 |
| Prometheus Community | smartctl_exporter | https://github.com/prometheus-community/smartctl_exporter | Repo | 2026-10-07 |
| Linux kernel | PSI documentation | https://www.kernel.org/doc/html/latest/accounting/psi.html | Official docs | n/a |
| vLLM | Metrics design doc (latest) | https://docs.vllm.ai/en/latest/design/metrics.html | Official docs | n/a |
| vLLM | examples/observability/dashboards | https://github.com/vllm-project/vllm/tree/main/examples/observability/dashboards | Repo | n/a |
| SGLang | Production metrics | https://docs.sglang.io/references/production_metrics.html | Official docs | n/a |
| ggml-org | llama.cpp tools/server/README.md | https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md | Repo docs | n/a |
| Ollama | server/routes.go (main) | https://github.com/ollama/ollama/blob/main/server/routes.go | Source | n/a |
| Ollama | PR #18508 metrics endpoint | https://github.com/ollama/ollama/pull/18508 | GitHub PR (open) | 2026-09-17 |
| Hugging Face | text-generation-inference (archived notice) | https://github.com/huggingface/text-generation-inference | Repo | 2026-03-21 |
| BerriAI | LiteLLM Prometheus docs | https://docs.litellm.ai/docs/proxy/prometheus | Official docs | n/a |
| PyPI | prometheus-client 0.26.0 | https://pypi.org/project/prometheus-client/ | Package index | 2026-07-24 |
