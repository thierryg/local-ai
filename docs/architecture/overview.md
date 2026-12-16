# Architecture overview

| | |
|---|---|
| Scope | Reference architecture of one local AI inference server managed by `local-ai` |
| Audience | SRE, platform, security and AI infrastructure engineers |
| Ground truth | The code in `src/local_ai_infra/`, `systemd/`, `monitoring/`, `config/`, `ansible/` (read on 2026-12-15) |
| Status vocabulary | [PROGRESS.md](../../PROGRESS.md): Researched → Designed → Implemented → Unit tested → Integration tested → Production validated |

Nothing on this page is operational unless the status table says so. As of 2026-12-15, no
component is above **Unit tested**: no real installation has been run on a host yet.

## 1. Documents in this section

| Page | Content |
|---|---|
| [overview.md](overview.md) (this page) | Layered reference architecture, reused versus developed components, decisions, status |
| [deployment.md](deployment.md) | Deployment view of one server: units, ports, bind addresses, accounts, directories |
| [software.md](software.md) | Hexagonal architecture of the Python tool, class diagram, transaction lifecycle |
| [observability.md](observability.md) | Metrics and log pipelines |
| [security.md](security.md) | Trust boundaries, tokens, TLS, model supply chain, CVE sources, login and model switch |
| [data-model.md](data-model.md) | Entity-relationship model of catalog, lock file, managed files, journal and settings |
| [web-chat.md](web-chat.md) | Web chat ("prompt web"): accounts, 2FA, SSO, three front ends, API gateway identity, IaC |
| [sequences.md](sequences.md) | Installation, catalog refresh, client onboarding, Ansible deployment; readiness and tuning flows |
| [../concepts/README.md](../concepts/README.md) | AI concepts reference guide (outside this section): models and LLMs, taxonomy, LLM anatomy, model parameters, training and fine-tuning, landscape, glossary |

## 2. Layered reference architecture

The server is a stack of layers. Each layer only depends on the layer under it. Monitoring
and security cut across all layers.

```mermaid
flowchart TB
    subgraph L6["Clients and agents"]
        C1["CLI agents: Claude Code, OpenCode, Codex, Aider, Qwen Code, Goose, Crush, Kilo"]
        C2["IDE and web clients: Continue, Cline, Zed, VS Code Copilot, Open WebUI, LibreChat"]
    end
    subgraph L5["Front: TLS and authentication"]
        F1["Caddy 2.11.9: TLS, HSTS, reverse proxy (local-ai-caddy.service)"]
        F2["Web console: FastAPI on 127.0.0.1:8090 (local-ai-web.service)"]
        F3["Authenticated API front behind Caddy on server.api_port 8443 (in progress)"]
    end
    subgraph L4["Inference runtimes (loopback only)"]
        R1["llama.cpp llama-server 1.1.1, router mode, 127.0.0.1:9931"]
        R2["vLLM 0.35.0 container, one unit per model, 127.0.0.1:8000"]
        R3["Ollama, operator-installed, at least 0.35.0, 127.0.0.1:11434"]
    end
    subgraph L3["GPU compute stacks"]
        G1["CUDA / NVIDIA Container Toolkit"]
        G2["ROCm Core SDK 10.2"]
        G3["Vulkan, SYCL / Level Zero"]
        G4["CPU: AVX2, AVX-512, AMX, NEON"]
    end
    subgraph L2["OS and drivers"]
        O1["GNU/Linux Tier 1 or 2, systemd PID 1, cgroup v2"]
        O2["Kernel GPU drivers: nvidia open modules, amdgpu, i915/xe"]
    end
    subgraph L1["Hardware"]
        H1["CPU, RAM, NVMe"]
        H2["GPU, NPU, TPU, LPU, DPU"]
    end
    X1[["Monitoring: exporters, agent, Prometheus, Loki, Grafana"]]
    X2[["Security: tokens, TLS, systemd sandboxing, D-09 model policy, SBOM and CVE scanning (in progress)"]]

    L6 --> L5 --> L4 --> L3 --> L2 --> L1
    X1 -.-> L1
    X1 -.-> L4
    X1 -.-> L5
    X2 -.-> L4
    X2 -.-> L5
    X2 -.-> L6
```

Notes on the layers:

- **Clients.** `local-ai clients` knows 21 clients (`local-ai clients list`). Support levels
  (Native / Via adapter / Experimental / Not supported) follow decision D-12; see
  [docs/clients/README.md](../clients/README.md).
- **Front.** Caddy publishes the web console (`/admin/*`), optionally Grafana (`/grafana/*`)
  and, when `web.api_upstream` is set in `/etc/local-ai/web.yaml`, an `/v1/*` route to a
  loopback upstream (`webadmin/caddy.py`). The authenticating API front of decision D-02
  (`src/local_ai_infra/apifront/`, port `server.api_port`, default 8443) is in progress and
  is not installed by `local-ai install` yet: see [security.md §3](security.md#3-authentication-and-tokens).
- **Runtimes.** Runtimes bind to `127.0.0.1` only. The installer refuses a runtime port
  that is bound to a non-loopback address (stage verify, exit 8).
- **GPU stacks and drivers.** These are operator prerequisites. The tool detects them and
  never installs them ([prerequisites](../installation/prerequisites.md)).

## 3. What runs where

```mermaid
flowchart LR
    subgraph Operator["Operator workstation or Ansible controller"]
        A1["ansible-playbook playbooks/*.yml"]
        A2["ssh + sudo"]
    end
    subgraph Server["Inference server"]
        T["local-ai CLI in /opt/local-ai/venv"]
        U["systemd units local-ai-*.service"]
        S["state: /etc/local-ai, /var/lib/local-ai"]
    end
    subgraph Dev["Developer workstation"]
        D1["local-ai clients configure"]
        D2["~/.local/bin/CLIENT-local wrapper"]
    end
    A1 -->|"roles call the CLI"| T
    A2 --> T
    T -->|"transactions"| U
    T --> S
    D1 --> D2
    D2 -->|"HTTPS + bearer token"| Server
```

Ansible orchestrates the CLI; it does not replace it (`ansible/playbooks/deploy.yml` runs
`local-ai install` through the `localai.infra.server` role).

### 3.1 Configuration store

The managed files `/etc/local-ai/{config,ai-policy,api-front}.yaml` are written only through
one workflow (`configstore.py`), shared by the admin console (AI pages), `local-ai config` and
the Ansible `config` role (`config apply --file` or `config record`): validate the whole
configuration → diff → transaction → restart affected units → health check and `/v1/models`
probe → automatic rollback. Every version is kept in `/var/lib/local-ai/config-history` with
actor, source and reason; `iac.yaml` marks keys owned by IaC (the console warns before editing
them). The API front hot-reloads `ai-policy.yaml` (generation presets, routing switches,
in-process quotas returning 429 with `Retry-After`) and applies it after routing and before the
upstream call. Operator guide: [ai-console.md](../administration/ai-console.md); coverage of
every parameter: [console-coverage.md](../administration/console-coverage.md).

### 3.2 Web chat

End users chat through `local-ai-chat.service` (login, 2FA, optional SSO, forward-auth) with
one of three front ends chosen at install time (built-in, Open WebUI, LibreChat), all reaching
models only through the API front with per-user identity. Full design:
[web-chat.md](web-chat.md).

### 3.3 Time

Time (`timesync/`): read-only detection of the time zone, the NTP client (chrony,
systemd-timesyncd, ntpd, OpenNTPD) and its sync state from timedatectl, chronyc and ntpq
output. `plan_time`/`apply_time` set the zone (timedatectl, `/etc/localtime` link as fallback)
and write NTP servers as client drop-ins inside the installer transaction. The console changes
them through the same privilege bridge as certificate renewal (validated request file, root
oneshot `local-ai-time-apply.service`). Both web UIs render timestamps in
`display_timezone(ctx)`. Operator guide: [time.md](../administration/time.md).

### 3.4 Model and component updates

`components/` is a registry of updatable components (installed models, llama.cpp, vLLM,
Ollama, chat front ends, monitoring stack, Caddy, the tool) with a common interface: current,
check, plan, apply and rollback. A daily read-only check (`local-ai-component-check.timer`)
queries the official sources (Hugging Face, Ollama registry, GitHub releases, OCI registries,
PyPI) and caches the results. An update writes a new pin with integrity data into
`config.yaml` (`components.pins`, `components.model_revisions`) through the configstore
safe-apply workflow (health checks, automatic rollback). The packaged version loaders overlay
these pins, so the installer and IaC reproduce the update. The console reaches root only
through `local-ai-component-update.service`, which re-checks the source and the reviewed
fingerprint. Operator guide: [component-updates.md](../administration/component-updates.md).

### 3.5 OS updates

`updates/` uses each distribution's native mechanism (unattended-upgrades, dnf-automatic,
dnf5 automatic, zypper patch; notify-only on Arch, detect-only elsewhere). The only scheduler
is `local-ai-update.timer`, which runs `local-ai updates run` as root. That run wraps the
native tool with:

- pre-checks and package snapshots;
- regression detection after the update;
- safe restarts of services that use replaced libraries (inference runtimes are only reported);
- a reboot decision guarded by in-flight inference requests;
- a JSON history, an e-mail report and a CVE re-scan.

Packages are never rolled back automatically. A regression raises an alert, a console banner
and documented recovery steps. The console (Operations → OS updates) acts only through
validated requests to root oneshot units, on packages from the root-owned pending list.
Operator guide: [updates.md](../administration/updates.md).

## 4. Reused versus developed

The project reuses mature components and only writes code where no component covers the
need (decision D-04 for monitoring, D-01 for runtimes, D-03 for gateways).

| Concern | Reused (pinned) | Developed here | Why |
|---|---|---|---|
| Inference | llama.cpp `llama-server`, vLLM image, Ollama | Install, hardened units, runtime profiles, health checks | Runtimes are mature; their secure deployment is not packaged (D-01, D-02) |
| TLS front | Caddy | Caddyfile rendering, TLS preflight, three certificate modes | Automatic ACME, internal CA |
| API gateway | None by default | — | Native OpenAI and Anthropic endpoints remove the main need (D-03) |
| Metrics | Prometheus, Alertmanager, node_exporter, smartctl_exporter, DCGM exporter, AMD exporter, Grafana | Metrics agent (synthetic TTFT / ITL / tokens/s probes, per-model attribution), rules, dashboards | No exporter measures inference latency or attributes GPU memory to models (D-04) |
| Logs | Grafana Alloy, Loki | Alloy pipeline configuration | Promtail is end of life since 2026-03-02 |
| Model catalog | Hugging Face API, Ollama registry | Catalog with provenance labels, refresh, D-09 download policy, `models.lock`, memory estimator | No existing tool combines pinning, hash verification and pickle refusal (D-08, D-09, D-10) |
| Host inventory | `/proc`, `/sys`, NVML, amdsmi, psutil | Probes, readiness verdict, recommendations | One read-only report across GPU vendors and accelerators |
| Tuning | tuned, sysctl, udev, systemd drop-ins | Optimization registry with risk levels, undo, drift status | Reversible, auditable host changes |
| Configuration management | Ansible (`community.general`) | Collection `localai.infra` | Fleet rollout, rolling upgrade, reports |
| Clients | The clients themselves | 21 adapters: configuration files, wrappers, smoke tests | Each client has its own configuration schema |

## 5. Component count per layer

Counted in the code on 2026-12-15 (registries and shipped files, not estimates).

| Layer | Count | Source |
|---|---|---|
| Hardware probes (accelerator strategies) | 8 | `hardware.probes.registered_probes()` |
| Package-manager strategies | 5 | `distributions/packages.py` (apt, dnf, zypper, pacman, apk) |
| Managed runtimes | 3 | `runtimes.runtime_names()` |
| Monitoring and logging components | 10 | `local-ai --dry-run monitoring install` plan |
| systemd unit templates | 14 | `systemd/*.service` |
| Host optimizations (actionable + advice) | 24 (7 + 17) | `tuning.base.REGISTRY` |
| Client adapters | 21 | `clients.registry.all_adapters()` |

```mermaid
xychart-beta
    title "Registered components per layer (code, 2026-12-15)"
    x-axis ["HW probes", "Pkg managers", "Runtimes", "Monitoring", "Unit templates", "Optimizations", "Client adapters"]
    y-axis "Components" 0 --> 25
    bar [8, 5, 3, 10, 14, 24, 21]
```

## 6. Design decisions

The decisions are proposals from Phase 1 ([research README](../research/README.md#4-proposed-decisions-for-phase-2)).
This table shows where the code implements each decision.

| ID | Decision | Where it shows in the code |
|---|---|---|
| D-01 | llama.cpp first, then vLLM, then Ollama | `settings/runtimes.py` (`default: llama.cpp`), `runtimes/` |
| D-02 | Never expose runtimes; one authenticating front | Loopback defaults, loopback check in `services/installer.py`, `webadmin/caddy.py` loopback-only upstreams |
| D-03 | No AI gateway by default | No gateway component is installed |
| D-04 | Reuse exporters; thin agent | `monitoring/stack/`, `monitoring/agent.py` |
| D-05 | Python ≥ 3.11, Typer, Rich, pydantic v2, httpx | `pyproject.toml` |
| D-06 | Pandoc → WeasyPrint PDF, Mermaid pre-rendered | Not started (Phase 6) |
| D-07 | Distribution support tiers | `distributions/detect.py`, readiness check `distro.tier` |
| D-08 | Dynamic catalog with provenance | `models/schema.py`, `models/refresh.py` |
| D-09 | Model security defaults | `models/policy.py`, `models/download.py`, `models/store.py` |
| D-10 | Memory estimate with a margin | `models/estimator.py` |
| D-11 | MCP / A2A / AG-UI agent layer | Not started |
| D-12 | Honest client support levels | `clients/`, `local-ai clients test` (smoke test, not a validation) |

## 7. Status by component

From [PROGRESS.md](../../PROGRESS.md). Test counts are the unit tests reported there.

| Component | Status | Unit tests |
|---|---|---|
| Core (errors, console, runner, transactions, settings) and distributions | Unit tested | 55 |
| Hardware inventory and readiness | Unit tested; run read-only on a real host | 142 |
| Live monitoring and stack installer | Unit tested; stack not yet installed on a host | 113 |
| Models: catalog, refresh, download, estimator | Unit tested; refresh run against the live HF API | 129 |
| Runtimes and installer pipeline | Unit tested; real install not yet run | 125 |
| Tuning | Unit tested; `tune plan` run read-only on a real host | 71 |
| Clients | Unit tested; no client validated against a real server | 183 |
| Web console | In progress | — |
| API front (`apifront/`) | In progress | — |
| Security (SBOM, CVE) | In progress | — |
| Ansible collection | In progress | — |
| Agent protocols (MCP, A2A) | Not started | — |

```mermaid
pie showData
    title Unit tests per package (PROGRESS.md, 2026-12-15)
    "clients" : 183
    "hardware" : 142
    "models" : 129
    "runtimes + services" : 125
    "monitoring" : 113
    "tuning" : 71
    "core + distributions" : 55
```
