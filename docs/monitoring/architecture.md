# Monitoring architecture

**Status:** implemented. **Facts verified:** 2026-12-15. **Decision:** D-04 in
[`docs/research/README.md`](../research/README.md), research in
[`observability.md`](../research/observability.md) and
[`runtimes.md` §17](../research/runtimes.md).

The monitoring of a local-ai host combines **maintained upstream components** (Prometheus,
Alertmanager, Grafana OSS, node_exporter, the vendor GPU exporter, smartctl_exporter, Loki,
Grafana Alloy, runtime-native `/metrics`) with a **thin Python agent** that only does what no
exporter does: synthetic streaming probes, per-model resource attribution, and model inventory.
Everything listens on `127.0.0.1`.

## 1. Components

```mermaid
flowchart LR
  subgraph host["Inference host (all listeners on 127.0.0.1)"]
    direction LR
    subgraph runtimes["Inference runtimes"]
      LLAMA["llama-server :9931<br/>/metrics needs --metrics"]
      VLLM["vLLM :8000<br/>/metrics"]
      OLLAMA["Ollama :11434<br/>no /metrics"]
    end
    NODE["node_exporter :9100<br/>CPU, RAM, PSI, disk, net"]
    GPUX["DCGM exporter :9400 (NVIDIA)<br/>AMD exporter :5000"]
    SMART["smartctl_exporter :9633"]
    AGENT["local-ai agent :9464<br/>probes, attribution, inventory"]
    PROM["Prometheus :9090<br/>TSDB + recording/alert rules"]
    AM["Alertmanager :9093"]
    JOURNAL[("journald<br/>local-ai-* units, kernel")]
    FILES[("/var/log/local-ai/*.log")]
    ALLOY["Grafana Alloy :12345"]
    LOKI["Loki :3100"]
    GRAFANA["Grafana :3000"]
  end
  AGENT -- "streaming /v1/chat/completions" --> LLAMA & VLLM & OLLAMA
  PROM -- scrape --> NODE & GPUX & SMART & AGENT & LLAMA & VLLM
  PROM -- alerts --> AM
  JOURNAL --> ALLOY
  FILES --> ALLOY
  ALLOY -- push --> LOKI
  GRAFANA -- PromQL --> PROM
  GRAFANA -- LogQL --> LOKI
  OPERATOR(["operator: ssh tunnel<br/>or local browser"]) --> GRAFANA
```

### 1.1 Reused versus developed

| Need | Component | Reused or developed | Why |
|---|---|---|---|
| Time series, rules | Prometheus 3.17.0 | Reused | De facto standard; every runtime speaks its format |
| Alert routing | Alertmanager 0.35.1 | Reused | Dedupe, silencing, receivers |
| Dashboards | Grafana OSS 13.4.0 (unmodified) | Reused | AGPL obligations only apply to modified, network-served copies |
| Host CPU/RAM/PSI/disk/net/fs | node_exporter 1.13.1 | Reused | `pressure` collector on by default; psutil is NOT used to re-export host totals |
| NVIDIA GPU | DCGM exporter 4.10.0 (container) | Reused | DCGM-backed, new >= 4.9 metric names |
| AMD GPU | AMD Device Metrics Exporter v1.5.4 (container) | Reused | Instinct focus; consumer Radeon unverified |
| Drive health | smartctl_exporter 0.15.0 | Reused | NVMe wear/temperature matter for model stores |
| Log store | Loki 3.7.11 | Reused | Label-indexed, single binary, filesystem storage |
| Log shipping | Grafana Alloy 1.23.0 | Reused | Replaces Promtail (see §4) |
| Client-perceived TTFT/ITL/tokens/s | `local-ai` agent | **Developed** | Only source for Ollama; llama.cpp has no TTFT histogram |
| Per-model RAM/VRAM attribution | `local-ai` agent | **Developed** | Needs a join of process table, NVML/amdsmi PIDs and model names: no exporter does it |
| Model inventory (`*_info`) | `local-ai` agent | **Developed** | Configured and loaded models per runtime |
| Cross-runtime names | recording rules + `monitoring/normalize.py` | **Developed** | `vllm:*`, `sglang:*`, `llamacpp:*`, `ovms_*` -> `local_ai_runtime_*` |
| Live CLI views | `local-ai monitoring resources/gpu/network/storage` | **Developed** | Operator view without a running stack (psutil, /proc, NVML/amdsmi) |

### 1.2 Ports, units and install method

| Component | Port | Readiness | systemd unit | Install method |
|---|---|---|---|---|
| node_exporter | 9100 | `/metrics` | `local-ai-node-exporter` | release tarball + SHA-256 |
| smartctl_exporter | 9633 | `/metrics` | `local-ai-smartctl-exporter` | release tarball (needs `smartctl`) |
| DCGM exporter | 9400 | `/metrics` | `local-ai-dcgm-exporter` | container pinned by digest (podman with CDI, or docker + NVIDIA Container Toolkit) |
| AMD Device Metrics Exporter | 5000 | `/metrics` | `local-ai-amd-metrics-exporter` | container pinned by digest |
| local-ai agent | 9464 | `/healthz`, `/metrics` | `local-ai-agent` | part of local-ai-infra |
| Prometheus | 9090 | `/-/ready` | `local-ai-prometheus` | release tarball |
| Alertmanager | 9093 (cluster port disabled) | `/-/ready` | `local-ai-alertmanager` | release tarball |
| Loki | 3100 (gRPC 9096) | `/ready` | `local-ai-loki` | release zip |
| Alloy | 12345 | `/-/ready` | `local-ai-alloy` | release zip |
| Grafana | 3000 | `/api/health` | `local-ai-grafana` | official tarball (see below) |
| vLLM / llama.cpp / SGLang | 8000 / 9931 / 30000 | `/metrics` | runtime units | runtime module |

Versions, URLs and checksums are pinned in
[`config/monitoring-versions.toml`](../../config/monitoring-versions.toml), each value taken
from the upstream checksum file (`sha256sums.txt`, `SHA256SUMS`, Grafana's `.sha256`) or the
registry manifest digest on 2026-12-15. Binaries go to `/opt/local-ai/<component>/<version>`
with a `current` symlink; configuration to `/etc/local-ai/monitoring/`; state to
`/var/lib/local-ai/<component>` (systemd `StateDirectory=`).

**Grafana method.** The official standalone tarball was chosen over the distribution or
grafana.com package repository: one method on every supported distribution (D-07), no third-party
repository or signing key to add, and the same pinned-checksum, rollback and `current`-symlink
path as the other components. The cost is that security updates are explicit (bump the pin).

**DCGM exporter.** It needs DCGM; the official container bundles it, so a host without a
container engine (or without the NVIDIA CDI spec / Container Toolkit) skips it with an explicit
reason. GPU metrics then remain available to operators through `local-ai monitoring gpu` and the
agent's per-process VRAM attribution (NVML).

## 2. Installation

`local-ai monitoring install [--components a,b] [--allow-unverified-download] [--dry-run]`, and
the global installer through the stable API:

```python
from local_ai_infra.monitoring.stack import (
    plan_monitoring_stack, install_monitoring_stack, verify_monitoring_stack,
)
plan = plan_monitoring_stack(ctx, inventory_dict)      # list[PlannedComponent]
with ctx.transaction("install") as tx:
    install_monitoring_stack(ctx, tx, plan)            # every change through tx
checks = verify_monitoring_stack(ctx, plan)            # list[CheckResult]
```

* **Plan** from `settings.monitoring` (`stack`, `logs`, `node_exporter`, `gpu_exporter`,
  `smartctl_exporter`) and the hardware inventory: NVIDIA -> DCGM exporter, AMD -> AMD exporter,
  Intel or no GPU -> skipped with the reason. `stack: exporters-only` skips Prometheus,
  Alertmanager, Grafana, Loki and Alloy; `logs: journald-only` skips Loki and Alloy.
* **Install** order: checksum policy (an archive without a pinned SHA-256 is refused before any
  change unless `--allow-unverified-download`), verified downloads into
  `/var/cache/local-ai/downloads`, system user `local-ai-mon`, extraction (staging directory +
  atomic rename, tar `data` filter, zip traversal check), configuration files and units through
  `tx.write_file`, `systemctl enable --now` with undo. Re-running is idempotent: verified cache
  reused, unchanged files skipped, units restarted only when one of their files changed.
* **Verify**: HTTP readiness of every selected component, then the health of every active
  Prometheus target (`/api/v1/targets`).
* **Rollback**: on failure or SIGINT/SIGTERM the transaction removes extracted trees, restores the
  previous `current` symlink, restores or removes files and disables units it enabled.

The Prometheus configuration is rendered from `monitoring/prometheus/prometheus.yml`: jobs of
components that are not installed and of runtimes that are not enabled are dropped (no false
`TargetDown` alerts), runtime ports come from `/etc/local-ai/config.yaml`.

## 3. Metric catalog

### 3.1 Agent (`local-ai monitoring agent`, port 9464)

Labels `runtime`, `model`, `endpoint` unless stated.

| Metric | Type | Unit | Meaning |
|---|---|---|---|
| `local_ai_probe_ttft_seconds` | histogram | s | Request start -> first streamed chunk with text |
| `local_ai_probe_inter_token_latency_seconds` | histogram | s | Gap between consecutive text chunks |
| `local_ai_probe_e2e_seconds` | histogram | s | Whole streamed request |
| `local_ai_probe_tokens_per_second` | gauge | tokens/s | Decode rate of the last probe: `(completion_tokens - 1) / (t_last - t_first)` |
| `local_ai_probe_completion_tokens` | gauge | tokens | Tokens generated by the last probe (from `usage` when reported) |
| `local_ai_probe_requests_total` | counter | probes | Probes run |
| `local_ai_probe_errors_total{error}` | counter | probes | Failures by class: `connect`, `timeout`, `transport`, `http_4xx`, `http_5xx`, `protocol`, `stream_error`, `empty_response` |
| `local_ai_probe_success` | gauge | 0/1 | Last probe outcome |
| `local_ai_probe_last_run_timestamp_seconds` | gauge | s | UNIX time of the last probe |
| `local_ai_model_info{model,runtime,endpoint,source,quantization,context_length}` | gauge | 1 | Configured (`settings.models.selected`) or discovered loaded models |
| `local_ai_runtime_process_resident_bytes{runtime,model,pid,process}` | gauge | bytes | RSS of runtime processes (psutil) |
| `local_ai_runtime_process_cpu_percent{runtime,model,pid,process}` | gauge | % of one core | CPU since the previous scrape |
| `local_ai_runtime_gpu_memory_bytes{runtime,model,pid,process}` | gauge | bytes | GPU memory per process (NVML running processes / amdsmi process list) |
| `local_ai_runtime_gpu_attribution_available` | gauge | 0/1 | 0 when no vendor binding is available |
| `local_ai_agent_info{version}` | gauge | 1 | Build information |
| `local_ai_tls_cert_not_after_seconds{site,domain,issuer}` | gauge | s (UNIX time) | Expiry of the certificate Caddy serves on each site (console, API front) |
| `local_ai_tls_cert_check_success{site,domain}` | gauge | 0/1 | 0 when the last check could not read the served certificate |
| `local_ai_tls_cert_check_timestamp_seconds{site,domain}` | gauge | s | UNIX time of the last check |
| `local_ai_tls_cert_status{site,domain}` | gauge | 0-3 | 0 OK, 1 WARNING, 2 CRITICAL, 3 UNKNOWN |
| `local_ai_tls_cert_renewal_overdue{site,domain}` | gauge | 0/1 | Caddy should already have renewed |

The TLS series come from `/var/lib/local-ai-cert/status.json`. `local-ai-cert-check.timer`
writes that file twice a day, and again after every console renewal. The agent reads it
at scrape time, like a textfile collector, so a scrape never performs a TLS handshake.

Probe targets: models configured for each enabled runtime; when none is configured, the models
currently **loaded** (vLLM `/v1/models`, Ollama `/api/ps`, llama.cpp router entries whose status is
`loaded`), re-discovered every cycle. Unloaded models are never probed (a probe would load them).
The probe uses a fixed prompt, `temperature=0`, `seed=0`, `max_tokens=settings.monitoring.probe_max_tokens`
and `stream_options.include_usage` (retried without it when a server rejects the field). The
optional bearer token comes from `--token-file`, the systemd credential `probe-token`, or
`/etc/local-ai/tokens/monitoring.token`; it is only placed in the `Authorization` header.

### 3.2 Normalized runtime metrics (recording rules)

| Normalized name | vLLM | SGLang | llama.cpp | OVMS |
|---|---|---|---|---|
| `local_ai_runtime_requests_running` | `vllm:num_requests_running` | `sglang:num_running_reqs` | `llamacpp:requests_processing` | `ovms_llm_scheduled_requests` (M) |
| `local_ai_runtime_requests_waiting` | `vllm:num_requests_waiting` (M) | `sglang:num_queue_reqs` | `llamacpp:requests_deferred` | `ovms_infer_req_queue_size` |
| `local_ai_runtime_kv_cache_usage_ratio` | `vllm:kv_cache_usage_perc` | `sglang:token_usage` | (JSON `/slots` only) | `ovms_kv_cache_utilization_percent / 100` |
| `local_ai_runtime_prompt_tokens:rate5m` | `vllm:prompt_tokens_total` | `sglang:prompt_tokens_total` | `llamacpp:prompt_tokens_total` | - |
| `local_ai_runtime_generation_tokens:rate5m` | `vllm:generation_tokens_total` | `sglang:generation_tokens_total` | `llamacpp:tokens_predicted_total` | - |
| `local_ai_runtime_generation_tokens_per_second` | - | `sglang:gen_throughput` | `llamacpp:predicted_tokens_seconds` | - |
| `local_ai_runtime_ttft_seconds:p95` | `vllm:time_to_first_token_seconds` | `sglang:time_to_first_token_seconds` | **none upstream: use probes** | `ovms_llm_ttft_milliseconds / 1000` |
| `local_ai_runtime_inter_token_latency_seconds:p95` | `vllm:inter_token_latency_seconds` | `sglang:inter_token_latency_seconds` | - | `ovms_llm_tpot_milliseconds / 1000` |
| `local_ai_runtime_e2e_request_latency_seconds:p95` | `vllm:e2e_request_latency_seconds` | `sglang:e2e_request_latency_seconds` | - | - |

(M) = medium confidence in the research; confirm against a live `/metrics`. The same mapping is
implemented in `src/local_ai_infra/monitoring/normalize.py` for `local-ai monitoring scrape`; a
unit test keeps the Python table and the recording rules in sync. Recording rules are preferred
to re-exporting: no duplicate series, no extra hop.

### 3.3 Exporter metrics used by dashboards and alerts

| Source | Metrics |
|---|---|
| node_exporter | `node_cpu_seconds_total`, `node_load{1,5,15}`, `node_memory_{MemTotal,MemAvailable,SwapTotal,SwapFree}_bytes`, `node_pressure_{cpu,memory,io}_waiting_seconds_total` (PSI some), `node_pressure_{memory,io}_stalled_seconds_total` (PSI full), `node_vmstat_oom_kill`, `node_disk_{read,written}_bytes_total`, `node_disk_{reads,writes}_completed_total`, `node_filesystem_{avail,size}_bytes`, `node_network_{receive,transmit}_{bytes,errs,drop}_total` |
| DCGM exporter >= 4.9 | `DCGM_FI_DEV_GPU_UTIL_RATIO` (0-1), `DCGM_FI_DEV_FB_USED_BYTES`, `DCGM_FI_DEV_FB_CAPACITY_BYTES`, `DCGM_FI_DEV_GPU_TEMP_CELSIUS`, `DCGM_FI_DEV_MEMORY_TEMP_CELSIUS`, `DCGM_FI_DEV_BOARD_POWER_WATTS`, `DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL`, `DCGM_FI_DEV_XID_ERROR`, `DCGM_FI_PROF_TENSOR_UTIL_RATIO` |
| smartctl_exporter | `smartctl_device_critical_warning` |

The pre-4.9 DCGM names (`DCGM_FI_DEV_GPU_UTIL`, `DCGM_FI_DEV_FB_USED`, ...) are not used anywhere;
a unit test rejects them. Community dashboard 12239 still uses them (observability.md §1.1).

## 4. Logs pipeline

```mermaid
flowchart LR
  J[("journald")] -->|"local-ai-* units + kernel"| A["Alloy<br/>loki.source.journal"]
  F[("/var/log/local-ai/*.log<br/>install and operation logs")] --> A2["Alloy<br/>loki.source.file"]
  A --> P["loki.process<br/>event=oom / gpu_xid / gpu_error"]
  A2 --> P2["loki.process<br/>level from [FAIL]/[WARN]"]
  P --> L["Loki :3100<br/>filesystem, retention 744h"]
  P2 --> L
  L --> G["Grafana: local-ai logs dashboard"]
```

* **Alloy replaces Promtail.** Promtail is deprecated (LTS from 2025-02-13) and **EOL since
  2026-03-02** (Loki docs v3.5.0, `docs/sources/send-data/promtail/_index.md`: migrate to Alloy).
  local-ai-infra never installs Promtail. An operator who already runs Promtail can keep it by
  pointing it at `http://127.0.0.1:3100/loki/api/v1/push` with `logs: journald-only` (we only
  document this; it receives no security fixes).
* **Journal**: entries are kept only for units matching `local-ai-*` and for the kernel
  transport; labels `unit`, `host`, `level` (journal priority keyword), `transport`. Kernel lines
  are tagged `event="oom"` (OOM killer), `event="gpu_xid"` (`NVRM: Xid`) and `event="gpu_error"`
  (amdgpu resets, ring timeouts, page faults).
* **Files**: the operation logs written by `local-ai` (`/var/log/local-ai/*.log`, 0640 root) are
  read with `CAP_DAC_READ_SEARCH` (read-only bypass); `[FAIL]` lines get `level="err"`, `[WARN]`
  lines `level="warning"`.
* **Loki**: single binary, TSDB schema v13 on the filesystem under `/var/lib/local-ai/loki`,
  compactor retention (`settings.monitoring.loki_retention`, 744 h default), analytics off.
  `auth_enabled: false` is acceptable only because every Loki listener (HTTP, gRPC, memberlist)
  is bound to 127.0.0.1.

## 5. Alerts

| Alert | Expression (summary) | For | Severity |
|---|---|---|---|
| `LocalAITargetDown` | `up == 0` | 5m | critical |
| `LocalAIGpuMemoryHigh` | `DCGM_FI_DEV_FB_USED_BYTES / DCGM_FI_DEV_FB_CAPACITY_BYTES > 0.95` | 10m | warning |
| `LocalAIGpuTemperatureHigh` | `DCGM_FI_DEV_GPU_TEMP_CELSIUS > 85` | 5m | warning |
| `LocalAIGpuXidError` | `DCGM_FI_DEV_XID_ERROR > 0` | 0m | critical |
| `LocalAINodeMemoryPressure` | `rate(node_pressure_memory_waiting_seconds_total[5m]) > 0.10` | 10m | warning |
| `LocalAINodeIoPressure` | `rate(node_pressure_io_waiting_seconds_total[5m]) > 0.30` | 15m | warning |
| `LocalAIDiskFreeLow` | free < 10 % on a writable real filesystem | 15m | warning |
| `LocalAINvmeCriticalWarning` | `smartctl_device_critical_warning > 0` | 0m | critical |
| `LocalAIKvCacheSaturated` | `local_ai_runtime_kv_cache_usage_ratio > 0.95` | 10m | warning |
| `LocalAIProbeTtftHigh` | `local_ai_probe_ttft_seconds:p95_1h > 5` | 30m | warning |
| `LocalAIProbeErrors` | `local_ai_probe_error_ratio:1h > 0.2` | 15m | critical |
| `LocalAIProbeStale` | no probe for 30 min | 10m | warning |
| `TLSCertExpiringSoon` | `local_ai_tls_cert_not_after_seconds - time() < 14 * 86400` | 1h | warning |
| `TLSCertExpiringCritical` | `local_ai_tls_cert_not_after_seconds - time() < 7 * 86400` | 10m | critical |
| `TLSCertCheckFailed` | `local_ai_tls_cert_check_success == 0` or last check older than 26 h | 30m | warning |

The TLS thresholds are fixed values in the alert rules. The console derives its own
thresholds from each certificate's lifetime (docs/administration/web-console.md,
Certificates). Caddy renews when one third of the lifetime remains (certmagic, verified
2026-12-15). So when a 90-day Let's Encrypt certificate has 14 days left, renewal has
already failed for about 16 days. The overview dashboard has a "TLS certificates" row
with the remaining validity of each site.

Thresholds are starting points. The Alertmanager example routes to a no-op receiver; webhook and
email examples reference secret files (`*_file` keys), never inline secrets.

## 6. Dashboards

Provisioned from `/etc/local-ai/monitoring/grafana/dashboards` (folder `local-ai`), datasources
`local-ai-prometheus` and `local-ai-loki` (uids referenced by the dashboards):

* **local-ai: overview**: stat row (CPU, RAM, VRAM, GPU temperature, probe success, targets down);
  host CPU by mode, load, memory and swap, PSI (some/full), OOM kills and swap I/O; GPU
  utilization, VRAM, temperature, power (DCGM >= 4.9 names); per-process GPU and resident memory
  (agent); disk throughput, IOPS, filesystem use; network in/out and errors/drops per interface;
  runtime TTFT/ITL p95, tokens/s, queue, KV cache; probe TTFT/ITL p95, tokens/s, errors by class.
* **local-ai: logs**: error and kernel event rates, runtime/stack errors (priority err or worse),
  OOM kills, GPU Xid/amdgpu errors, operation logs with WARN/FAIL, and all `local-ai-*` unit logs.

## 7. Security

* Every listener is on 127.0.0.1; the agent refuses a non-loopback `--listen` unless
  `monitoring.allow_non_loopback: true`. Remote access: SSH tunnel (`ssh -L 3000:127.0.0.1:3000`).
* Units run as the system user `local-ai-mon` (or `DynamicUser=yes` for node_exporter) with
  `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, kernel/cgroup
  protections, `RestrictNamespaces`, `SystemCallFilter=@system-service`, an empty capability
  bounding set (except: Alloy `CAP_DAC_READ_SEARCH`; smartctl_exporter runs as root with only
  `CAP_SYS_RAWIO CAP_SYS_ADMIN CAP_DAC_OVERRIDE`), and `IPAddressDeny=any` + `IPAddressAllow=localhost`
  where the service never needs off-host traffic (not Alertmanager: receivers are remote).
  Container units (DCGM, AMD) are only lightly sandboxed: the engine itself needs privileges.
* Grafana: the admin password is generated (`secrets.token_urlsafe`) into
  `/etc/local-ai/tokens/grafana-admin` (0600, root), passed with `LoadCredential=` and
  `GF_SECURITY_ADMIN_PASSWORD__FILE`; it is never printed nor stored in `grafana.ini`. Sign-up,
  anonymous access, analytics and update checks are disabled.
* Downloads are verified against pinned SHA-256 values; images are pinned by digest.

## 8. Operator commands

| Command | Purpose |
|---|---|
| `local-ai monitoring status [--json]` | Reachability of every stack component, exporter and runtime (exit 14 when something is down) |
| `local-ai monitoring resources [--watch S] [--count N] [--json]` | CPU per core, load, PSI, RAM/swap, OOM kills, top processes |
| `local-ai monitoring gpu` | NVML/amdsmi devices (util, VRAM, temperature, power, ECC) and runtime processes with RSS/CPU/VRAM |
| `local-ai monitoring network` | Per-interface bytes/packets per second, errors, drops; TCP states, UDP sockets |
| `local-ai monitoring storage` | Disk read/write bytes/s, IOPS, await, utilization, I/O PSI, filesystem use (model store marked) |
| `local-ai monitoring probe --url URL --model M [--token-file F]` | One synthetic streaming probe |
| `local-ai monitoring scrape --url URL/metrics` | Scrape a runtime and show the normalized values |
| `local-ai monitoring agent [--listen 127.0.0.1:9464] [--once]` | Run the agent (systemd: `local-ai-agent.service`) |
| `local-ai monitoring install [--components ...]` | Install or update the stack (root) |

The live views sample twice (default 1 s apart) to compute rates; `--watch` refreshes in place on
a terminal (Rich Live) and prints successive tables otherwise. Await is approximated from
`/proc/diskstats` time fields like `iostat` (`(Δms_read + Δms_write) / Δios`).

## 9. Limits

* **Ollama has no `/metrics`** (upstream PR #18508 still open on 2026-12-15): only synthetic
  probes, model inventory (`/api/ps`) and process metrics apply.
* **llama.cpp** serves `/metrics` only with `--metrics` and has no TTFT histogram; KV-cache use is
  JSON-only (`/slots`). Use the probe TTFT.
* Probe inter-token latency is **per streamed chunk**; runtimes that pack several tokens per chunk
  inflate it. Tokens/s uses the server-reported `usage` when available, else the chunk count.
* SGLang and OVMS have no runtime settings yet: their jobs are dropped from the rendered
  Prometheus configuration; `local-ai monitoring scrape` still normalizes them.
* AMD: amdsmi field names follow 6.x/7.x and degrade to "unknown" when absent; the AMD Device
  Metrics Exporter targets Instinct GPUs (consumer Radeon unverified). Intel GPUs: no official
  exporter for consumer parts; the CLI has no Intel backend.
* Without `nvidia-ml-py` (`pip install 'local-ai-infra[nvidia]'`) or `amdsmi`, GPU views report
  "unavailable" with the reason; `nvidia-smi` text is never parsed.
* `promtool`, `amtool` and `alloy fmt` are not run by the unit tests (not installed in CI); the
  tests check YAML/JSON syntax, structure, names, loopback binding and hardening instead.
  Recommended once on a staging host: `promtool check config`, `promtool check rules`,
  `alloy fmt monitoring/alloy/config.alloy`.
* `vllm:num_requests_waiting` and OVMS `scheduled_requests` semantics are medium confidence.
