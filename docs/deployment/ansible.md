# Deploying local-ai-infra with Ansible

| | |
|---|---|
| Scope | `ansible/` (collection `localai.infra`, playbooks, example inventory), `tests/iac/` |
| Status | **Integration tested in containers** (Debian 13, Rocky Linux 9, Ubuntu 24.04), with the limits listed in [What containers cannot prove](#what-containers-cannot-prove). Not yet run against a real host with systemd. |
| Verified | 2026-12-15: ansible-core 2.22.1, ansible-lint 26.11.1 (production profile), Molecule 26.12.0, molecule-plugins 26.11.0, community.general 14.1.0 |

## 1. Architecture: Ansible orchestrates the tool

`local-ai` already knows how to install itself safely. Its installer checks the host, shows a
plan, applies it in one journaled transaction with backups, verifies the result, and rolls
back on failure (exit code 6) or on SIGINT/SIGTERM (130). `local-ai rollback OP_ID` replays
any committed operation backwards. Ansible does **not** do any of this again. If Ansible
templated systemd units or downloaded runtimes itself, there would be two sources of truth
that drift apart, and the tool's rollback journal would know nothing about the changes.

Ansible owns what the tool cannot do on its own:

| Concern | Owner | How |
|---|---|---|
| Fleet, batches, gates, reports | Ansible | inventory, `serial`, `max_fail_percentage`, `any_errors_fatal`, controller reports |
| Python >= 3.11, venv, the tool itself | Ansible (`tool`) | distro packages (Debian 12+, Ubuntu 24.04+, EL9 `python3.12`, EL10) or a pinned uv release (sha256); wheel from the controller or a pinned artifact URL + sha256 |
| `/etc/local-ai/config.yaml` | Ansible (`config`) | rendered from typed variables, validated by the **tool's own pydantic schema** before it replaces the file (`template` + `validate:`), `diff` and backup supported |
| Secrets | Ansible Vault -> files 0600 root:root | admin password file, HF token; tasks are `no_log`; values never on a command line |
| Service account | Ansible (`config`) | created with the installer's own properties, so `/etc/local-ai` gets its group on the first run |
| Packages, runtimes, units, models, monitoring stack, web console, tuning | **the tool** | `local-ai --json install` and the day-2 commands |
| Transactions, backups, rollback | **the tool** | journal under `/var/lib/local-ai/journal`; Ansible only calls `local-ai rollback` |
| `changed` / `failed` | Ansible, from the tool's output | JSON report (`changed`, `op_id`, `plan`) and documented exit codes |

### 1.1 How a tool run becomes `changed` / `failed`

Every call uses `--json`. The tool prints one JSON document on stdout and its human output on
stderr. The filter `localai.infra.cli_json` parses it and never raises: unparsable output
becomes `{"ok": false, "parse_error": ...}`, and the task then fails with a clear message.

| Command | `changed` when | `failed` when |
|---|---|---|
| `local-ai install` | apply: report `changed: true`. Check mode: the dry-run plan has an item whose `action` is not `unchanged`. Explicit `localai_install_mode: dry-run`: never changed. | exit code not in `[0, 14]` (`[0]` if `localai_warning_is_failure`). The message names the code and says "rolled back" for 6/130 and "ROLLBACK FAILED" for 7. |
| `models install/remove` | `installed` is not null / `removed` is not empty | non-zero exit |
| `tune apply/revert` | `applied` / `reverted` is not empty | non-zero exit; `tune status` 14 = drift (a warning unless `localai_tuning_drift_is_failure`) |
| `monitoring install`, `web setup` | a **new journal entry with at least one action** (`rollback --list` before and after, filter `new_operations`), because these commands do not report `changed` | exit code |
| `clients configure` | a planned file whose `action` is not `unchanged` | non-zero exit |
| `system check` | never (read-only) | 0 pass, 14 warn, 4 fail. Failed check ids can be waived one by one (`localai_preflight_waived_checks`); a waived check is still reported. |

Exit codes come from `src/local_ai_infra/core/errors.py`: 0 OK, 2 USAGE, 3 UNSUPPORTED,
4 PRECHECK, 5 CONFIG, 6 APPLY (rolled back), 7 ROLLBACK failed, 8 VERIFY, 9 NETWORK,
10 INTEGRITY, 11 RESOURCES, 12 PERMISSION, 13 CONFLICT, 14 DEGRADED, 15 ABORTED,
130 INTERRUPTED.

### 1.2 Check mode and diff

* `--check` maps to `local-ai --dry-run`: the tool plans and reports, but changes nothing.
  The install task runs with `check_mode: false` so that the tool, not Ansible, decides what
  a dry-run shows.
* `--diff` shows the `config.yaml` change. The template module validates the new content
  with the tool's schema before replacing the file and keeps a backup (`backup: true`).

### 1.3 Relocated root

`localai_root` (default `/`) is passed as `LOCAL_AI_ROOT`. With a relocated root (for image
builds and the container tests) every file the tool writes lands under that directory, and
the tool needs only the `systemctl` binary, not a running systemd. The readiness report
(`system check`) always probes the real host, because `/proc` and `/sys` are not relocated.

## 2. Layout

```
ansible/
  ansible.cfg                  collections_path, fact cache, profile_tasks
  requirements.yml             community.general==14.1.0 (archive in role backup)
  .ansible-lint, .yamllint     production profile; 160-column YAML
  collections/ansible_collections/localai/infra/
    galaxy.yml, meta/runtime.yml (requires_ansible >= 2.18), README.md, CHANGELOG.md
    plugins/filter/localai.py  cli_json, install_changes, ss_listeners, exposure_violations,
                               check_summary, mount_for, runtime_endpoint, http_check,
                               missing_headers, new_operations, prune
    roles/<role>/{meta/argument_specs.yml, meta/main.yml, defaults, vars, tasks, templates, files, README.md}
  playbooks/   site, preflight, deploy, verify, models, tune, monitoring, webconsole,
               clients, backup, rollback, upgrade, uninstall
  inventories/example/         hosts.yml, group_vars/{all,localai_servers,localai_workstations}
tests/iac/
  run.sh, requirements.txt, requirements.yml, pytest.ini, gen_vars_doc.py
  unit/test_filters.py         filter plugin unit tests
  contract/contract.yml        argument specs and template vs tool schema contract
  molecule/{default,failure,shared}
```

**Why a collection rather than standalone roles:** it gives one namespace (`localai.infra.*`),
FQCN references, a filter plugin shipped with the roles, one version number, and it can be
built (`ansible-galaxy collection build`) and installed elsewhere. The collection lives in the
repository, so the roles and the tool they drive change together. Playbooks stay outside the
collection, next to the inventory that operators copy and adapt.

**Variable prefix:** every variable starts with `localai_`. ansible-lint's
`var-naming[no-role-prefix]` sub-rule (role-name prefix) is skipped on purpose, because several
roles share the same inventory-level variables (`localai_runtimes`, `localai_web_*`, paths). A
per-role prefix cannot express that. This is the only rule skipped, together with
`galaxy[no-repository]` (the collection is not published).

## 3. Quick start

```bash
# Controller (Python >= 3.13 for ansible-core 2.22)
uv venv -p 3.13 ~/.venvs/ansible && uv pip install -p ~/.venvs/ansible ansible-core==2.22.1
cd ansible && ansible-galaxy collection install -r requirements.yml

# The tool's wheel (see section 9: build from a clean copy until .gitignore is fixed)
uv build --wheel --out-dir ../dist

cp -r inventories/example inventories/prod        # adapt hosts and group_vars
cp inventories/prod/group_vars/all/vault.yml.example inventories/prod/group_vars/all/vault.yml
ansible-vault encrypt inventories/prod/group_vars/all/vault.yml

ansible-playbook -i inventories/prod playbooks/preflight.yml --ask-vault-pass   # fleet readiness, reports
ansible-playbook -i inventories/prod playbooks/deploy.yml --check --diff         # dry-run plan
ansible-playbook -i inventories/prod playbooks/deploy.yml --ask-vault-pass       # install
ansible-playbook -i inventories/prod playbooks/verify.yml                        # deep checks, read-only
```

Reports go to `ansible/reports/` (`localai_report_dir`): `<host>/preflight.{json,md}`,
`<host>/verify.{json,md}`, `fleet-preflight.{json,md}` and `fleet-verify.{json,md}`.

## 4. Vault and secrets

| Secret | Variable (vault) | Written to | Read by |
|---|---|---|---|
| Console admin password | `vault_localai_web_admin_password` -> `localai_web_admin_password` | `/etc/local-ai/ansible/admin-password` (0600 root:root, dir 0700) | `install --admin-password-file` / `web setup --admin-password-file` |
| Hugging Face token | `vault_localai_hf_token` -> `localai_hf_token` | `/etc/local-ai/tokens/hf_token` (0600 root:root) | `local-ai models` |
| API token | generated by the tool | `/etc/local-ai/tokens/api.token` (0600) | runtimes, clients (role `clients` copies it with `no_log`) |

The ACME e-mail is not a secret (`localai_web_acme_email`). Rules: secret variables are
declared `no_log` in the argument specs, every task that handles them is `no_log: true`, and
no secret ever appears on a command line (only file paths). The verify role then checks that
no secret value appears in logs, journals or Ansible state: it uses the secret files as grep
pattern files (`grep -rlF -f <file>`), so the values are never on a command line. Molecule
also searches its own output and the controller reports for the test secrets.

## 5. Playbooks

| Playbook | Hosts | Changes | Notes |
|---|---|---|---|
| `preflight.yml` | servers | installs the CLI only | `any_errors_fatal`; host checks + `system check`; per-host and fleet reports |
| `deploy.yml` | servers | yes | preflight gate, then `serial` batches: `config` + `server`, then `verify.yml` |
| `site.yml` | all | yes | `deploy.yml` + `clients.yml` |
| `verify.yml` | servers | **no** | deep read-only checks (section 7), safe with `--check` |
| `models.yml` | servers | yes | `config` (models.selected) -> `models` (download/remove/switch) -> `server` (runtime reconfiguration) |
| `tune.yml` | servers | yes | `tune apply` / `tune revert` (`localai_tuning_action`), drift report |
| `monitoring.yml` | servers | yes | `monitoring install` (repair or re-install) |
| `webconsole.yml` | servers | yes | `web setup` (domain, TLS mode, port, admin) |
| `clients.yml` | workstations | user files | tool + `clients configure` for each client in `localai_clients_configure` |
| `backup.yml` | servers | archive | `/etc/local-ai`, journal, `models.lock`, Ansible state -> `/var/backups/local-ai-ansible/*.tar.gz` (0600, retention) |
| `rollback.yml` | servers | yes | needs `localai_rollback_op_id` **and** `localai_rollback_confirm` (the same value); `last-install` = the id recorded by `deploy.yml`; `serial: 1`; verify afterwards |
| `upgrade.yml` | servers | yes | rolling upgrade (section 6) |
| `uninstall.yml` | servers | yes | needs `localai_uninstall_confirm=<inventory hostname>`; journal rollback of the install, Ansible-owned files removed; data kept unless `localai_uninstall_purge=true` |

## 6. Rolling upgrade and rollback

`upgrade.yml`:

1. **Gate (whole fleet, no change).** Host prerequisites and the readiness report, with
   `any_errors_fatal`.
2. **Per batch** (`serial: localai_upgrade_serial`, default 1; `max_fail_percentage:
   localai_upgrade_max_fail_percentage`, default 0, so the first failure stops the rollout):
   1. `verify` must pass on the current version (`localai_upgrade_require_healthy`);
   2. the package installed now is read from `/var/lib/local-ai-ansible/tool.json`;
   3. `backup`;
   4. `block`: new wheel (`tool`) -> `config` -> `local-ai install` -> `verify`;
   5. `rescue`: `local-ai rollback <op_id committed by this run>` (when the install committed
      one; a failed install was already rolled back by the tool), the previous package
      reinstalled with `pip --force-reinstall`, a verify report, then the host is marked failed.

Manual rollback of any operation: `local-ai rollback --list` (or the journal in the verify
report), then

```bash
ansible-playbook playbooks/rollback.yml -l ai-node-01 \
  -e localai_rollback_op_id=20261215T101500Z-1a2b3c -e localai_rollback_confirm=20261215T101500Z-1a2b3c
```

The tool never overwrites a file that changed after the operation (digest check). Undo
steps it cannot replay are listed as `manual` and printed as **MANUAL ACTION REQUIRED**.

## 7. Deep verification (`verify.yml`)

All checks are read-only. Each one yields `pass` / `warn` / `fail` / `skip` with a detail.
The verdict is `FAILED` when any check fails (or warns, with `localai_warning_is_failure`).

| Check | How |
|---|---|
| `tool.version` | `local-ai --version` (and `localai_verify_tool_version`) |
| `config.schema` | `localai_config_check.py validate` with the venv interpreter (the installed schema) |
| `readiness.system-check` | `local-ai --json system check` (0/14/4; waived ids reported) |
| `journal.operations` | `local-ai --json rollback --list` |
| `perm <path>` | owner, group, mode of `/etc/local-ai` (0750 root:local-ai), `config.yaml` (0640), tokens (0700/0600), Ansible secrets (0700/0600), state and log dirs, venv, checker |
| `journal.present`, `logs.present`, `backups.present`, `backups.age` | journal files, operation logs, tool backups, Ansible archives (max age optional) |
| `secrets.absent-from-logs <file>` | `grep -rlF -f <secret file>` over logs, journal and Ansible state |
| `network.loopback-only` | `ss -H -ltn` parsed; runtime ports, stack ports, agent, console app and API front (unless `allow_lan`) must be bound on loopback only |
| `runtime.health <rt>` | `/health` (llama.cpp, vLLM), `/api/version` (Ollama) |
| `api.v1-models-with-token` / `...-without-token-refused` | `/v1/models` with the bearer token (200) and without it (401/403) |
| `monitoring.ready <c>` | Prometheus/Alertmanager/Alloy `/-/ready`, Loki `/ready`, Grafana `/api/health` |
| `monitoring.prometheus-targets` | `/api/v1/targets`: every active target `up` |
| `logs.shipping-loki` | Loki `query_range` for `{job="local-ai-ops"}` over 24 h must return streams (journal/files -> Alloy -> Loki end to end) |
| `web.https`, `web.security-headers`, `web.certificate-expiry` | `https://<domain or localhost>:<public_port>/admin/` (settings read from `/etc/local-ai/web.yaml`); HSTS, nosniff, `X-Frame-Options: DENY`, CSP, Referrer-Policy; `openssl x509 -checkend` >= `localai_verify_cert_min_days` |
| `models.integrity` (opt-in) | `local-ai models verify` (re-hash; slow) |

Services are probed only where they can run (systemd as PID 1 and the real root). Elsewhere
a single `services` check is reported as `skip` with the reason, never as `pass`.

## 8. Test pyramid

`tests/iac/run.sh` runs everything. `run.sh static` runs the checks without containers and
`run.sh molecule` runs Molecule only. The exit status is non-zero on any failure.

| Level | What it proves | What it does **not** prove |
|---|---|---|
| yamllint, ansible-lint `production` (0 violations), `--syntax-check` of 13 playbooks | YAML hygiene, FQCNs, no `shell`, `no_log`/`changed_when` discipline, valid playbook structure | behavior |
| Unit tests (`unit/test_filters.py`) | parsing of the tool's JSON, `ss` output, HTTP results, journal diffs, verdict logic | that the tool emits these formats tomorrow (the contract and Molecule levels catch that) |
| Contract (`contract/contract.yml`) | the example inventory satisfies every argument spec; 15 invalid inputs are rejected by the specs; `config.yaml` rendered from the inventory and from a full option set is accepted by **the built wheel's schema**; a value only the schema can catch (bad IP, bad retention) is rejected (exit 5) | anything on a target host |
| Molecule `default` (Debian 13, Rocky 9, Ubuntu 24.04) | the real `deploy.yml` converges: Python provisioning per distribution, venv, wheel + `[web]` extra, service account, `config.yaml` (0640 root:local-ai) validated by the installed schema, secrets 0600, preflight gate and reports, `local-ai install` in **dry-run** under a relocated root with its JSON parsed, verify report; **idempotence** (second run: `changed=0`); verify: modes and owners, effective settings, `system check` JSON, the install plan includes the systemd unit, token and runtime, the dry-run created no tool state, secrets absent from the managed tree, Ansible state and reports | that units start, runtimes answer, the stack ingests logs, TLS works (no systemd; see below) |
| Molecule `failure` (Debian 13) | invalid runtime name -> rejected by the argument specs; unknown key and invalid IP -> rejected by the tool's schema in `template validate`; `config.yaml` checksum unchanged. A **real** install (llama.cpp downloaded and unpacked, unit written) fails at `systemctl daemon-reload`: Ansible reports exit 6, and the tool's rollback leaves no unit, runtime, token, model or cache directory, with the journal entry `rolled-back` | rollback of a failure later in the pipeline (models, monitoring, web) |
| `verify.yml` on a real host | services, API with and without token, Prometheus targets, Loki ingestion, console TLS, certificate and headers, exposure | not run by `run.sh` (needs a real host) |

### What containers cannot prove

The Molecule containers run `sleep infinity` as PID 1, not systemd, and have no GPU. So:
`local-ai install` runs with `--dry-run` in `default`; the units are planned but never
started; runtime health, `/v1/models`, the monitoring stack, log shipping to Loki and the
HTTPS console are reported as `skip` by verify. The tool's readiness check fails on its
`systemd` check in containers; the scenarios waive exactly that id
(`localai_preflight_waived_checks: [systemd]`), and the reports still show it. Real-host
validation remains to do: run `deploy.yml` and `verify.yml` on a systemd VM or host
(PROGRESS.md: "Production validated" is not claimed).

## 9. Known issues found by these tests (2026-12-15)

* **The wheel built from the repository lacked `local_ai_infra.models`.** Hatch honors
  `.gitignore`, and its `models/` pattern also matches `src/local_ai_infra/models/`. `run.sh`
  builds from a copy without `.gitignore`. The fix belongs in the repository: anchor the
  pattern (`/models/`) or set `[tool.hatch.build] ignore-vcs = true`.
* The web console needs the `web` extra (`argon2-cffi`, `fastapi`...). The tool role installs
  `localai_tool_extras: [web]` by default.

## 10. CI examples

GitHub Actions:

```yaml
name: iac
on: [push, pull_request]
jobs:
  iac:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v6
      - name: Static checks, unit and contract tests
        run: tests/iac/run.sh static
      - name: Molecule (Docker)
        run: tests/iac/run.sh molecule
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: iac-reports
          path: |
            tests/iac/.cache/logs/
            tests/iac/.cache/reports/
```

GitLab CI (Docker-in-Docker):

```yaml
iac:
  image: ghcr.io/astral-sh/uv:python3.13-bookworm
  services: [docker:27-dind]
  variables:
    DOCKER_HOST: tcp://docker:2375
    DOCKER_TLS_CERTDIR: ""
  before_script:
    - apt-get update -qq && apt-get install -y -qq docker.io
  script:
    - tests/iac/run.sh
  artifacts:
    when: always
    paths: [tests/iac/.cache/logs/, tests/iac/.cache/reports/]
```

## 11. Variable reference

Generated from each role's `meta/argument_specs.yml` by `python tests/iac/gen_vars_doc.py`.
`run.sh` fails if this section is out of date. Ansible validates these arguments before each
role runs: wrong types, unknown choices and missing required values fail before any task.

<!-- BEGIN GENERATED VARIABLES (tests/iac/gen_vars_doc.py) -->

#### `common`

Shared paths, CLI conventions and deployment model

Dependency of every other role. Holds the variables several roles share, validated once.

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_root` | path | `/` | Root of the tool's managed tree (LOCAL_AI_ROOT). `/` in production. A relocated root (image builds, container tests) receives every file the tool writes and only needs the systemctl binary. |
| `localai_install_dir` | path | `/opt/local-ai` | Directory of the tool's virtual environment, wheels and Ansible helper. |
| `localai_service_user` | str | `local-ai` | Service account (server.service_user), pattern `^[a-z_][a-z0-9_-]{0,31}$`. |
| `localai_service_group` | str | `local-ai` | Service group (server.service_group). |
| `localai_cli_environment` | dict | see defaults/main.yml | Environment of every local-ai invocation (LOCAL_AI_ROOT, NO_COLOR, LC_ALL). |
| `localai_warning_is_failure` | bool | `false` | Treat exit code 14 (DEGRADED, warnings) and warn checks as failures. |
| `localai_report_dir` | path | see defaults/main.yml | Controller directory receiving per-host and fleet reports (preflight, verify). |
| `localai_runtimes` | list[str] (`llama.cpp`, `vllm`, `ollama`) | `[llama.cpp]` | Runtimes to enable; the first one becomes runtimes.default. |
| `localai_models` | list[dict] | `[]` | Served models (models.selected). |
| `localai_models[].id` | str | **required** | Catalog id (`local-ai models list`). |
| `localai_models[].runtime` | str (`llama.cpp`, `vllm`, `ollama`) | see defaults/main.yml | Runtime serving the model (default runtime when absent). |
| `localai_models[].quantization` | str | see defaults/main.yml | Quantization, e.g. Q4_K_M. |
| `localai_models[].context_length` | int | see defaults/main.yml | Context length (>= 256). |
| `localai_models[].alias` | str | see defaults/main.yml | Name exposed through the API. |
| `localai_monitoring_install` | bool | `true` | Install the monitoring and logging stack (false = `install --no-monitoring`). |
| `localai_monitoring_components` | list[str] | `[]` | Subset of monitoring components (empty = the tool's plan). |
| `localai_web_enabled` | bool | `true` | Install the web administration console (false = `install --no-web`). |
| `localai_web_port` | int | see defaults/main.yml | HTTPS port of the console (tool default 9443). |
| `localai_web_domain` | str | `''` | Public DNS name of the console (required for letsencrypt). |
| `localai_web_tls_mode` | str (`letsencrypt`, `internal`, `provided`) | `internal` | Certificate source of the Caddy front. |
| `localai_web_acme_email` | str | `''` | ACME account e-mail (letsencrypt; not a secret). |
| `localai_web_tls_cert` | str | `''` | Certificate chain path on the host (provided mode). |
| `localai_web_tls_key` | str | `''` | Private key path on the host (provided mode). |
| `localai_web_admin_user` | str | `''` | Console administrator login (tool default when empty). |
| `localai_web_admin_password` | str | `""` (secret) | Console administrator password. Ansible Vault only; written 0600 and passed by file. Secret (no_log). |
| `localai_tuning_enabled` | bool | `true` | Let the installer apply host optimizations (false = `install --no-tuning`). |
| `localai_tuning_profile` | str (`safe`, `balanced`, `max`) | `balanced` | Optimization risk profile. |
| `localai_tuning_include` | list[str] | `[]` | Optimization ids to force. |
| `localai_tuning_exclude` | list[str] | `[]` | Optimization ids to skip. |

#### `common` (entry point `journal_snapshot`)

Snapshot of the operation journal (local-ai rollback --list)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_journal_snapshot_var` | str | **required** | Name of the fact receiving the list of journal entries. |

#### `preflight`

Host prerequisites and readiness report (read-only)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_preflight_supported_families` | list[str] | `[Debian, RedHat]` | Accepted ansible_facts.os_family values. |
| `localai_preflight_supported_architectures` | list[str] | `[x86_64, aarch64]` | Accepted CPU architectures. |
| `localai_preflight_min_memory_mb` | int | `7680` | Minimum RAM in MiB (below = warn). |
| `localai_preflight_min_free_gib` | int | `30` | Minimum free space per checked path (below = warn). |
| `localai_preflight_paths` | list[path] | `[/opt, /var]` | Paths whose filesystem free space is checked. |
| `localai_preflight_require_systemd` | bool | see defaults/main.yml | Fail without systemd as PID 1 (default true unless the root is relocated). |
| `localai_preflight_system_check` | bool | `true` | Run `local-ai --json system check` when the tool is installed. |
| `localai_preflight_waived_checks` | list[str] | `[]` | Ids of failing `local-ai system check` checks downgraded to warnings (e.g. systemd in containers). |
| `localai_preflight_fail_on_not_ready` | bool | `true` | Fail the host on a FAILED verdict. |
| `localai_preflight_write_reports` | bool | `true` | Write preflight.json/.md per host and the fleet summary on the controller. |

#### `tool`

Install the local-ai CLI in its own virtual environment

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_python_provider` | str (`distro`, `uv`) | `distro` | Source of the Python >= 3.11 interpreter (distribution packages or a pinned uv release). |
| `localai_python_min_version` | str | `'3.11'` | Minimum interpreter version (pyproject requires-python). |
| `localai_uv_version` | str | see defaults/main.yml | uv release used by the uv provider. |
| `localai_uv_sha256` | dict | see defaults/main.yml | sha256 of the uv tarball per architecture (x86_64, aarch64). |
| `localai_uv_url` | str | see defaults/main.yml | Download URL of the uv tarball. |
| `localai_uv_python_version` | str | `'3.12'` | Interpreter version installed by uv. |
| `localai_tool_source` | str (`local`, `url`, `index`) | `local` | Wheel built on the controller, pinned artifact URL (sha256 mandatory), or package index. |
| `localai_tool_wheel_path` | path | `''` | Controller path of the wheel (source local; `uv build --wheel`). |
| `localai_tool_wheel_url` | str | `''` | Artifact URL of the wheel (source url). |
| `localai_tool_wheel_sha256` | str | `''` | Expected sha256 of the wheel (mandatory for url, optional for local). |
| `localai_tool_version` | str | `''` | Expected `local-ai --version`; mandatory for source index. |
| `localai_tool_extras` | list[str] (`web`, `nvidia`) | `[web]` | Optional features installed with the wheel (web console, NVIDIA NVML). |
| `localai_pip_extra_args` | list[str] | `[]` | Extra pip arguments (e.g. --no-index --find-links DIR for air-gapped hosts). |
| `localai_pip_constraints` | str | `''` | Constraints file on the host (hash-pinned dependency set). |
| `localai_tool_cli_symlink` | str | `/usr/local/bin/local-ai` | Symlink to the CLI in PATH; empty disables it. |

#### `config`

Render /etc/local-ai/config.yaml and write secrets

Types and choices mirror the tool's pydantic schema (src/local_ai_infra/settings/).

The rendered file is then validated by that schema before it replaces the current one.

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_server` | dict | `{}` | server section. |
| `localai_server.bind_address` | str | see defaults/main.yml | Address of the authenticated API front (loopback by default, decision D-02). |
| `localai_server.api_port` | int | see defaults/main.yml | API front port (tool default 8443). |
| `localai_server.tls` | bool | see defaults/main.yml | TLS on the API front. |
| `localai_server.allow_lan` | bool | see defaults/main.yml | Explicit opt-in required to bind a non-loopback address. |
| `localai_runtime_settings` | dict | `{}` | Per-runtime sections, keyed like the schema. |
| `localai_runtime_settings.llama_cpp` | dict | see defaults/main.yml | runtimes.llama_cpp. |
| `localai_runtime_settings.llama_cpp.version` | str | see defaults/main.yml | Pinned upstream version (tool default when absent). |
| `localai_runtime_settings.llama_cpp.host` | str | see defaults/main.yml | Bind address (loopback). |
| `localai_runtime_settings.llama_cpp.port` | int | see defaults/main.yml | Port (upstream default 9931). |
| `localai_runtime_settings.llama_cpp.extra_args` | list[str] | see defaults/main.yml | Extra arguments (allowlisted by the tool). |
| `localai_runtime_settings.llama_cpp.install_method` | str (`release-binary`, `container`, `system-package`) | see defaults/main.yml | Installation method. |
| `localai_runtime_settings.llama_cpp.backend` | str (`auto`, `cpu`, `cuda`, `rocm`, `vulkan`, `sycl`) | see defaults/main.yml | Compute backend. |
| `localai_runtime_settings.llama_cpp.models_max` | int | see defaults/main.yml | Router mode, maximum loaded models (1-64). |
| `localai_runtime_settings.vllm` | dict | see defaults/main.yml | runtimes.vllm. |
| `localai_runtime_settings.vllm.version` | str | see defaults/main.yml | Pinned version. |
| `localai_runtime_settings.vllm.host` | str | see defaults/main.yml | Bind address. |
| `localai_runtime_settings.vllm.port` | int | see defaults/main.yml | Port (default 8000). |
| `localai_runtime_settings.vllm.extra_args` | list[str] | see defaults/main.yml | Extra arguments. |
| `localai_runtime_settings.vllm.install_method` | str (`container`, `venv`) | see defaults/main.yml | Installation method. |
| `localai_runtime_settings.vllm.gpu_memory_utilization` | float | see defaults/main.yml | Fraction of VRAM (0.1-1.0). |
| `localai_runtime_settings.ollama` | dict | see defaults/main.yml | runtimes.ollama. |
| `localai_runtime_settings.ollama.version` | str | see defaults/main.yml | Pinned version. |
| `localai_runtime_settings.ollama.host` | str | see defaults/main.yml | Bind address. |
| `localai_runtime_settings.ollama.port` | int | see defaults/main.yml | Port (default 11434). |
| `localai_runtime_settings.ollama.extra_args` | list[str] | see defaults/main.yml | Extra arguments. |
| `localai_runtime_settings.ollama.install_method` | str (`official-script`, `existing`, `container`) | see defaults/main.yml | Installation method. |
| `localai_runtime_settings.ollama.max_loaded_models` | int | see defaults/main.yml | Maximum loaded models (1-32). |
| `localai_runtime_settings.ollama.keep_alive` | str | see defaults/main.yml | Model keep-alive duration (e.g. 5m). |
| `localai_models_policy` | dict | `{}` | models section policy keys. |
| `localai_models_policy.hf_endpoint` | str | see defaults/main.yml | Hugging Face endpoint (mirror). |
| `localai_models_policy.min_free_disk_gib` | float | see defaults/main.yml | Refuse downloads leaving less free space. |
| `localai_models_policy.vram_safety_margin` | float | see defaults/main.yml | VRAM margin of the estimator (0-0.5). |
| `localai_monitoring` | dict | `{}` | monitoring section. |
| `localai_monitoring.enabled` | bool | see defaults/main.yml | Monitoring enabled. |
| `localai_monitoring.stack` | str (`prometheus-grafana`, `exporters-only`, `none`) | see defaults/main.yml | Stack variant. |
| `localai_monitoring.logs` | str (`loki-alloy`, `journald-only`) | see defaults/main.yml | Log pipeline. |
| `localai_monitoring.agent_port` | int | see defaults/main.yml | Metrics agent port (default 9464). |
| `localai_monitoring.agent_bind` | str | see defaults/main.yml | Metrics agent address. |
| `localai_monitoring.allow_non_loopback` | bool | see defaults/main.yml | Opt-in for non-loopback listeners. |
| `localai_monitoring.probe_interval_seconds` | int | see defaults/main.yml | Synthetic probe interval (>= 30). |
| `localai_monitoring.probe_max_tokens` | int | see defaults/main.yml | Tokens per synthetic probe. |
| `localai_monitoring.node_exporter` | bool | see defaults/main.yml | Install node_exporter. |
| `localai_monitoring.gpu_exporter` | str (`auto`, `dcgm`, `amd`, `none`) | see defaults/main.yml | GPU exporter. |
| `localai_monitoring.smartctl_exporter` | bool | see defaults/main.yml | Install smartctl_exporter. |
| `localai_monitoring.prometheus_retention` | str | see defaults/main.yml | Prometheus retention (e.g. 30d). |
| `localai_monitoring.loki_retention` | str | see defaults/main.yml | Loki retention in hours (e.g. 744h). |
| `localai_security` | dict | `{}` | security section. |
| `localai_security.require_token` | bool | see defaults/main.yml | Bearer token required on every API call. |
| `localai_security.allow_pickle` | list[str] | see defaults/main.yml | repo@sha exceptions to the pickle ban. |
| `localai_security.allow_remote_code` | list[str] | see defaults/main.yml | repo@sha exceptions to the trust_remote_code ban. |
| `localai_security.enforce_min_versions` | bool | see defaults/main.yml | Enforce CVE-driven minimum runtime versions. |
| `localai_security.token_bytes` | int | see defaults/main.yml | Token entropy in bytes (24-128). |
| `localai_clients` | dict | `{}` | clients section. |
| `localai_clients.base_url` | str | see defaults/main.yml | Public URL clients use. |
| `localai_clients.default_model` | str | see defaults/main.yml | Default served model for generated client configs. |
| `localai_clients.max_context_tokens` | int | see defaults/main.yml | Context limit advertised to clients (>= 1024). |
| `localai_config_extra` | dict | `{}` | Deep-merged last; for schema keys this role does not know yet. Still validated by the tool. |
| `localai_manage_service_account` | bool | `true` | Create the service user and group before the tool runs. |
| `localai_hf_token` | str | `""` (secret) | Hugging Face token (Ansible Vault). Written 0600 to /etc/local-ai/tokens/hf_token. Secret (no_log). |

#### `config` (entry point `render`)

Render config.yaml to a local file (no host change)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_config_render_dest` | path | **required** | Destination of the rendered file. |

#### `server`

Run local-ai install (check, plan, apply, verify, rollback on failure)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_install_mode` | str (`apply`, `dry-run`) | `apply` | dry-run runs `local-ai --dry-run install` and never reports changed. Check mode forces dry-run. |
| `localai_install_skip_check` | bool | see defaults/main.yml | Pass --skip-check (default true only with a relocated root). |
| `localai_install_allow_unsupported` | bool | `false` | Pass --allow-unsupported (Tier 3 distributions). |
| `localai_install_skip_packages` | bool | `false` | Pass --skip-packages (distribution packages managed elsewhere). |
| `localai_install_allow_unverified_download` | bool | `false` | Pass --allow-unverified-download (not recommended). |
| `localai_install_force` | bool | `false` | Global --force (replace files not managed by local-ai; backups kept). |
| `localai_install_extra_args` | list[str] | `[]` | Extra install options appended verbatim (new tool options). |
| `localai_install_timeout` | int | `7200` | Seconds before Ansible stops waiting for the install. |
| `localai_install_poll` | int | `10` | Polling interval of the asynchronous install, in seconds. |

#### `models`

Install, remove and switch models with local-ai models

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_models_install_missing` | bool | `true` | Download models of localai_models that are not installed. |
| `localai_models_absent` | list[str] | `[]` | Catalog ids to remove (all revisions). |
| `localai_models_switch` | list[dict] | `[]` | Revisions to activate (imperative; pass with -e, not in group_vars). |
| `localai_models_switch[].id` | str | **required** | Catalog id. |
| `localai_models_switch[].revision` | str | **required** | Installed commit SHA or prefix. |
| `localai_models_timeout` | int | `14400` | Seconds allowed per download. |

#### `tuning`

Apply or revert optimizations with local-ai tune

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_tuning_action` | str (`apply`, `revert`) | `apply` | `tune apply` with the shared localai_tuning_* settings, or `tune revert`. |
| `localai_tuning_revert_ids` | list[str] | `[]` | Optimization ids to revert (empty = all recorded). |
| `localai_tuning_drift_is_failure` | bool | `false` | Fail when `tune status` reports drift (exit 14). |

#### `monitoring`

(Re)install the monitoring stack with local-ai monitoring install

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_monitoring_allow_unverified_download` | bool | `false` | Pass --allow-unverified-download. |
| `localai_monitoring_no_verify` | bool | `false` | Pass --no-verify (skip the tool's readiness checks). |
| `localai_monitoring_timeout` | int | `3600` | Seconds allowed for the installation. |

#### `webconsole`

(Re)configure the web console with local-ai web setup

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_webconsole_http_port` | int | see defaults/main.yml | Plain HTTP port (redirect and ACME HTTP-01). |
| `localai_webconsole_extra_names` | list[str] | `[]` | Extra certificate names or IP addresses (internal mode). |
| `localai_webconsole_acme_staging` | bool | `false` | Use the Let's Encrypt staging CA (tests). |
| `localai_webconsole_caddy_source` | str (``, `release-binary`, `system`) | `''` | Caddy installation source (tool default when empty). |
| `localai_webconsole_allow_unverified_download` | bool | `false` | Pass --allow-unverified-download. |
| `localai_webconsole_skip_verify` | bool | `false` | Pass --skip-verify. |

#### `clients`

Generate client configurations with local-ai clients configure

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_clients_user` | str | see defaults/main.yml | Workstation account receiving the configuration (default the connection user). |
| `localai_clients_configure` | list[dict] | `[]` | Clients to configure. |
| `localai_clients_configure[].name` | str | **required** | Client name (`local-ai clients list`). |
| `localai_clients_configure[].model` | str | see defaults/main.yml | Served model id or alias. |
| `localai_clients_url` | str | `''` | Public URL of the server API. |
| `localai_clients_token_file` | str | `''` | Token file path (default <home>/.config/local-ai/token). |
| `localai_clients_token_from_host` | str | `''` | Inventory host whose api.token is copied to the workstation (0600). |

#### `verify`

Deep read-only health checks and reports

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_verify_expect_services` | bool | see defaults/main.yml | Probe runtimes, API, monitoring and console (default true with systemd and the real root). |
| `localai_verify_http_timeout` | int | `10` | HTTP timeout in seconds. |
| `localai_verify_tool_version` | str | see defaults/main.yml | Expected tool version (empty = any). |
| `localai_verify_cert_min_days` | int | `14` | Minimum remaining validity of the console certificate. |
| `localai_verify_ca_file` | str | `''` | CA bundle used to validate the console certificate. |
| `localai_verify_web_host` | str | see defaults/main.yml | Host name for SNI and URL of the console checks. |
| `localai_verify_web_public_port` | int | see defaults/main.yml | Console port when web.yaml is absent. |
| `localai_verify_security_headers` | dict | see defaults/main.yml | Required headers (uri lowercase_underscore names) and expected substrings. |
| `localai_verify_stack_ports` | dict | see defaults/main.yml | Monitoring stack ports (loopback-only checks and probes). |
| `localai_verify_web_internal_port` | int | `8090` | Console application port behind Caddy. |
| `localai_verify_public_ports_extra` | list[int] | `[22]` | Other ports allowed on non-loopback addresses. |
| `localai_verify_loki_query` | str | see defaults/main.yml | LogQL selector proving log shipping. |
| `localai_verify_loki_window_hours` | int | `24` | Look-back window of the Loki query. |
| `localai_verify_models_integrity` | bool | `false` | Re-hash model files (`local-ai models verify`); slow. |
| `localai_verify_backup_max_age_days` | int | `0` | Maximum age of the newest Ansible backup (0 = not checked). |
| `localai_verify_secret_files` | list[path] | see defaults/main.yml | Files whose content must not appear in logs. |
| `localai_verify_secret_scan_paths` | list[path] | see defaults/main.yml | Directories scanned for secret values. |
| `localai_verify_write_reports` | bool | `true` | Write verify.json/.md and the fleet summary. |
| `localai_verify_fail_on_error` | bool | `true` | Fail the host on a FAILED verdict. |

#### `backup`

Archive configuration and state with retention

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_backup_paths` | list[path] | see defaults/main.yml | Paths archived (missing ones are skipped). |
| `localai_backup_keep` | int | `10` | Archives kept on the host. |
| `localai_backup_fetch` | bool | `false` | Copy the archive to the controller. |
| `localai_backup_fetch_dir` | path | see defaults/main.yml | Controller directory receiving archives. |

#### `rollback`

Roll back one journaled operation (explicit and confirmed)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_rollback_op_id` | str | **required** | Operation id (`local-ai rollback --list`) or `last-install`. |
| `localai_rollback_confirm` | str | **required** | The same value typed again (confirmation). |

#### `uninstall`

Remove local-ai from a host (confirmed)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_uninstall_confirm` | str | **required** | Must equal the inventory hostname. |
| `localai_uninstall_rollback` | bool | `true` | Roll back the recorded install operation first. |
| `localai_uninstall_purge` | bool | `false` | Also delete models, logs, journal, backups and the service account (irreversible). |

<!-- END GENERATED VARIABLES -->
