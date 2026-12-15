# Sequences and decision flows

Behavior of the main operations, drawn from the code. Model download, client request path,
web console login and model switch, and SBOM/CVE scanning are in
[security.md](security.md). The transaction state machine is in
[software.md §4](software.md#4-transaction-lifecycle).

## 1. `local-ai install`

Source: `services/installer.py` (`Installer.run`). Status: **Unit tested**. The dry-run plan
has been verified; a real install has not been run yet.

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant I as Installer
    participant HW as hardware (system check, inventory)
    participant Q as Questions (models, tuning, web)
    participant TX as Transaction "install"
    participant H as Host (packages, files, systemd)
    participant RT as Runtimes (loopback)

    Op->>I: sudo local-ai install [options]
    I->>I: stage start: operation log /var/log/local-ai/install-UTC.log, resolve runtimes
    I->>HW: stage preflight: distribution tier, root, systemd
    alt Tier 3 without --allow-unsupported, or no systemd
        I-->>Op: exit 3
    end
    I->>HW: system check (unless --skip-check), inventory
    alt NOT_READY and no --force
        I-->>Op: exit 4, nothing changed
    end
    opt --check-only
        I-->>Op: exit 0, 14 or 4
    end
    I->>Q: stage questions (all asked before any change)
    Q->>Op: model selection (--models, --select-models)
    Q->>Op: host optimizations checklist (--tuning-profile, --tune-include, --tune-exclude)
    Q->>Op: web console: port, domain, TLS mode, admin user, password (no echo)
    I->>I: stage plan: packages, account, directories, config, token, tuning, runtime, units, models, monitoring, web, ports
    opt --expose-lan
        I->>Op: critical confirmation
    end
    I->>Op: Apply this installation plan?
    alt declined
        I-->>Op: exit 15, nothing changed
    end
    I->>TX: open (op-id)
    rect rgb(235, 245, 255)
    Note over TX,H: stage apply
    TX->>H: missing packages (not removed on rollback)
    TX->>H: group and user local-ai (undo: groupdel, userdel)
    TX->>H: directories and modes, config.yaml 0640, api.token 0600
    TX->>H: host optimizations (sysctl.d, drop-ins, udev, tuned)
    TX->>H: runtime install: download, SHA-256, extract, current symlink, or image by digest
    TX->>H: models install (pinned, verified, models.lock)
    TX->>H: runtime units, daemon-reload, enable --now (undo: disable --now)
    TX->>H: monitoring stack
    TX->>H: web console: Caddy, units, polkit rule, admin
    end
    rect rgb(235, 255, 235)
    Note over I,RT: stage verify
    loop each runtime endpoint, up to 300 s with backoff
        I->>RT: GET /health (llama.cpp, vLLM) or /api/version (Ollama)
    end
    I->>RT: GET /v1/models with the token
    I->>H: is the port bound to loopback only? (psutil, ss -Hltn)
    I->>H: monitoring, web, tuning checks (warnings only, exit 14)
    end
    alt any step fails in apply or runtime verify
        TX->>H: undo completed actions in reverse order
        alt every undo succeeded
            I-->>Op: exit 6 (apply) or 8 (verify)
        else an undo failed
            I-->>Op: exit 7, see journal and backups
        end
    else SIGINT or SIGTERM during the transaction
        TX->>H: rollback
        I-->>Op: exit 130
    else success
        TX->>H: journal status committed
        I-->>Op: stage summary: versions, loopback endpoints, token path, log, op-id, reboot items
    end
```

## 2. Readiness verdict (`local-ai system check`)

Source: `hardware/readiness.py`. The check is read-only and needs no root. The individual
checks are listed in [hardware-inventory.md §3](../administration/hardware-inventory.md#3-readiness-checks).

```mermaid
flowchart TD
    S(["local-ai system check"]) --> C["Run every check: distro, CPU, memory, cgroup, storage, GPU, drivers, PCIe, Secure Boot, Python, systemd, container engine, libc, ports"]
    C --> F{"Any FAIL?"}
    F -->|yes| NR["NOT_READY, exit 4 (PRECHECK)"]
    F -->|no| W{"Any WARN?"}
    W -->|yes| RW["READY_WITH_WARNINGS, exit 14 (DEGRADED)"]
    W -->|no| R["READY, exit 0"]
    NR --> I1{"local-ai install"}
    I1 -->|"without --force"| STOP["Installer stops before any change"]
    I1 -->|"--force"| GO["Installer continues; operator accepts the risk"]
    RW --> GO2["Installer continues, warnings in the summary"]
    R --> GO2
```

## 3. Tuning selection

Source: `tuning/engine.py`, `tuning/base.py`, `cli/tune.py`. Status: **Unit tested**.
`tune plan` was run read-only on a real host. The default profile is `safe` for
`local-ai tune` and `balanced` for `local-ai install --tuning-profile`.

```mermaid
flowchart TD
    A["Inventory + live probe: sysctl, governors, THP, tuned, persistenced, PCIe, NUMA, battery"] --> B["HostFacts"]
    B --> C{"For each registered optimization: applies_when(facts)?"}
    C -->|"no or fact unknown"| N["Listed as not proposed, with the reason"]
    C -->|yes| D{"Advice item?"}
    D -->|yes| ADV["Shown with inspection commands, never applied"]
    D -->|no| P["Proposal: plan, risk, current state"]
    P --> R{"Profile"}
    R -->|safe| R1["risk low"]
    R -->|balanced| R2["risk low + medium"]
    R -->|max| R3["risk low + medium + high"]
    R1 --> SEL["Selection"]
    R2 --> SEL
    R3 --> SEL
    SEL --> M["--include / --exclude, or interactive checklist: numbers, a, n, Enter, q"]
    M --> AP["tune apply: transaction tune, sysctl.d, drop-ins, udev, tuned; applied.json"]
    AP --> V{"verify re-reads live values"}
    V -->|ok| OK["exit 0; reboot-required items listed"]
    V -->|failed| E8["exit 8"]
    X["Excluded: mitigations off, MAC off, relaxed sandboxing, root runtimes, IOMMU off, exposed runtimes, perf paranoid"] -.->|"refused at registration: weakens_security"| C
```

## 4. Catalog refresh

Source: `models/refresh.py`. Status: **Unit tested**. It was run against the live Hugging
Face API (35/35 entries).

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant CLI as local-ai models refresh [IDS]
    participant HF as Hugging Face API
    participant OL as registry.ollama.ai
    participant DB as catalog.json (transaction)
    Op->>CLI: models refresh [--dry-run]
    loop each catalog entry (or IDS)
        CLI->>HF: GET /api/models/REPO?expand[]=... (sha, dates, gated, cardData, sizes, tags)
        CLI->>HF: GET /api/models/REPO/tree/SHA?recursive=true (sizes, lfs.oid)
        CLI->>HF: GET config.json at SHA (attention geometry, auto_map)
        opt entry has an Ollama source
            CLI->>OL: GET /v2/library/NAME/manifests/TAG
            OL-->>CLI: manifest digest, layer sizes
        end
        alt request fails
            CLI->>CLI: keep previous facts, report the failure (others continue)
        else success
            CLI->>CLI: label facts official-api, new retrieved_at, keep official-card values
        end
    end
    CLI->>DB: atomic write, backup, journal (skipped with --dry-run)
```

## 5. Developer client onboarding

Source: `clients/`, `cli/clients.py`. Status: **Unit tested**. No client has been validated
against a real server yet. A passing `clients test` is a smoke test, not a validation
(decision D-12).

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant CLI as local-ai clients
    participant API as Server API (URL from --url or clients.base_url)
    participant FS as Home directory
    participant W as Wrapper CLIENT-local
    Dev->>FS: store the token issued by the administrator in ~/.config/local-ai/token (0600)
    Dev->>CLI: clients check-backend --url URL [--ca-file CA]
    CLI->>API: probe OpenAI chat, Anthropic messages, Responses APIs, streaming, tool calls, auth
    API-->>CLI: capability results
    CLI->>FS: cache ~/.local/state/local-ai/clients/backend-capabilities.json
    CLI-->>Dev: per-client table: compatible, partial, not-compatible
    Dev->>CLI: clients configure CLIENT --model M [--scope user or project] [--print]
    CLI-->>Dev: diff, confirmation
    CLI->>FS: backup existing files, merge client configuration, write ~/.local/bin/CLIENT-local
    Dev->>CLI: clients test CLIENT
    CLI->>W: run non-interactively with a prompt
    W->>FS: read token file at run time
    W->>API: request with Authorization header
    API-->>W: response
    CLI-->>Dev: PASS, FAIL or SKIP (client not installed)
    opt revert
        Dev->>CLI: clients unconfigure CLIENT (restores backups)
    end
```

## 6. Ansible deployment

Source: `ansible/playbooks/deploy.yml`, `preflight.yml`, `verify.yml`. Status: **In
progress**.

```mermaid
sequenceDiagram
    autonumber
    actor Eng as Engineer
    participant C as Ansible controller
    participant S as Servers (localai_servers)
    participant R as Reports (localai_report_dir)
    Eng->>C: ansible-playbook playbooks/deploy.yml
    Note over C,S: play 1: preflight.yml, any_errors_fatal
    C->>S: role tool: Python 3.11+ venv, local-ai wheel in /opt/local-ai/venv
    C->>S: role preflight: prerequisites + local-ai system check (JSON)
    S-->>C: verdict per host
    C->>R: preflight.md and fleet-preflight.md
    alt one host unfit
        C-->>Eng: whole run stops before any change
    end
    Note over C,S: play 2: serial localai_deploy_serial, max_fail_percentage
    loop each batch
        C->>S: role config: render config.yaml, write secrets from Vault
        C->>S: role server: local-ai install (op-id recorded)
        S-->>C: JSON report, exit code
    end
    Note over C,S: play 3: verify.yml (read-only)
    C->>S: role verify: tool, services, network, files, secrets, web
    S-->>C: results
    C->>R: HOST/verify.json, verify.md, fleet-verify.json, fleet-verify.md
    C-->>Eng: recap
```
