# Day-to-day usage of `local-ai`

This page is organized by task. Every command and option on this page was checked against
`local-ai <group> --help` of version `0.1.0.dev0` on 2026-12-15. Status: **Unit tested**
unless stated otherwise. The tool has not been used on a production host yet.

```mermaid
flowchart LR
    LA(["local-ai"]) --> SYS["system: detect, inventory, check"]
    LA --> INS["install"]
    LA --> RB["rollback"]
    LA --> RT["runtime: list, start, stop, restart, status, logs"]
    LA --> MOD["models: list, search, refresh, inspect, install, remove, verify, update, switch"]
    LA --> MON["monitoring: status, resources, gpu, network, storage, probe, scrape, agent, install"]
    LA --> TUN["tune: plan, apply, status, revert, runtime-profile, warmup"]
    LA --> CLI["clients: list, configure, env, test, unconfigure, check-backend"]
    LA --> WEB["web: setup, status, set-password, serve (in progress)"]
    LA --> OPS["backup: create, list, verify, restore; uninstall; doctor; self-test"]
    LA -.-> API["api: serve, status, models, test (in progress, not registered)"]
    LA -.-> SEC["security: no CLI yet (web console only)"]
```

## 1. Global options

Global options go **before** the command group: `local-ai --json models list`.

| Option | Effect |
|---|---|
| `-v`, `-vv`, `--debug` | Verbose, debug (prints every executed argv) |
| `-q`, `--quiet` | Only warnings and errors |
| `--json` | Machine-readable result on stdout (human lines go to stderr) |
| `--no-color` | No colors. `NO_COLOR` is also honored. |
| `-n`, `--dry-run` | Show what would change and change nothing. Read-only probes still run. |
| `-y`, `--yes` | Answer yes to confirmations. Critical confirmations are logged as given by `--yes`. |
| `--force` | Replace files not managed by local-ai (a backup is kept). Also proceeds past a NOT_READY check and past drifted files during rollback. |
| `--no-rollback` | Keep partial changes on failure (debugging). Undo later with `local-ai rollback`. |
| `-c FILE`, `--config FILE` | Configuration file instead of `/etc/local-ai/config.yaml` |
| `--version` | Print the version |

Environment: `LOCAL_AI__<SECTION>__<KEY>=value` overrides a setting (for example
`LOCAL_AI__MONITORING__AGENT_PORT=9465`). `LOCAL_AI_ROOT=/dir` relocates every path (tests,
containers). `LOCAL_AI_TOKEN_FILE` selects the client token file.

## 2. Tasks

### 2.1 Check the machine

| Task | Command | Root |
|---|---|---|
| One-screen summary | `local-ai system detect` | no |
| Full inventory | `local-ai system inventory` | no |
| One inventory section | `local-ai system inventory -s gpu` (`platform`, `os`, `cpu`, `memory`, `accelerators`, `storage`, `network`, `software`, `config`) | no |
| Readiness verdict | `local-ai system check` (exit 0, 14 or 4) | no |

### 2.2 Install and roll back

See [installation.md](../installation/installation.md) for every `install` option.

```bash
sudo local-ai --dry-run install --models Qwen/Qwen3-8B-GGUF   # plan only
sudo local-ai install --models Qwen/Qwen3-8B-GGUF             # questions, plan, confirm, apply
local-ai rollback --list                                       # journaled operations
sudo local-ai rollback 20261215T101500Z-3fa9c1                 # undo one committed operation
```

### 2.3 Models

| Task | Command |
|---|---|
| List the catalog | `local-ai models list [--category C]` |
| List installed models | `local-ai models list --installed` |
| Search Hugging Face (not curated) | `local-ai models search QUERY [--limit N] [--all-formats]` |
| Refresh catalog facts | `sudo local-ai models refresh [IDS...]` (`--dry-run` shows the changes) |
| Inspect provenance and memory estimate | `local-ai models inspect ID [--quant Q] [--context N] [--parallel N] [--vram-gib G] [--ram-gib G]` |
| Install (pinned, verified) | `sudo local-ai models install ID [--quant Q] [--file GLOB] [--revision SHA] [--source hf\|ollama]` |
| Verify installed files | `local-ai models verify [ID]` (exit 10 on mismatch) |
| Install the newest revision next to the current one | `sudo local-ai models update ID` |
| Serve a model or revision (reconfigure, restart, health check, rollback) | `sudo local-ai models switch ID [--revision SHA] [--runtime NAME] [--health-timeout S] [--lock-only]` |
| Remove | `sudo local-ai models remove ID [--revision SHA]` |

`models switch` is the same use case as the web console switch
([security.md §4](../architecture/security.md#4-web-console-login-and-model-switch-in-progress)).
It runs one transaction (`models-switch-RUNTIME`) with these steps:

1. Activates the revision in `models.lock`.
2. If the model is not yet served by that runtime, replaces the runtime's
   `models.selected` entries in `config.yaml`.
3. Re-renders the runtime's model configuration: llama.cpp router presets, vLLM units, or
   an `ollama cp` alias.
4. Restarts the unit.
5. Waits for the health endpoint, then for `GET /v1/models` to list the model.

On timeout the command exits 8 and everything is rolled back, including a restart on the
previous configuration. Undo a successful switch with `local-ai rollback OP-ID`.
`--lock-only` keeps the old behavior: it flips the active revision without a reload.

### 2.4 Runtimes

`NAME` is `llama.cpp`, `vllm` or `ollama`.

| Task | Command |
|---|---|
| Supported and detected runtimes | `local-ai runtime list` |
| Status: installation, unit, port, health | `local-ai runtime status NAME` (exit 14 when degraded) |
| Start, stop, restart | `sudo local-ai runtime start\|stop\|restart NAME` |
| Logs (journalctl) | `local-ai runtime logs NAME [-n LINES]` |

### 2.5 Monitoring

| Task | Command |
|---|---|
| Which components answer | `local-ai monitoring status` |
| CPU, RAM, PSI, OOM, top processes | `local-ai monitoring resources [--watch S] [--count N] [--interval S]` |
| GPU: utilization, VRAM, temperature, power, ECC, processes | `local-ai monitoring gpu [--watch S]` |
| Network rates, errors, TCP states | `local-ai monitoring network [--watch S]` |
| Disk I/O, IOPS, await, PSI, filesystems | `local-ai monitoring storage [--watch S]` |
| One synthetic streaming probe (TTFT, ITL, tokens/s) | `local-ai monitoring probe --runtime llama.cpp --model M --token-file /etc/local-ai/tokens/api.token` |
| Normalized view of a runtime `/metrics` | `local-ai monitoring scrape --runtime llama.cpp` |
| Install or repair the stack | `sudo local-ai monitoring install [--components a,b] [--no-verify]` |

The agent (`local-ai monitoring agent --listen 127.0.0.1:9464`) is run by
`local-ai-agent.service`. You do not normally start it by hand.

### 2.6 Tuning

| Task | Command |
|---|---|
| Show applicable optimizations (read-only) | `local-ai tune plan [-p safe\|balanced\|max]` |
| Apply | `sudo local-ai tune apply [-p PROFILE] [--include ID] [--exclude ID]` |
| Applied, not applied or drifted | `local-ai tune status` |
| Revert | `sudo local-ai tune revert --ids ID` or `sudo local-ai tune revert --all` |
| Recommended runtime arguments (estimates) | `local-ai tune runtime-profile [--runtime R] [--model M]` |
| Pre-load model files into the page cache | `local-ai tune warmup [--path DIR]` |

Details: [performance-tuning.md](../administration/performance-tuning.md).

### 2.7 Clients (developer workstation)

| Task | Command |
|---|---|
| Known clients, installed version, support level | `local-ai clients list` |
| Probe the server APIs (conformance only) | `local-ai clients check-backend --url URL [--ca-file CA] [--model M]` |
| Generate or merge the client configuration and wrapper | `local-ai clients configure CLIENT --model M [--scope user\|project] [--print]` |
| Shell exports (token read with `$(cat FILE)`) | `local-ai clients env CLIENT --model M` |
| Smoke test: PASS, FAIL or SKIP | `local-ai clients test CLIENT [--prompt P] [--expect TEXT]` |
| Restore backups, remove generated files | `local-ai clients unconfigure CLIENT` |

Details: [docs/clients/README.md](../clients/README.md).

### 2.8 Web console (in progress)

The console is installed by the installer's web step (`--web-port`, `--web-domain`,
`--tls-mode`, `--admin-user`, `--admin-password-file`, or `--no-web`). From a browser, go to
`https://<domain>:9443/admin/`. Then:

| Task | Page |
|---|---|
| Dashboard, live values | `/admin/` |
| Hardware inventory, JSON or Markdown download | `/admin/inventory` |
| Install or remove models, catalog | `/admin/models`: full catalog (search by name, publisher, family or repo; every column sortable; publisher flag = country of its headquarters, informational). **Refresh catalog** refreshes the facts from the hubs and checks the installed models for new revisions: an update shows a badge and its changelog in a panel, applied from `/admin/components` |
| Start, stop, restart runtimes, switch the served model, edit whitelisted settings | `/admin/runtimes` |
| GPU usage, request usage | `/admin/gpu`, `/admin/usage` |
| Client configuration, API tokens | `/admin/clients` |
| CVE scan and SBOM | `/admin/security` |
| Background jobs | `/admin/jobs` |
| System logs, password | `/admin/system`, `/admin/settings` |

Console commands:

| Task | Command |
|---|---|
| Install or reconfigure the console (Caddy, TLS, units, admin) | `sudo local-ai web setup [--port N] [--domain NAME] [--tls-mode letsencrypt\|internal\|provided] [--acme-email E] [--acme-staging] [--cert PEM --key PEM] [--http-port N] [--extra-name NAME] [--admin-user U --admin-password-file F] [--caddy-source release-binary\|system] [--skip-verify]` |
| Configuration and service state (read-only) | `local-ai web status` |
| Create an administrator or change a password (prompted, never echoed) | `sudo local-ai web set-password --user U [--password-file F]` |
| Run the application (what `local-ai-web.service` executes) | `local-ai web serve [--dev] [--port N]` |

### 2.9 API front and security scans (in progress)

- `cli/api.py` defines `local-ai api serve | status | models | test` for the authenticated
  API front, but the group is not registered in `cli/main.py` yet. These commands are not
  available ([security.md §3](../architecture/security.md#3-authentication-and-tokens)).
- SBOM generation and CVE scanning are available only from the web console
  (`/admin/security`). There is no `local-ai security` command yet
  ([security.md §5](../architecture/security.md#5-sbom-and-cve-scanning-in-progress)).

### 2.10 Backup, uninstall, diagnosis

| Task | Command | Root |
|---|---|---|
| Archive configuration and state (SHA-256 manifest, 0600, retention) | `sudo local-ai backup create [--output DIR] [--include-models] [--encrypt-to AGE_RECIPIENT \| --gpg-recipient ID] [--exclude-secrets \| --i-understand-plaintext-secrets] [--keep N] [--dry-run] [--json]` | yes |
| List archives | `local-ai backup list [--dir DIR] [--json]` | no (reading `/var/backups` may need root) |
| Verify an archive (exit 10 on a mismatch or an unsafe member) | `local-ai backup verify FILE [--identity AGE_KEY] [--json]` | no |
| Restore (verified first, journaled, undo with `local-ai rollback`) | `sudo local-ai backup restore FILE [--only config\|tokens\|state\|runtime\|monitoring\|web\|models]... [--identity AGE_KEY] [--dry-run] [--json]` | yes |
| Remove components (managed files only, reverse order, journaled) | `sudo local-ai uninstall [--component web\|api\|monitoring\|runtime\|tuning\|all]... [--purge-models] [--purge-config] [--dry-run] [--json]` | yes |
| End-to-end diagnosis (read-only) | `local-ai doctor [--section S]... [--skip S]... [--json]` | no (root reads every log) |
| Test the tool itself on this host (no side effects) | `local-ai self-test [--only T]... [--json]` | no |

Notes on these commands:

- **Backup secrets.** Tokens and other secrets go only into an archive encrypted with `age`
  or `gpg`. A plaintext archive with secrets is refused (exit 2) unless you pass
  `--i-understand-plaintext-secrets`. `--exclude-secrets` writes a plaintext archive
  without them. Model weights are left out unless `--include-models`: they are pinned in
  `models.lock` and can be downloaded again.
- **Restore.** It refuses absolute paths, `..`, links that escape the tree and device
  files. Restoring tokens needs a critical confirmation.
- **Uninstall.** See
  [installation.md §7](../installation/installation.md#uninstall).
- **Doctor sections:** system, config, units, runtimes, api, monitoring, web, models
  (sizes only), disk, logs. Each item reports OK, WARN, FAIL or SKIP with a remediation.
  Exit 0 = OK, 14 = DEGRADED (a WARN), 1 = FAILED (a FAIL).
- **Self-test.** Covers imports, configuration loading, a transaction write/rollback cycle
  in a temporary root, console redaction, package-manager detection, the command runner,
  the loopback HTTP client, and NVML/amdsmi bindings when a GPU is present. Exit 0 when no
  test fails, 1 otherwise.

## 3. Exit codes

From `src/local_ai_infra/core/errors.py`. Exit codes are a stable public interface.

| Code | Name | Meaning | Typical reaction |
|---|---|---|---|
| 0 | OK | Success | — |
| 1 | FAILURE | Unclassified failure | Re-run with `--debug`, report a bug |
| 2 | USAGE | Invalid arguments or options | Fix the command line |
| 3 | UNSUPPORTED | Distribution, hardware, runtime or init system not supported | See [prerequisites](../installation/prerequisites.md) |
| 4 | PRECHECK | A pre-flight check failed; nothing was changed | `local-ai system check` |
| 5 | CONFIG | Invalid or conflicting configuration; nothing was changed | Fix `config.yaml` |
| 6 | APPLY | A change failed and was rolled back | Read the operation log |
| 7 | ROLLBACK | A change failed **and** its rollback failed | Manual action: journal + backups |
| 8 | VERIFY | Applied, but post-checks failed (rolled back unless `--no-rollback`) | Runtime logs |
| 9 | NETWORK | Download or API call failed | Connectivity, proxy, mirror |
| 10 | INTEGRITY | Checksum, digest or signature mismatch | Do not override; investigate |
| 11 | RESOURCES | Not enough disk, RAM or VRAM | Free space or choose a smaller model |
| 12 | PERMISSION | Root or file permissions missing | `sudo` |
| 13 | CONFLICT | File not written by local-ai, or edited since | Review, then `--force` |
| 14 | DEGRADED | Completed with warnings | Read the `[WARN]` lines |
| 15 | ABORTED | Operator declined a confirmation | — |
| 130 | INTERRUPTED | SIGINT/SIGTERM; in-flight changes rolled back | Re-run |

## 4. JSON mode for automation

With `--json`, the result is one JSON document on stdout. The exit code carries the outcome.

```bash
# Readiness verdict and failing checks
local-ai --json system check | jq -r '.verdict'
local-ai --json system check | jq -r '.checks[] | select(.status=="fail") | "\(.id): \(.remediation)"'

# Installed models with their pinned commit
local-ai --json models list --installed | jq -r '.models[] | "\(.id)\t\(.sha)"'

# Runtime health for a monitoring script
local-ai --json runtime status llama.cpp | jq -e '.running and .listening' >/dev/null || echo "llama.cpp down"

# Monitoring components that do not answer
local-ai --json monitoring status | jq -r '.components[] | select(.ok|not) | "\(.name): \(.detail)"'

# GPU memory use, one sample
local-ai --json monitoring gpu --count 1 | jq -r '.gpu.devices[] | "\(.index) \(.name) \(.memory_used_ratio)"'

# Optimizations proposed by the balanced profile
local-ai --json tune plan -p balanced | jq '.proposals'

# Install report: op-id, stages and warnings
sudo local-ai --json --yes install --models Qwen/Qwen3-8B-GGUF > report.json; rc=$?
jq -r '.op_id, (.stages[] | "\(.name) \(.status) \(.seconds)s"), .warnings[]' report.json
```

Main keys of the install report (`InstallReport.to_dict`): `ok`, `exit_code`, `op_id`,
`changed`, `readiness`, `stages`, `warnings`, `plan`, `endpoints`, `components`,
`requires_reboot`, `token_file`, `log_file`.
