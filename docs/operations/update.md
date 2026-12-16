# Updates, upgrades and rollback

This page covers how each part of a server is updated, how to verify the update, and how
to go back. There is no `local-ai upgrade` or self-update command. An update always means:
change the pins (by upgrading the tool) or the configuration, then re-run the idempotent
installer, which applies only the difference inside one journaled transaction.

Status: the mechanisms (idempotent installer, transactions, `local-ai rollback`, Ansible
`upgrade.yml`) are **Unit tested** or **In progress** (Ansible). No upgrade has been run on a
real host yet.

## 1. What is versioned where

| Component | Version source | How it changes |
|---|---|---|
| The tool | wheel installed in `/opt/local-ai/venv` (`local-ai --version`) | `pip install` of a newer wheel |
| llama.cpp, vLLM image, Ollama minimum | `config/runtime-versions.toml`, shipped inside the wheel (`local_ai_infra/_data/config`) | new tool version, then `local-ai install` |
| Prometheus, Alertmanager, exporters, Loki, Alloy, Grafana | `config/monitoring-versions.toml` (inside the wheel) | new tool version, then `local-ai monitoring install` or `local-ai install` |
| Caddy, htmx | `config/web-versions.toml` (inside the wheel) | new tool version, then the installer's web step |
| Ollama itself | operator-managed package | operator; the tool enforces version 0.35.0 or later |
| Models | `models.lock` (commit SHA per revision) | `models update`, then `models switch` |
| Catalog facts | `/var/lib/local-ai/catalog/catalog.json` | `models refresh` |
| OS, kernel, GPU driver | distribution | operator |

Each runtime and stack binary is installed under `/opt/local-ai/<component>/<version>`, and
a `current` symlink points to the active version. The old version directory stays on disk,
which makes a rollback a symlink switch plus a restart.

## 2. Single-server upgrade workflow

```mermaid
flowchart TD
    A(["Start"]) --> P1["Pre-check: local-ai doctor (exit 0 or 14)"]
    P1 --> H{"Healthy before the upgrade?"}
    H -->|no| FIX["Fix the current state first; never upgrade a broken host"]
    H -->|yes| B["Backup: local-ai backup create (see section 6)"]
    B --> REC["Record: local-ai --version, pip freeze, local-ai rollback --list"]
    REC --> U1["Upgrade the tool wheel in /opt/local-ai/venv"]
    U1 --> DRY["sudo local-ai --dry-run install: review new pins in the plan"]
    DRY --> APPLY["sudo local-ai install (same request); note the op-id"]
    APPLY --> RC{"exit code"}
    RC -->|"6, 8, 130"| AUTO["Transaction already rolled back automatically"]
    RC -->|7| MAN["Manual: journal + /var/backups/local-ai/OP-ID"]
    RC -->|"0 or 14"| V["Verify: runtime status, GET /v1/models, monitoring status, models verify"]
    V --> OK{"Healthy?"}
    OK -->|yes| DONE(["Done; keep the op-id"])
    OK -->|no| RB["sudo local-ai rollback OP-ID"]
    AUTO --> PREV["Reinstall the previous wheel"]
    RB --> PREV
    PREV --> V2["Verify again"]
```

Commands:

```bash
# 1. Pre-check and record
local-ai doctor; echo "exit $?"          # 0 OK, 14 DEGRADED, 1 FAILED: fix first
local-ai self-test
/opt/local-ai/venv/bin/local-ai --version
/opt/local-ai/venv/bin/pip freeze > /root/local-ai-freeze-$(date -u +%Y%m%dT%H%M%SZ).txt

# 2. Backup of configuration and state (the model weights are re-downloadable);
#    tokens only in an encrypted archive
sudo local-ai backup create --encrypt-to AGE_RECIPIENT     # or --exclude-secrets
local-ai backup verify /var/backups/local-ai/archives/local-ai-backup-UTC.tar.gz.age --identity KEY

# 3. Upgrade the tool, review, apply
sudo /opt/local-ai/venv/bin/pip install --upgrade 'local-ai-infra[nvidia,web]'   # or a release wheel (§2.1)
sudo local-ai --dry-run install
sudo local-ai --json install > /root/upgrade-report.json; echo "exit $?"
jq -r .op_id /root/upgrade-report.json
```

`local-ai install` restarts the services that run the tool's own code (`local-ai-api`,
`local-ai-web`, `local-ai-chat`, `local-ai-agent`) when the installed wheel differs from the
one recorded in `/var/lib/local-ai/tool-build.json` (version and digest of the wheel's
`RECORD`). `pip install` alone does not restart them: until `local-ai install` runs, they keep
serving the previous code.

For production, install wheels with hashes from a lock file (`pip install --require-hashes`),
as [dependencies.md §3.1](../installation/dependencies.md#31-the-tool) states.

### 2.1 Release wheels built from the reference git repository

A server runs a wheel built from **one commit** of the reference repository, never from a
working tree: what is deployed can then be traced, reproduced and compared.

```bash
# On the build machine, in a clone of the reference repository
git fetch --tags && git checkout v0.2.0          # or a branch / commit reviewed for release
scripts/build_release.py --ref v0.2.0            # default --ref HEAD, --out dist/release
#   dist/release/local_ai_infra-<version>-py3-none-any.whl
#   dist/release/SHA256SUMS
#   dist/release/<wheel>.build-info.json         commit, git describe, times, sha256

# On the server
sha256sum -c SHA256SUMS                          # in the directory holding the copied files
sudo /opt/local-ai/venv/bin/pip install --force-reinstall --no-deps ./local_ai_infra-*.whl
local-ai --version                               # local-ai 0.2.0 (commit v0.2.0, built ...)
sudo local-ai install ...                        # same answers as the first installation
```

The script exports the commit with `git archive` into an empty directory and builds there:
uncommitted or untracked files never enter the wheel (it warns when the working tree has
any). It writes `local_ai_infra/_build_info.json` into the export (commit, `git describe`,
commit time, build time, requested ref); `local-ai --version` prints it and `local-ai install`
records it in `/var/lib/local-ai/tool-build.json` (`git_commit`, `git_describe`, ...), next to
the wheel digest that triggers the restart of the tool services. A wheel built otherwise
(`uv build` in a working tree, a package index) has no build information: `--version` shows
the version alone.

`--no-deps` reuses the dependencies already in the virtual environment; when
`pyproject.toml` changed between the two commits, install without it (or from a lock file
with `--require-hashes`).

## 3. Component-specific updates

### 3.1 Runtimes

- **llama.cpp, vLLM.** The pinned version and checksums come from
  `config/runtime-versions.toml` in the installed wheel. Upgrade the tool, then run
  `sudo local-ai install`. The installer downloads and verifies the new asset, switches
  `/opt/local-ai/llama.cpp/current`, and restarts the unit only when its configuration or
  binary changed. An asset without a pinned SHA-256 is refused (exit 10) unless
  `--allow-unverified-download` is given. Do not use that option in production.
- **Ollama.** Upgrade it with the method you used to install it. Then run
  `sudo local-ai install --runtime ollama` to re-check the minimum version (0.35.0,
  CVE-2026-103663) and re-apply the hardening drop-in `ollama.service.d/50-local-ai.conf`.
- The schema accepts `runtimes.<name>.version`, but the runtime modules read the version
  from the pins file only. Changing that key has no effect today.

### 3.2 Monitoring stack

```bash
sudo local-ai --dry-run monitoring install      # new versions and checksums in the plan
sudo local-ai monitoring install                # or as part of: sudo local-ai install
local-ai monitoring status
```

Grafana is installed from the official tarball, not from a package repository. Security
updates therefore arrive only through a new pin in a new tool version
([monitoring architecture](../monitoring/architecture.md#12-ports-units-and-install-method)).

### 3.3 Models

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant M as local-ai models
    participant L as models.lock
    participant I as local-ai install
    participant R as Runtime
    Op->>M: sudo local-ai models refresh ID
    Op->>M: sudo local-ai models update ID
    M->>L: new revision installed next to the current one (current stays active)
    Op->>M: local-ai models verify ID
    Op->>M: sudo local-ai models switch ID --revision NEW_SHA
    M->>L: active revision = NEW_SHA (transaction models-switch-RUNTIME)
    M->>R: re-render model configuration, restart, health + GET /v1/models
    alt not healthy within --health-timeout
        M->>L: rollback: previous revision active again
        M->>R: restart on the previous configuration (exit 8)
    end
    Op->>M: sudo local-ai models remove ID --revision OLD_SHA (when satisfied)
```

From the web console, `/admin/runtimes/<name>/switch` runs the same shared use case
(`services/model_switch.py`) as a background job. Undo a successful switch with
`local-ai rollback OP-ID`.

### 3.4 Catalog

`sudo local-ai models refresh` refreshes all entries; `--dry-run` shows what would change. A
failure on one entry keeps that entry's previous facts. New seed entries shipped with a new
tool version are merged into the catalog when it is loaded.

### 3.5 OS packages, kernel and GPU driver

The tool does not update the OS. After an OS or driver update:

| Change | Impact | What to run |
|---|---|---|
| Kernel update | NVIDIA DKMS module must rebuild; Secure Boot needs signed modules | `local-ai system check` (checks `gpu.driver.*`, `secureboot`) |
| NVIDIA driver branch change | CUDA build of llama.cpp needs branch 580 or later; DCGM exporter compatibility | `local-ai system check`, `local-ai runtime status llama.cpp`, `local-ai monitoring gpu --count 1` |
| ROCm upgrade | gfx target support matrix | `local-ai system check` (`amd.gfx.*`) |
| Distribution major upgrade | Support tier can change; Python version changes (recreate the venv) | `local-ai system check`, then `sudo local-ai install` |
| Host optimizations reset by an upgrade (tuned profile, sysctl) | Drift | `local-ai tune status`, then `sudo local-ai tune apply` |

## 4. Rolling upgrade with Ansible

`ansible/playbooks/upgrade.yml` (status: **In progress**):

```mermaid
flowchart TD
    S(["ansible-playbook playbooks/upgrade.yml"]) --> G["Play 1: preflight gate on all hosts (any_errors_fatal), with the installed tool"]
    G --> B{"Next batch (localai_upgrade_serial, default 1 host)"}
    B --> HV["verify role: host must be healthy (localai_upgrade_require_healthy)"]
    HV --> REM["Read /var/lib/local-ai-ansible/tool.json: previous package"]
    REM --> BK["backup role: archive in /var/backups/local-ai-ansible"]
    BK --> T["tool role: new wheel"]
    T --> CF["config role: config.yaml"]
    CF --> SV["server role: local-ai install, op-id recorded"]
    SV --> VF["verify role, fail on error"]
    VF -->|ok| B
    VF -->|failed| RS["rescue: local-ai rollback OP-ID; pip reinstall of the previous package; verify report; host marked failed"]
    SV -->|failed| RS
    T -->|failed| RS
    RS --> MF{"max_fail_percentage exceeded? (default 0)"}
    MF -->|yes| STOP(["Rollout stops"])
    MF -->|no| B
    B -->|"no more hosts"| END(["Done"])
```

```bash
ansible-playbook -i inventories/example/hosts.yml playbooks/upgrade.yml \
    -e localai_upgrade_serial=1 -e localai_upgrade_max_fail_percentage=0
```

## 5. Rollback procedures

| Situation | Procedure |
|---|---|
| A command failed | Nothing to do. The transaction rolled back automatically (exit 6, 8 or 130). |
| Exit 7 (rollback failed) | Read `/var/lib/local-ai/journal/<op-id>.json`, restore from `/var/backups/local-ai/<op-id>/`, re-run `local-ai install`. |
| A committed operation must be undone | `local-ai rollback --list`, then `sudo local-ai rollback <op-id>`. Files changed since the operation are refused unless `--force`. |
| A bad tool version | Reinstall the previous wheel recorded in section 2, then `sudo local-ai install`. |
| Fleet | `ansible-playbook playbooks/rollback.yml -l HOST -e localai_rollback_op_id=OP -e localai_rollback_confirm=OP` (`OP=last-install` uses the op-id of the last `deploy.yml`) |

```mermaid
flowchart LR
    L["local-ai rollback OP-ID"] --> J["Load journal OP-ID.json"]
    J --> R["Replay actions in reverse inside a new transaction rollback"]
    R --> W{"Action kind"}
    W -->|write_file| W1["Backup present: restore it. No backup: remove the file"]
    W -->|remove_file| W2["Restore the backup"]
    W -->|mkdir| W3["Remove if empty"]
    W -->|run| W4["Run the recorded undo argv, e.g. systemctl disable --now"]
    W -->|custom| W5["Reported as manual action (e.g. current symlink switch)"]
    W1 --> D{"File digest still the one local-ai wrote?"}
    D -->|no| SK["Skipped unless --force"]
```

A rollback never removes distribution packages or pulled container images. Model files
placed in the store by `models install` are registered as in-process (`custom`) undo steps.
They are undone automatically when the install itself fails, but `local-ai rollback`
reports them as *manual action*. Use `local-ai models remove` for those files.

## 6. Backups

| Backup | Created by | Content |
|---|---|---|
| `/var/backups/local-ai/<op-id>/` | every transaction, automatically | each file replaced by that operation (0600) |
| `/var/backups/local-ai-ansible/local-ai-<host>-<UTC>.tar.gz` | Ansible `backup.yml` or `upgrade.yml` | `/etc/local-ai`, the journal, `models.lock`, `/var/lib/local-ai-ansible`. The archive contains tokens (0600 root). Retention `localai_backup_keep` (10). |
| `/var/backups/local-ai/archives/local-ai-backup-<UTC>.tar.gz[.age\|.gpg]` | `local-ai backup create` | `/etc/local-ai`, `/var/lib/local-ai` state (lock, catalog, journal, managed files, security results), runtime/monitoring/web configs and `local-ai*` units, Grafana provisioning. `MANIFEST.json` lists the SHA-256 of every file. Secrets only when encrypted (age/gpg). Mode 0600, retention `--keep N` (10). Check with `local-ai backup verify`, restore with `local-ai backup restore` (journaled). |

**Web chat.** Category `chat` covers `/etc/local-ai/chat` (users.json, links.json and
mfa.json are secrets), the chat units, the Caddy site and `/var/lib/local-ai/chat`. The
SQLite history is copied with SQLite's online backup API, so it stays consistent while
`local-ai-chat.service` runs. The Open WebUI / LibreChat (and MongoDB) units are stopped for
the duration of the archive and started again afterwards, even on error (`--dry-run` lists
them). `/etc/local-ai/smtp.yaml`, `secrets/smtp.password` and the console's
`web/admins-mfa.json` are included (secrets only in encrypted archives). On restore,
`users.json` and `tokens/api-tokens.json` always come back together (personal tokens reference
their owner), even with `--only chat` or `--only tokens`; secrets are written 0600
(`users.json` 0640) and the files the console and chat service write are returned to the
`local-ai` account.

The model weights are not backed up. They are pinned by commit SHA in `models.lock`, can be
downloaded again with `local-ai models install ID --revision SHA`, and are re-verified
against the recorded SHA-256 values.

### Web chat upgrade

`local-ai install` keeps the configured front end (`chat.frontend`) and re-plans it: a new tool
release with a new pinned image digest (`config/chat-frontends.toml`) pulls the new image and
restarts the unit; otherwise nothing changes. Take a `local-ai backup create` first (chat
history and front-end data). After the upgrade, check `local-ai doctor` (section `chat`) and
`local-ai self-test --only chat`.

## 7. Verification after an update

```bash
local-ai --version
local-ai --json doctor | jq -r .verdict                # OK, DEGRADED or FAILED
local-ai --json system check | jq -r .verdict
local-ai runtime status llama.cpp                      # exit 0, or 14 when degraded
curl -fsS -H "Authorization: Bearer $(sudo cat /etc/local-ai/tokens/api.token)" \
     http://127.0.0.1:9931/v1/models | jq -r '.data[].id'
local-ai monitoring status
local-ai models verify
local-ai tune status
local-ai rollback --list | head
```

With Ansible: `ansible-playbook playbooks/verify.yml`. It is read-only and writes
`reports/<host>/verify.{json,md}` and `fleet-verify.{json,md}`.
