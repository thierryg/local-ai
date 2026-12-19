# local-ai-infra

Install, operate and monitor a **sovereign** local AI inference server on GNU/Linux.

`local-ai` is a Python 3.11+ command-line tool. It turns a supported Linux host into an
inference server and keeps it operable:

- **Runtimes.** llama.cpp (reference engine), vLLM and Ollama run as hardened systemd units
  that listen on loopback only.
- **Models.** A model catalog with provenance. Downloads are pinned to a commit SHA,
  verified by SHA-256 and recorded in `models.lock`. Pickle files and remote code are
  refused by default.
- **Hardware.** An inventory and a readiness verdict before anything is changed.
- **Tuning.** Reversible host optimizations.
- **Monitoring.** A Prometheus, Alertmanager, Grafana, Loki and Alloy stack with an agent
  for inference latency probes.
- **Web console.** An administration console behind Caddy TLS.
- **Clients.** Configuration generators for 21 CLI and IDE clients.
- **Ansible.** A collection for fleets.

Every host change runs in a **transaction**: it is backed up, journaled, and rolled back on
failure or on SIGINT. Every command supports `--dry-run`, and exit codes are stable for
automation.

> **Status: pre-alpha (`0.1.0.dev0`).** Nothing has been installed on a real host yet. The
> highest status reached is **Unit tested**. Do not use it in production. Details are in
> [PROGRESS.md](PROGRESS.md).

## A sovereign AI

`local-ai` is a **sovereign** AI (in French: *une IA souveraine*): the whole inference chain
runs on hardware you own and control, under your own jurisdiction.

- **Your data stays home.** Prompts, answers, conversations, documents and logs are
  processed and stored on your servers only. No third-party AI service is called, and the
  tool sends no telemetry.
- **Your models.** Open-weight models are downloaded once, pinned to a commit SHA, verified
  by SHA-256 and served locally. Inference keeps working with the Internet cut off.
- **Your infrastructure.** Runtimes listen on loopback only; the web console, the chat and the
  API are behind your own TLS, accounts, SSO and firewall.
- **Your choice of outbound traffic.** The Internet is needed only for what an administrator
  starts: package and model downloads, updates, vulnerability databases, certificates. It can
  be limited with the firewall's egress restriction
  ([firewall.md](docs/administration/firewall.md#6-egress-restriction-advanced-risky-off-by-default)).
- **Free software.** The tool and every component it installs are open source; nothing locks
  you to a vendor.

Both web UIs show it: a **Sovereign AI** badge next to the logo, and the line "Sovereign AI:
your data, models and conversations stay on your own servers." under the tagline.

## Status

| Component | Status (2026-12-15) |
|---|---|
| Core: transactions, rollback, console, settings, exit codes | Unit tested |
| Distribution detection and package managers | Unit tested |
| Hardware inventory and readiness check | Unit tested; run read-only on a real host |
| Model catalog, refresh, verified download, memory estimator | Unit tested; refresh run against the live Hugging Face API |
| Runtimes and installer pipeline | Unit tested; dry-run plan verified; **real install not yet run** |
| Monitoring and logging stack | Unit tested; **not yet installed on a host** |
| Host tuning | Unit tested; `tune plan` run read-only on a real host |
| Client adapters (21) | Unit tested; **no client validated against a real server** |
| Web administration console (`local-ai web`) | In progress |
| Security: SBOM and CVE scanning | In progress (no CLI yet) |
| Ansible collection | In progress |
| Authenticated API front (`apifront/`, `server.api_port`) | In progress (not yet wired into the CLI or the installer) |
| Agent protocols (MCP, A2A) | Not started |

## Architecture at a glance

```mermaid
flowchart LR
    C["Clients: Claude Code, OpenCode, Codex, Aider, IDEs"] -->|"HTTPS + bearer token"| F
    A["Administrator browser"] -->|"HTTPS + login"| F
    subgraph S["Inference server"]
        F["Caddy TLS :9443"] -->|"/admin"| W["Web console 127.0.0.1:8090"]
        F -.->|"/v1 if web.api_upstream"| R
        R["Runtimes on 127.0.0.1: llama.cpp :9931, vLLM :8000, Ollama :11434"]
        M["Monitoring on 127.0.0.1: Prometheus, Grafana, Loki, Alloy, exporters, agent"]
        T["local-ai CLI: transactions, journal, rollback"]
        T -->|installs and configures| R
        T --> M
        T --> F
        M -->|scrape and probe| R
    end
    H["GPU and drivers: CUDA, ROCm, Vulkan, CPU"] --- R
```

See [docs/architecture/overview.md](docs/architecture/overview.md) for the layered
architecture, deployment view, security boundaries and sequence diagrams.

## Quick start

```bash
# 1. Prerequisites: Tier 1 or 2 distribution, systemd, Python 3.11+, GPU driver if any.
#    See docs/installation/prerequisites.md
sudo python3 -m venv /opt/local-ai/venv
sudo /opt/local-ai/venv/bin/pip install 'local-ai-infra[nvidia,web]'   # or the repository wheel
sudo ln -s /opt/local-ai/venv/bin/local-ai /usr/local/bin/local-ai

# 2. Check the machine (read-only, no root): exit 0 READY, 14 warnings, 4 NOT_READY
local-ai system check

# 3. Preview: nothing is changed, the full plan is printed
sudo local-ai --dry-run install --models Qwen/Qwen3-8B-GGUF

# 4. Install: questions first, one confirmation, then one transaction
sudo local-ai install --models Qwen/Qwen3-8B-GGUF

# 5. Operate
local-ai runtime status llama.cpp
local-ai monitoring status
local-ai rollback --list
```

From a source checkout, `make dev` creates `.venv` (uv), `make lint` runs ruff and
mypy `--strict`, and `make test` runs the unit tests.

## Documentation

| Topic | Document |
|---|---|
| Documentation map by audience | [docs/index.md](docs/index.md) |
| Prerequisites, dependencies, installation | [prerequisites](docs/installation/prerequisites.md), [dependencies](docs/installation/dependencies.md), [installation](docs/installation/installation.md) |
| Usage, workflows, updates and rollback | [usage](docs/operations/usage.md), [workflows](docs/operations/workflows.md), [update](docs/operations/update.md) |
| Architecture | [overview](docs/architecture/overview.md), [deployment](docs/architecture/deployment.md), [software](docs/architecture/software.md), [security](docs/architecture/security.md), [observability](docs/architecture/observability.md), [data model](docs/architecture/data-model.md), [sequences](docs/architecture/sequences.md) |
| Components | [runtimes](docs/administration/runtimes.md), [models](docs/models/catalog.md), [monitoring](docs/monitoring/architecture.md), [tuning](docs/administration/performance-tuning.md), [hardware](docs/administration/hardware-inventory.md), [web console](docs/administration/web-console.md), [clients](docs/clients/README.md) |
| Research and decisions D-01 to D-12 | [docs/research/README.md](docs/research/README.md) |
| Contributing | [CONTRIBUTING.md](CONTRIBUTING.md) |

## License

MIT, see [LICENSE](LICENSE). Models and runtimes have their own licenses
([docs/research/licenses.md](docs/research/licenses.md)).
