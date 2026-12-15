# Documentation map

All documents describe version `0.1.0.dev0` (pre-alpha). Statuses follow
[PROGRESS.md](../PROGRESS.md). As of 2026-12-15, nothing is above **Unit tested**.

```mermaid
flowchart LR
    START(["Start here"]) --> PRE["Prerequisites"] --> DEP["Dependencies"] --> INS["Installation"] --> USE["Usage"]
    USE --> WF["Workflows"]
    USE --> UPD["Updates and rollback"]
    INS --> ARCH["Architecture"]
    ARCH --> SEC["Security architecture"]
    ARCH --> OBS["Observability"]
```

## By audience

### Operator (installs and runs one server)

| Document | Content |
|---|---|
| [installation/prerequisites.md](installation/prerequisites.md) | Hardware, OS, drivers, network, DNS, ports, accounts; decision flowchart |
| [installation/dependencies.md](installation/dependencies.md) | Exact packages, pinned versions, download sources, ports |
| [installation/installation.md](installation/installation.md) | `local-ai install`: options, stages, files, troubleshooting |
| [operations/usage.md](operations/usage.md) | Day-to-day commands by task, exit codes, JSON mode |
| [operations/workflows.md](operations/workflows.md) | First install, add or switch a model, onboard a client, incidents, decommission |
| [operations/update.md](operations/update.md) | Updating the tool, runtimes, stack, models, OS; backups; rollback |
| [administration/runtimes.md](administration/runtimes.md) | llama.cpp, vLLM and Ollama administration |
| [models/catalog.md](models/catalog.md) | Catalog, refresh, download security policy, memory estimator |
| [administration/web-console.md](administration/web-console.md) | Web administration console (in progress) |

### SRE (fleet, monitoring, capacity, performance)

| Document | Content |
|---|---|
| [architecture/deployment.md](architecture/deployment.md) | Units, ports, bind addresses, accounts, directories |
| [architecture/observability.md](architecture/observability.md) | Metrics and log pipelines |
| [monitoring/architecture.md](monitoring/architecture.md) | Monitoring reference: metric catalog, alerts, dashboards |
| [administration/hardware-inventory.md](administration/hardware-inventory.md) | Inventory sources, readiness checks, recommendations |
| [administration/performance-tuning.md](administration/performance-tuning.md) | `local-ai tune`: optimizations, risk levels, exclusions |
| [architecture/sequences.md](architecture/sequences.md) | Install pipeline, readiness and tuning flows, Ansible deployment |
| [operations/update.md](operations/update.md) §4 | Rolling upgrade with Ansible |

### Security engineer

| Document | Content |
|---|---|
| [architecture/security.md](architecture/security.md) | Trust boundaries, tokens, TLS, model supply chain, CVE and SBOM (in progress) |
| [research/ai-security.md](research/ai-security.md) | Threat research: model supply chain, CVEs, OWASP / ATLAS / NIST mapping |
| [research/licenses.md](research/licenses.md) | Model and software licenses |
| [operations/workflows.md](operations/workflows.md) §7 | Monthly security review |

### Developer (contributor or client user)

| Document | Content |
|---|---|
| [../CONTRIBUTING.md](../CONTRIBUTING.md) | Architecture rules, code rules, make targets |
| [architecture/overview.md](architecture/overview.md) | Layered architecture, reused versus developed, decisions, status |
| [architecture/software.md](architecture/software.md) | Hexagonal layout, class diagram, transaction lifecycle, tests |
| [architecture/data-model.md](architecture/data-model.md) | Entities and files |
| [clients/README.md](clients/README.md) | Client matrix, configuration, test levels |
| [../integrations/README.md](../integrations/README.md) | Per-client integration notes and example files |
| [research/README.md](research/README.md) | Phase 1 research synthesis and decisions D-01 to D-12 |

## Research (Phase 1)

[runtimes](research/runtimes.md) ·
[gpu-stacks](research/gpu-stacks.md) ·
[distributions](research/distributions.md) ·
[observability](research/observability.md) ·
[api-gateways](research/api-gateways.md) ·
[python-tooling](research/python-tooling.md) ·
[clients](research/clients.md) ·
[agent-protocols](research/agent-protocols.md) ·
[models](research/models.md) ·
[licenses](research/licenses.md) ·
[ai-security](research/ai-security.md)

## Not written yet

| Planned document | Phase |
|---|---|
| `docs/deployment/ansible.md` (linked from dependencies.md) | 4 (Ansible in progress) |
| `docs/security/` (SBOM and CVE scanning) | 4 (security in progress) |
| `docs/LOCAL_AI_INFRASTRUCTURE_TECHNICAL_REFERENCE.md` | 3 |
| `docs/delivery-report.md` | 7 |
