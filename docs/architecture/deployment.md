# Deployment view of one server

This page shows what `local-ai install` places on one host: systemd units, listeners,
service accounts and directories. Every value comes from `systemd/*.service`,
`core/paths.py`, `settings/*.py`, `services/installer.py` and `webadmin/` (read on
2026-12-15). Status: **Unit tested**; no real installation has been run yet.

## 1. Units, listeners and accounts

```mermaid
flowchart TB
    NET(["LAN / Internet"])
    subgraph HOST["Server"]
        subgraph EXPOSED["Listeners on all interfaces (opt-in)"]
            CADDY["local-ai-caddy.service<br/>user local-ai-caddy, CAP_NET_BIND_SERVICE<br/>:9443 HTTPS (web.public_port)<br/>:80 HTTP redirect + ACME HTTP-01"]
        end
        subgraph LOOP["Listeners on 127.0.0.1 only"]
            WEB["local-ai-web.service<br/>user local-ai<br/>127.0.0.1:8090"]
            LLAMA["local-ai-llama.service<br/>user local-ai<br/>127.0.0.1:9931"]
            VLLM["local-ai-vllm-MODEL.service<br/>container engine<br/>127.0.0.1:8000"]
            OLLAMA["ollama.service + drop-in 50-local-ai.conf<br/>127.0.0.1:11434"]
            AGENT["local-ai-agent.service<br/>user local-ai-mon<br/>127.0.0.1:9464"]
            PROM["local-ai-prometheus.service<br/>127.0.0.1:9090"]
            AM["local-ai-alertmanager.service<br/>127.0.0.1:9093"]
            GRAF["local-ai-grafana.service<br/>127.0.0.1:3000"]
            LOKI["local-ai-loki.service<br/>127.0.0.1:3100"]
            ALLOY["local-ai-alloy.service<br/>127.0.0.1:12345"]
            NODE["local-ai-node-exporter.service<br/>DynamicUser<br/>127.0.0.1:9100"]
            SMART["local-ai-smartctl-exporter.service<br/>root<br/>127.0.0.1:9633"]
            DCGM["local-ai-dcgm-exporter.service<br/>container, 127.0.0.1:9400"]
            AMD["local-ai-amd-metrics-exporter.service<br/>container, 127.0.0.1:5000"]
        end
    end
    NET -->|"TLS"| CADDY
    CADDY -->|"/admin/*"| WEB
    CADDY -->|"/grafana/* (web.grafana_proxy)"| GRAF
    CADDY -.->|"/v1/* only if web.api_upstream is set"| LLAMA
    WEB --> LLAMA
    WEB --> PROM
    PROM --> NODE
    PROM --> SMART
    PROM --> DCGM
    PROM --> AMD
    PROM --> AGENT
    PROM --> LLAMA
    PROM --> VLLM
    PROM --> AM
    ALLOY --> LOKI
    GRAF --> PROM
    GRAF --> LOKI
    AGENT --> LLAMA
```

Only Caddy listens on a non-loopback address. The console application refuses a
non-loopback `web.bind` (`settings/web.py` validator), Caddy refuses non-loopback upstreams
(`webadmin/caddy.py`), and the monitoring agent needs `monitoring.allow_non_loopback: true`
to listen elsewhere. The installer's `--expose-lan` option plans `0.0.0.0:<server.api_port>`
for the API front. The front (`apifront/`) is in progress: no unit file ships for it and the
installer does not install it yet (see
[security.md §3](security.md#3-authentication-and-tokens)).

## 2. Port table

| Port | Bind | Unit | Configured by |
|---|---|---|---|
| 9443 | all interfaces | `local-ai-caddy.service` | `web.public_port`, `--web-port` |
| 80 | all interfaces | `local-ai-caddy.service` | `web.http_port` (redirect, ACME HTTP-01) |
| 8090 | 127.0.0.1 | `local-ai-web.service` | `web.internal_port` |
| 9931 | 127.0.0.1 | `local-ai-llama.service` | `runtimes.llama_cpp.port` |
| 8000 | 127.0.0.1 | `local-ai-vllm-<model>.service` | `runtimes.vllm.port` |
| 11434 | 127.0.0.1 | `ollama.service` (drop-in) | `runtimes.ollama.port` |
| 9464 | 127.0.0.1 | `local-ai-agent.service` | `monitoring.agent_port`, `monitoring.agent_bind` |
| 9090 / 9093 | 127.0.0.1 | Prometheus / Alertmanager | unit files |
| 9100 / 9633 | 127.0.0.1 | node_exporter / smartctl_exporter | unit files |
| 9400 / 5000 | 127.0.0.1 | DCGM exporter / AMD exporter (containers) | unit files |
| 3100 / 12345 | 127.0.0.1 | Loki / Alloy | unit files |
| 3000 | 127.0.0.1 | Grafana | `grafana.ini` |
| 8443 | — (not installed yet) | API front behind Caddy (in progress, `apifront/`) | `server.api_port` |

`local-ai system check` tests that the API front port, the agent port and every enabled
runtime port are free on 127.0.0.1 (`port.N` checks).

## 3. Accounts

| Account | Created by | Runs |
|---|---|---|
| `local-ai` (system user and group, `server.service_user`) | installer stage apply (`useradd --system`) | llama.cpp unit, web console |
| `local-ai-mon` | `local-ai monitoring install` | Prometheus, Alertmanager, Loki, Alloy, Grafana, agent |
| `local-ai-caddy` | web console step | Caddy |
| `DynamicUser` | systemd | node_exporter |
| root | — | smartctl_exporter (SMART needs raw device access); container-based units through the container engine |

## 4. Directory layout

```mermaid
flowchart LR
    subgraph ETC["/etc/local-ai (0750)"]
        E1["config.yaml (0640)"]
        E2["web.yaml"]
        E3["tokens/ (0700): api.token 0600, vllm.env 0600, api-tokens.json, hf_token"]
        E4["web/: admins.json, session.key"]
        E5["caddy/Caddyfile, caddy/conf.d/*.caddy"]
        E6["monitoring/: prometheus, alertmanager, loki, alloy, grafana"]
    end
    subgraph VAR["/var/lib/local-ai (0750)"]
        V1["models/ORG/REPO/SHA/ (0750)"]
        V2["models.lock"]
        V3["catalog/catalog.json"]
        V4["journal/OP-ID.json"]
        V5["managed-files.json"]
        V6["tuning/applied.json"]
        V7["runtime-cache/RUNTIME/"]
        V8["inventory.json"]
    end
    subgraph LOG["/var/log/local-ai (0750)"]
        L1["install-UTC.log, models-install-UTC.log, tune-UTC.log"]
        L2["web-audit.log"]
    end
    subgraph OPT["/opt/local-ai (0755)"]
        O1["venv/ (the tool)"]
        O2["llama.cpp/VERSION-BACKEND, current symlink"]
        O3["prometheus/, loki/, alloy/, grafana/ ... with current symlink"]
        O4["caddy/2.11.9/caddy"]
    end
    subgraph BAK["/var/backups/local-ai"]
        B1["OP-ID/ copies of replaced files (0600)"]
    end
    CACHE["/var/cache/local-ai (0750)"]
```

| Path | Owner of the content | Reference |
|---|---|---|
| `/etc/local-ai/config.yaml` | operator + installer | [installation §6](../installation/installation.md#6-files-logs-journal) |
| `/etc/local-ai/tokens/api.token` | installer (`lai_` prefix, `security.token_bytes` random bytes) | `services/installer.py` |
| `/var/lib/local-ai/journal/<op-id>.json` | every transaction | [software.md §4](software.md#4-transaction-lifecycle) |
| `/var/backups/local-ai/<op-id>/` | every transaction that replaced a file | `core/transaction.py` |
| `/var/lib/local-ai/models.lock` | `models install / update / switch / remove` | [data-model.md](data-model.md) |
| `/var/lib/local-ai-ansible/`, `/var/backups/local-ai-ansible/` | Ansible roles only | `ansible/.../roles/common/defaults/main.yml` |

All paths derive from one root. `LOCAL_AI_ROOT=/some/dir` moves the whole tree, which is
how the unit tests and the Ansible Molecule scenarios run the real code without touching
the host (`core/paths.py`).

## 5. systemd hardening

Every unit template carries a hardening block (`NoNewPrivileges`, `ProtectSystem=strict`,
`SystemCallFilter=@system-service`, empty `CapabilityBoundingSet`, `RestrictAddressFamilies`
and others). Check a unit with `systemd-analyze security <unit>`. Documented exceptions:

| Unit | Exception | Reason |
|---|---|---|
| `local-ai-agent`, `local-ai-web` | `PrivateDevices=no` with `DeviceAllow` on GPU nodes | NVML / amdsmi telemetry |
| `local-ai-alloy` | groups `systemd-journal adm`, `CAP_DAC_READ_SEARCH` | read the journal and the 0640 operation logs |
| `local-ai-web` | group `systemd-journal`, no `IPAddressDeny` | runtime logs, local probes |
| `local-ai-agent` | `IPAddressAllow=localhost`, `IPAddressDeny=any` | loopback-only by construction |
| `local-ai-smartctl-exporter` | `User=root` | raw SMART access |

The web console starts, stops and restarts runtimes through the polkit rule
`/etc/polkit-1/rules.d/50-local-ai-web.rules`. The rule is limited to `local-ai-*.service`
and `ollama.service`, and excludes the console and Caddy units (`webadmin/units.py`).
