# End-to-end operational workflows

These workflows chain the commands of [usage.md](usage.md) into procedures. Each step names
a command that exists in version `0.1.0.dev0`. Steps that depend on components still in
progress (web console, security scanning, Ansible) are marked. None of these workflows has
been run on a production host yet ([PROGRESS.md](../../PROGRESS.md)).

## 1. Day-2 operations map

```mermaid
flowchart TD
    I(["Installed server"]) --> D{"Trigger"}
    D -->|"daily / alert"| MON["Observe: Grafana, alerts, local-ai monitoring status"]
    D -->|"new need"| CH["Change: add or switch a model, onboard a client, tune"]
    D -->|"release or CVE"| UP["Update: tool, runtimes, stack, models (update.md)"]
    D -->|monthly| SR["Security review"]
    D -->|incident| INC["Incident: OOM, runtime down, disk full"]
    D -->|"end of life"| DEC["Decommission"]
    MON --> OK{"Healthy?"}
    OK -->|yes| I
    OK -->|no| INC
    CH --> TXN["Every change: --dry-run, apply in a transaction, op-id"]
    UP --> TXN
    INC --> TXN
    TXN --> VER["Verify: runtime status, monitoring status, models verify"]
    VER -->|ok| I
    VER -->|failed| RB["local-ai rollback OP-ID"]
    RB --> I
    SR --> UP
```

## 2. First installation

1. Check the [prerequisites](../installation/prerequisites.md), then run
   `local-ai system check`.
2. Choose a model that fits:
   `local-ai models list`, then
   `local-ai models inspect Qwen/Qwen3-8B-GGUF --quant Q4_K_M --context 32768`.
3. Preview: `sudo local-ai --dry-run install --models Qwen/Qwen3-8B-GGUF`.
4. Install: `sudo local-ai install --models Qwen/Qwen3-8B-GGUF`. Answer the questions,
   review the plan and confirm. Keep the op-id printed in the summary.
5. Verify: `local-ai runtime status llama.cpp`, `local-ai monitoring status`,
   `local-ai tune status`.
6. If the summary lists *reboot required* optimizations, plan a reboot. Then run
   `local-ai tune status` again.

With Ansible: `ansible-playbook playbooks/deploy.yml` (in progress;
[sequences.md §6](../architecture/sequences.md#6-ansible-deployment)).

## 3. Add a model

```bash
local-ai models search "qwen3 coder" --limit 10        # discovery only, results are not curated
sudo local-ai models refresh Qwen/Qwen3-8B-GGUF        # pinned facts for a catalog entry
local-ai models inspect Qwen/Qwen3-8B-GGUF --quant Q4_K_M --vram-gib 24
sudo local-ai models install Qwen/Qwen3-8B-GGUF --quant Q4_K_M
local-ai models verify Qwen/Qwen3-8B-GGUF
```

To serve the model, add it to the request: `sudo local-ai install --models A,B`. With
llama.cpp router mode, up to `runtimes.llama_cpp.models_max` models (default 4) are loaded at
the same time. A model that needs pickle files or remote code is refused. Add an explicit
`repo@sha` exception to `security.allow_pickle` or `security.allow_remote_code` only after a
review.

## 4. Switch the served model

| Path | Steps | Rollback |
|---|---|---|
| CLI | `sudo local-ai --dry-run models switch NEW` → `sudo local-ai models switch NEW [--runtime R] [--revision SHA]` | Automatic if the runtime is not healthy or `/v1/models` does not list the model within `--health-timeout` (180 s, exit 8); otherwise `local-ai rollback OP-ID` |
| Web console (in progress) | `/admin/runtimes` → switch → confirmation | Same shared use case as the CLI: health check for 180 s, then the previous configuration is restored and the runtime restarted |
| Ansible (in progress) | Edit `localai_models`, then run `playbooks/models.yml` | `playbooks/rollback.yml` |

## 5. Onboard a developer's client

Administrator:

1. Give the developer the server URL. The authenticated API front on `server.api_port`
   is in progress and not installed yet
   ([security.md §3](../architecture/security.md#3-authentication-and-tokens)). Until it
   is installed, the URL is the Caddy `/v1` route configured with `web.api_upstream`.
2. For the `internal` TLS mode, give the developer the Caddy root certificate.
3. Give the developer a token over a secure channel. Until the API front is installed,
   the runtimes accept only `/etc/local-ai/tokens/api.token`. Per-client tokens created in
   `/admin/clients` are checked only by the API front.

Developer:

```bash
install -m 600 /dev/null ~/.config/local-ai/token && $EDITOR ~/.config/local-ai/token
local-ai clients check-backend --url https://ai.example.lan:9443 --ca-file ~/caddy-root.crt
local-ai clients configure opencode --model Qwen/Qwen3-8B-GGUF --url https://ai.example.lan:9443
local-ai clients test opencode
```

Remove the configuration with `local-ai clients unconfigure opencode`. With Ansible, run
`playbooks/clients.yml` on `localai_workstations`.

## 6. Incidents

```mermaid
flowchart TD
    A(["Alert or user report"]) --> T{"Symptom"}
    T -->|"OOM, CUDA out of memory, LocalAIGpuMemoryHigh"| O1["local-ai monitoring gpu; local-ai runtime logs NAME -n 200"]
    O1 --> O2["Reduce load: smaller quantization or context; lower runtimes.llama_cpp.models_max; for vLLM, runtimes.vllm.gpu_memory_utilization"]
    O2 --> O3["local-ai models inspect ID --context N --vram-gib G; local-ai tune runtime-profile"]
    O3 --> O4["sudo local-ai install (re-applies the profile), verify"]
    T -->|"runtime down, LocalAITargetDown, LocalAIProbeErrors"| R1["local-ai runtime status NAME; local-ai runtime logs NAME"]
    R1 --> R2{"Cause"}
    R2 -->|"crash or loading timeout"| R3["sudo local-ai runtime restart NAME"]
    R2 -->|"401 from smoke test"| R4["Token mismatch: api.token vs LoadCredential"]
    R2 -->|"recent change"| R5["local-ai rollback --list; sudo local-ai rollback OP-ID"]
    R2 -->|"driver or kernel update"| R6["local-ai system check (gpu.driver, secureboot)"]
    T -->|"disk full, LocalAIDiskFreeLow"| D1["local-ai monitoring storage; local-ai models list --installed"]
    D1 --> D2["sudo local-ai models remove ID --revision OLD_SHA"]
    D2 --> D3["Check /var/lib/local-ai/models/.incomplete and .trash; Prometheus and Loki retention"]
    O4 --> V(["Verify and close"])
    R3 --> V
    R4 --> V
    R5 --> V
    R6 --> V
    D3 --> V
```

Notes:

- A download is refused before it starts when it would leave less than
  `models.min_free_disk_gib` free (exit 11).
- `.incomplete/` holds resumable `.part` files. Re-running `models install` resumes them.
  `.trash/<op-id>/` holds files staged by `models remove` so the removal can be undone.
- Prometheus and Loki retention are `monitoring.prometheus_retention` (default `30d`) and
  `monitoring.loki_retention` (default `744h`).

## 7. Monthly security review

| Step | Command | Status |
|---|---|---|
| Runtime minimum versions and readiness | `local-ai system check`, `local-ai runtime list` | Unit tested |
| Model integrity | `local-ai models verify` | Unit tested |
| Pickle and remote-code exceptions still justified | review `security.allow_pickle`, `security.allow_remote_code` in `/etc/local-ai/config.yaml` | — |
| Exposure | `ss -Hltn`: only Caddy is off loopback; `local-ai runtime status NAME` | — |
| Unit sandboxing | `systemd-analyze security local-ai-llama.service` | — |
| Configuration drift | `local-ai tune status`; conflicts reported by `local-ai --dry-run install` | Unit tested |
| Web audit trail | `/var/log/local-ai/web-audit.log` or Grafana Explore (Loki) | In progress |
| Token hygiene | revoke unused tokens in `/admin/clients` | In progress |
| SBOM and CVE scan | `/admin/security` (no `local-ai security` command yet) | In progress |
| Upstream advisories for pinned components | compare `config/*-versions.toml` with the vendors' advisories; upgrade per [update.md](update.md) | — |

## 8. Decommission

```bash
# 1. Inform client users; remove their configurations (on each workstation)
local-ai clients unconfigure CLIENT

# 2. Keep an archive of configuration and state if required by your retention policy
sudo local-ai backup create --encrypt-to AGE_RECIPIENT

# 3. Review, then remove every component (reverse order; tuning reverted)
sudo local-ai uninstall --dry-run
sudo local-ai uninstall [--purge-config] [--purge-models]
```

`local-ai uninstall` removes only files that local-ai created and that are unchanged
(`managed-files.json`). It runs in one journaled transaction, so
`local-ai rollback OP-ID` re-installs what it removed. It keeps the following:

- models, configuration and tokens, unless `--purge-models` or `--purge-config`;
- backups, the journal and logs;
- release binaries under `/opt/local-ai`, which it reports;
- the service account, packages and container images.

The web chat alone: `sudo local-ai uninstall --component chat [--keep-data]` (`--keep-data`
keeps the history and session key; accounts in `/etc/local-ai/chat/users.json` are always
kept). `chat.enabled` is set to `false` in `config.yaml` in the same transaction (only that line;
comments, other keys and the file mode are kept), so a later `install` does not reinstall the
chat; a `config.yaml` edited since local-ai wrote it is left alone (the plan says so) unless
`--force`.

See [installation.md](../installation/installation.md#uninstall).

With Ansible (in progress), run `ansible-playbook playbooks/uninstall.yml -l HOST -e
localai_uninstall_confirm=HOST`. Add `-e localai_uninstall_purge=true` to also delete the
data directories and the service account.
