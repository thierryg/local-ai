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
                               missing_headers, new_operations, prune, chat_names
    roles/<role>/{meta/argument_specs.yml, meta/main.yml, defaults, vars, tasks, templates, files, README.md}
  playbooks/   site, preflight, deploy, verify, models, tune, monitoring, webconsole,
               chat, clients, backup, rollback, upgrade, uninstall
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

## 4. Credentials and Ansible Vault

**Rule: every credential the collection handles comes from Ansible Vault.** An inventory
variable holding a secret references a `vault_*` variable of an encrypted vault file
(`localai_smtp_password: "{{ vault_localai_smtp_password }}"`) or is an inline `!vault`
value (`ansible-vault encrypt_string`). Secrets reach the host only as 0600 files passed to
the tool with a `--*-file` option, never on a command line or in an environment.

### 4.1 Credential matrix

| Secret | Inventory variable | Vault variable (example) | Host file, mode | Consumer | Rotation |
|---|---|---|---|---|---|
| Console admin password | `localai_web_admin_password` | `vault_localai_web_admin_password` | `/etc/local-ai/ansible/admin-password` 0600 root | `install` / `web setup --admin-password-file` (initial password: applied only when the account is created) | in the console, or `local-ai web set-password --password-file` (a re-run never reverts a changed password) |
| Other console admins | `localai_admins[].password` | `vault_localai_admin_password_<user>` | `/etc/local-ai/ansible/admin-password-new` 0600, removed right after | `web set-password --password-file` (only when the account is absent) | in the console (Ansible never resets an existing password) |
| Chat users' initial passwords | `localai_chat_users[].password` | `vault_localai_chat_password_<user>` | `/etc/local-ai/ansible/chat-user-password` 0600, removed right after | `chat users add --password-file` (absent accounts only) | the user changes it at first login; resets by e-mail or in the console |
| SMTP password | `localai_smtp_password` | `vault_localai_smtp_password` | `/etc/local-ai/ansible/smtp-password` 0600 root, copied by the tool to `/etc/local-ai/secrets/smtp.password` 0600 local-ai | `install --smtp-password-file`, console mails | change the vault value and redeploy, or the console (`/admin/smtp`) |
| Chat SSO client secret (OIDC) | `localai_chat_sso_client_secret` | `vault_localai_chat_sso_client_secret` | `/etc/local-ai/ansible/chat-sso-client-secret` 0600 root, removed right after; the tool keeps `/etc/local-ai/secrets/chat-sso-client-secret` 0600 local-ai | `chat sso set --client-secret-file` (sent only when the host has none) | new secret in the IdP and the vault, run `chat.yml` with `localai_chat_sso_replace_secrets=true` |
| Keycloak pull-sync secret | `localai_chat_sso_sync_secret` | `vault_localai_chat_sso_sync_secret` | same, `chat-sso-sync-secret` | `chat sso set --sync-secret-file` | same as the client secret |
| Hugging Face token | `localai_hf_token` | `vault_localai_hf_token` | `/etc/local-ai/tokens/hf_token` 0600 root | `local-ai models` | change the vault value, redeploy |
| NVD API key | `localai_nvd_api_key` | `vault_localai_nvd_api_key` | `/etc/local-ai/security/nvd-api-key` 0600 local-ai | `local-ai security scan` | change the vault value, redeploy |
| TLS private key (`tls_mode: provided`) | `localai_web_tls_key_content` (or a host path in `localai_web_tls_key`) | `vault_localai_web_tls_key` | `/etc/local-ai/ansible/tls-key.pem` 0600 root (chain `tls-cert.pem` 0644) | `install --tls-key` / `web setup --key` | new key in the vault, run `webconsole.yml` |
| Ansible Vault password | - | - | never on the host | `ansible-playbook` on the controller | `ansible-vault rekey` (4.4) |

Generated on the host, **never in the inventory or the vault, never copied to the
controller**: API bootstrap token (`tokens/api.token`), client and personal API tokens
(`api-tokens.json`), chat gateway tokens, chat and console session keys, OIDC signing key and
client secrets, Open WebUI / LibreChat secrets, MongoDB password, TOTP secrets (`mfa.json`,
`admins-mfa.json`), Grafana admin password. Rotate them with the tool: `playbooks/rotate.yml`
(chat session key, chat gateway tokens, front-end secrets: the file is removed and
`local-ai chat setup` generates a new value) or the console (bootstrap token, Credentials
page). The verify smoke test of the API front (`local-ai api test`) uses the host's own token
file on the host. Exception kept from earlier versions: role `clients` with
`localai_clients_token_from_host` reads the API token through the controller to configure
workstations (`no_log`); prefer per-user personal tokens created in the console.

No container registry credential is needed: every image is public and pinned by digest
(`config/chat-frontends.toml`, `config/monitoring-versions.toml`).

### 4.2 Enforcement

| Check | Where | What fails |
|---|---|---|
| Vault origin | role `preflight` (`tasks/secrets.yml`), first task of `deploy.yml`, `chat.yml`, `users.yml` | a non-empty secret variable whose value is neither the value of a `vault_*` variable nor an inline `!vault` value (`localai_secret_policy: enforce`; `warn` for a migration). Values are compared in memory and never printed. |
| No plaintext in the repository | `tests/iac/unit/test_secret_policy.py` (`run.sh static`) | a key containing password, passwd, secret, token, api_key, private_key or credential with a literal value (not a `vault_*` reference, not `!vault`) in `ansible/` (inventories, group/host vars, role defaults/vars) or the Molecule scenarios; a `*vault*.yml` file (except `*.example`) that does not start with `$ANSIBLE_VAULT;` |
| `no_log` | same test | a task that uses a secret value (not only a length or `is defined` test) without `no_log: true` |
| No secret on a command line | same test | a `command`/`shell` task whose arguments, or any task whose `environment`, use a secret value |
| No secret in logs | role `verify`, Molecule | a secret value found in the managed tree, journals, Ansible state or reports (`grep -F -f <secret file>`) |
| Contract | `tests/iac/contract/contract.yml` | the preflight must accept vault-file and inline-vault values and refuse plaintext ones |

### 4.3 Vault files and identities

```bash
cp inventories/example/group_vars/all/vault.yml.example inventories/prod/group_vars/all/vault.yml
ansible-vault encrypt --vault-id prod@prompt inventories/prod/group_vars/all/vault.yml
ansible-playbook --vault-id prod@prompt -i inventories/prod playbooks/site.yml
# one value only (accepted by the preflight and the static test):
ansible-vault encrypt_string --vault-id prod@prompt 'S3cret!' --name localai_smtp_password
```

One vault ID per environment (`dev`, `staging`, `prod`), so a staging password cannot decrypt
production. `ansible.cfg` has a commented `vault_identity_list` example. A password client
script lets a secret manager provide the password (`--vault-id prod@/path/to/client.sh`, or
`--vault-password-file`); the script prints the password on stdout:

```bash
#!/bin/sh
# vault-client.sh - example: never store the password in the repository.
exec secret-tool lookup service ansible-vault environment "${1:-prod}"
# alternatives: pass show ansible/prod; vault kv get -field=password secret/ansible/prod
```

### 4.4 Rekey, CI and repository hygiene

- Rekey (password change or after someone leaves):
  `ansible-vault rekey --vault-id prod@old-client.sh --new-vault-id prod@prompt
  inventories/prod/group_vars/all/vault.yml` (and every file or inline value of that ID), then
  rotate the secrets themselves: a rekey does not change them.
- CI: store the vault password as a masked CI secret, write it to a 0600 temporary file and
  pass `--vault-password-file`; never echo it. The test suite uses a **test-only** password
  committed on purpose (`tests/iac/vault-test-password`) for `tests/iac/contract/vault-test.yml`,
  `contract/inline-secret.yml` and `molecule/shared/vault-test.yml`, which hold fake values.
- `.gitignore` (maintained by the repository owners) should contain:
  `ansible/inventories/*/group_vars/*/vault.yml.dec`, `ansible/inventories/*/host_vars/*/vault.yml.dec`,
  `*.vault-pass`, `.vault_pass*`. The static test refuses an unencrypted `vault.yml` even if
  it is not ignored.

## 5. Playbooks

| Playbook | Hosts | Changes | Notes |
|---|---|---|---|
| `preflight.yml` | servers | installs the CLI only | `any_errors_fatal`; host checks + `system check`; per-host and fleet reports |
| `deploy.yml` | servers | yes | preflight gate, then `serial` batches: `config` + `server`, then `verify.yml` |
| `site.yml` | all | yes | `deploy.yml` + `users.yml` (admins, chat) + `alerts.yml` + `clients.yml` |
| `verify.yml` | servers | **no** | deep read-only checks (section 7), safe with `--check` |
| `models.yml` | servers | yes | `config` (models.selected) -> `models` (download/remove/switch) -> `server` (runtime reconfiguration) |
| `tune.yml` | servers | yes | `tune apply` / `tune revert` (`localai_tuning_action`), drift report |
| `monitoring.yml` | servers | yes | `monitoring install` (repair or re-install) |
| `webconsole.yml` | servers | yes | `web setup` (domain, TLS mode, port, admin) |
| `chat.yml` | servers | accounts only | creates the missing chat groups and accounts (role `chat`); the front end is installed by `deploy.yml` (section 5.1) |
| `clients.yml` | workstations | user files | tool + `clients configure` for each client in `localai_clients_configure` |
| `backup.yml` | servers | archive | `/etc/local-ai`, journal, `models.lock`, Ansible state -> `/var/backups/local-ai-ansible/*.tar.gz` (0600, retention) |
| `rollback.yml` | servers | yes | needs `localai_rollback_op_id` **and** `localai_rollback_confirm` (the same value); `last-install` = the id recorded by `deploy.yml`; `serial: 1`; verify afterwards |
| `upgrade.yml` | servers | yes | rolling upgrade (section 6) |
| `uninstall.yml` | servers | yes | needs `localai_uninstall_confirm=<inventory hostname>`; default: journal rollback of the install, Ansible-owned files removed, data kept unless `localai_uninstall_purge=true`. `localai_uninstall_components: [chat]` (+ `localai_uninstall_keep_data`) removes only those components with `local-ai uninstall --component` (journaled; set `localai_chat_enabled: false` too, or the next deploy reinstalls it) |
| `users.yml` | servers | accounts only | console administrators (`localai_admins`) and chat groups/accounts (`chat.yml`); tags `users`, `admins`, `chat` |
| `alerts.yml` | servers | settings only | CVE alert e-mails: policy (`localai_cve_alert_*`), extra recipients (`localai_smtp_alert_recipients`), administrators' alert addresses (`localai_admins[].email`) with `local-ai security alerts`; tags `smtp`, `alerts` |
| `rotate.yml` | servers | yes | host-generated secrets (chat session key, gateway tokens, front-end secrets) through `local-ai chat setup`; needs `localai_rotate` and `localai_rotate_confirm=<host>` |

### 5.1 Web chat

The chat front end is part of `local-ai install` (role `server`): `localai_chat_enabled`
(default true, effective only with `localai_web_enabled`) gives `--chat
<localai_chat_frontend> --chat-port <localai_chat_port>`, otherwise `--no-chat`;
`localai_chat_mfa` adds `--chat-mfa`, `localai_admin_mfa` adds `--admin-mfa`, and
`localai_smtp_host` adds the `--smtp-*` options (the password through a 0600 file). Role
`config` renders the same values in the `chat:` section (plus `localai_chat_settings`), so the
tool's effective-settings comparison stays clean.

Role `chat` (playbook `chat.yml`) then creates what is missing, through the tool only:

```yaml
localai_chat_groups:
  - {name: staff, allowed_models: [qwen3-8b-gguf], mfa_required: false}
localai_chat_users:
  - username: alice
    email: alice.martin@example.org
    first_name: Alice
    last_name: Martin
    groups: [staff]
    password: "{{ vault_localai_chat_password_alice }}"   # omitted: e-mailed invitation (--invite)
```

- Groups first (`local-ai chat groups add NAME [--models a,b] [--mfa-required]`), then users
  (`local-ai chat users add USER --email E --first-name F --last-name L [--group G ...]
  [--models ...] [--mfa-required] --password-file F | --invite`).
- Existing groups and accounts (`--json chat groups|users list`) are never modified: names,
  groups, models, passwords and 2FA are then managed in the console (`/admin/chat-users`).
  Removing an entry from the inventory does not delete the account.
- The initial password is the only secret: a 0600 file removed in an `always` block, never on
  a command line; the user must change it at first login. Without a password, the tool e-mails
  an invitation link, which needs `localai_smtp_*`.
- **Personal API tokens are not managed by Ansible**: they belong to the user, are shown once,
  and are created in the console (`/admin/credentials`). Ansible never reads or writes
  `/etc/local-ai/tokens/api-tokens.json`.
- `/etc/local-ai/tokens` is created 0750 `root:local-ai` when absent and then left to the tool:
  the console and `local-ai-chat.service` (service account) write `api-tokens.json` and its lock
  there, so `verify.yml` accepts `root` or the service account as owner.

### 5.2 Console edits and Ansible (drift policy)

One rule for every file the console edits (`config.yaml`, `ai-policy.yaml`, `api-front.yaml`):
**keys declared in the inventory are authoritative; undeclared keys belong to the console.**

- Role `config` reads the host file, merges the declared keys over it and writes the result
  (validated by the installed tool's schema). A declared key edited in the console is
  re-applied on the next run; `ansible-playbook --check --diff` shows that drift before.
  A key the inventory does not declare keeps the console's value.
- Removing a variable from the inventory does not remove the key from the host: set the
  value explicitly (or edit it in the console).
- `/etc/local-ai/iac.yaml` lists the declared keys (`managed_by: ansible`); the console warns
  before editing one of them.
- Each Ansible change is recorded in the configuration history with actor `ansible`
  (`local-ai config record --actor ansible --source ansible --reason ...`, idempotent; skipped
  in check mode and in dry-run deployments). An older tool without that command: the role
  says so and the console shows the change as drift (`local-ai config drift`).
- `localai_config_merge_existing: false` restores the former behavior (config.yaml entirely
  Ansible's).
- Chat SSO (`localai_chat_sso_*`, `/etc/local-ai/chat/sso.yaml`) and the CVE alert policy
  (`localai_cve_alert_*`, section `alerts` of `smtp.yaml`) follow the same rule through
  `local-ai chat sso set` and `local-ai security alerts set`: only declared values that
  differ are applied. An empty `localai_smtp_alert_recipients` leaves the console's
  recipients alone.
- Accounts follow the same idea: Ansible creates missing groups, chat users and console
  administrators; existing ones are managed in the console.

### 5.3 Feature matrix

| Feature | Variables | Playbook / tag |
|---|---|---|
| Runtimes, models | `localai_runtimes`, `localai_runtime_settings`, `localai_models`, `localai_models_policy` | `deploy.yml`, `models.yml` |
| Typed runtime parameters | `localai_runtime_params` (compiled by the tool) | `deploy.yml` / tag `localai_ai_config` |
| Model presets, generation defaults (sampling, repetition, output format, reasoning, allowed ranges, profiles) | `localai_model_presets` (any preset key of `docs/administration/ai-console.md`; iac.yaml marker per declared key) | `deploy.yml` / tag `localai_ai_config` |
| LoRA adapters (fine-tuning) | `localai_lora_adapters`, `localai_lora_adapters_prune` (pinned `hf:<repo>@<sha>` or host path; HF token from `vault_localai_hf_token`) | `models.yml` / tag `localai_lora_adapters`; `verify.yml` check `models.adapters-served` |
| Local model import (fine-tuned, converted) | `localai_model_imports` (`path`, `src` or `url` + `checksum`; license required) | `models.yml` / tag `localai_model_imports` |
| Model aliases, routing | `localai_model_aliases`, `localai_api_routing`, `localai_api_front_settings` | `deploy.yml` / tag `localai_ai_config` |
| API limits and quotas (token, user, group, model) | `localai_api_limits` | `deploy.yml` / tag `localai_ai_config` |
| Web console, TLS, admins 2FA | `localai_web_*`, `localai_admin_mfa` | `deploy.yml`, `webconsole.yml` ; verify checks the published local CA `/etc/local-ai/public/local-ca.pem` (tls_mode internal) |
| Console administrators | `localai_admins` | `users.yml` / tags `users`, `admins` |
| Web chat front end, port, 2FA, history, personal-token policy | `localai_chat_enabled`, `localai_chat_frontend`, `localai_chat_port`, `localai_chat_mfa`, `localai_chat_settings` (history_retention_days, personal_tokens, personal_token_max_*, link_ttl_hours, container_engine) | `deploy.yml` (preflight checks podman/docker for Open WebUI and LibreChat) |
| Chat groups and users, invitations | `localai_chat_groups`, `localai_chat_users` | `users.yml`, `chat.yml` / tags `users`, `chat` |
| SMTP | `localai_smtp_*` | `deploy.yml` / tag `localai_secrets`; `verify.yml` checks EHLO |
| Time zone and NTP (displayed in the consoles) | `localai_timezone` (IANA, checked by the preflight), `localai_ntp_enabled`, `localai_ntp_servers`, `localai_ntp_client`, `localai_time_display` (null = not managed) | `deploy.yml` / tag `localai_config` (applied by the tool before the services start); `verify.yml` reports `time.sync` (unsynchronized = warn). Outbound UDP 123 to the NTP servers |
| Automatic OS updates (daily) | `localai_updates_mode` (security, all, notify, off), `_schedule`, `_random_delay_minutes`, `_hold_gpu_stack`, `_hold_kernel`, `_hold`, `_reboot`, `_reboot_window`, `_notify`, `_max_runtime_minutes`, `_min_free_mb`, `_restart_services`, `_reboot_warning_days`, `_hold_warning_days` (null or empty = not managed) | `deploy.yml` / tag `localai_config` (timer installed by the tool) |
| Component pins, model revisions, update checks | `localai_component_pins` (`components.pins`), `localai_model_revisions` (`components.model_revisions`), `localai_component_check` (`components.check`); each declared pin and revision is marked in `iac.yaml` (the console warns) | `deploy.yml` / tag `localai_config` |
| Default interface language (console, chat; each user can change it) | `localai_web_default_language`, `localai_chat_default_language` (null = not managed) | `deploy.yml` / tag `localai_config` |
| Scheduled vulnerability scan (timer) | `localai_security_scan_schedule` (daily, weekly, off) | `deploy.yml` / tag `localai_config` |
| CVE alert e-mails | `localai_cve_alert_enabled`, `localai_cve_alert_min_severity`, `localai_cve_alert_digest`, `localai_cve_alert_max_per_day`, `localai_cve_alert_include_models`, `localai_smtp_alert_recipients`, `localai_admins[].email` | `alerts.yml` / tags `smtp`, `alerts` |
| Chat single sign-on (OIDC, Keycloak) | `localai_chat_sso_enabled` (default false), `_issuer`, `_client_id`, `_display_name`, `_base_url`, `_group_mapping`, `_default_groups`, `_allow_local_login`, `_break_glass_users`, `_mfa`, `_required_acr`, `_provisioning`, `_sync_*`, `_logout_*`, `_ca_file`, `_extra`; secrets `localai_chat_sso_client_secret`, `localai_chat_sso_sync_secret` (vault), `localai_chat_sso_replace_secrets` | `users.yml`, `chat.yml` / tags `users`, `chat`; `verify.yml` checks `chat sso status` |
| Monitoring, tuning, clients | `localai_monitoring*`, `localai_tuning_*`, `localai_clients_*` | `monitoring.yml`, `tune.yml`, `clients.yml` |
| Firewall | `localai_config_extra: {firewall: ...}` | `deploy.yml` |
| Rotation of host-generated secrets | `localai_rotate` | `rotate.yml` / tag `rotate` |
| Removal | `localai_uninstall_*` | `uninstall.yml` |
| Playground, benchmarks | nothing to deploy (console features) | - |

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
| `perm <path>` | owner, group, mode of `/etc/local-ai` (0751 root:local-ai), `config.yaml` (0640), tokens (0700/0600), Ansible secrets (0700/0600), state and log dirs, venv, checker |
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
| `localai_web_tls_cert_content` | str | `''` | Provided-mode certificate chain (PEM), alternative to localai_web_tls_cert. |
| `localai_web_tls_key_content` | str | `""` (secret) | Provided-mode private key (PEM). Ansible Vault only; written 0600 and passed by path. Secret (no_log). |
| `localai_web_tls_cert_path` | str | see defaults/main.yml | Derived; certificate path passed to the tool. |
| `localai_web_tls_key_path` | str | see defaults/main.yml | Derived; key path passed to the tool. |
| `localai_admins` | list[dict] | `[]` | Additional console administrators, created when absent (passwords never changed afterwards by Ansible). |
| `localai_admins[].username` | str | **required** | Login (lowercase). |
| `localai_admins[].password` | str | **required** | Initial password. Ansible Vault only; passed by a 0600 file removed right after. Secret (no_log). |
| `localai_admins[].email` | str | see defaults/main.yml | Alert e-mail of the administrator (CVE alerts), set with `local-ai security alerts admin-email`; applied by playbook alerts.yml. |
| `localai_nvd_api_key` | str | `""` (secret) | NVD API key for `local-ai security scan`. Ansible Vault only; written 0600. Secret (no_log). |
| `localai_nvd_api_key_file` | path | see defaults/main.yml | Host file of the NVD API key (tool default path). |
| `localai_secret_policy` | str (`enforce`, `warn`) | `enforce` | Secrets must come from the vault; enforce fails the preflight otherwise. |
| `localai_web_admin_user` | str | `''` | Console administrator login (tool default when empty). |
| `localai_web_admin_password` | str | `""` (secret) | Console administrator password. Ansible Vault only; written 0600 and passed by file. Secret (no_log). |
| `localai_chat_enabled` | bool | `true` | Install the web chat (`install --chat`); false = `install --no-chat`. Only effective with localai_web_enabled (the console's Caddy publishes the chat). |
| `localai_chat_frontend` | str (`builtin`, `openwebui`, `librechat`) | `builtin` | Chat front end. `openwebui` and `librechat` run in containers and need podman or docker on the host. Open WebUI's license requires keeping its branding. |
| `localai_chat_port` | int | `443` | HTTPS port of the chat (chat.public_port); must differ from the console, HTTP and API ports. |
| `localai_chat_mfa` | str (``, `off`, `optional`, `required`) | `''` | Chat two-factor policy (chat.mfa, `install --chat-mfa`); empty = tool default. |
| `localai_admin_mfa` | str (``, `off`, `optional`, `required`) | `''` | Console administrators two-factor policy (`install --admin-mfa`); empty = tool default. |
| `localai_smtp_host` | str | `''` | SMTP relay of the console (invitation and reset e-mails); empty = no SMTP. |
| `localai_smtp_port` | int | see defaults/main.yml | SMTP port (tool default 587, 465 with tls). |
| `localai_smtp_security` | str (`starttls`, `tls`, `none`) | `starttls` | `none` (no TLS) is accepted by the tool only towards a loopback relay. |
| `localai_smtp_user` | str | `''` | SMTP user name (empty = no authentication). |
| `localai_smtp_from` | str | `''` | Sender address of the mails (required with localai_smtp_host). |
| `localai_smtp_password` | str | `""` (secret) | SMTP password. Ansible Vault only; written 0600 and passed by file. Secret (no_log). |
| `localai_smtp_password_file` | path | see defaults/main.yml | Where role config writes the SMTP password for the installer (Ansible-owned, 0600). |
| `localai_smtp_alert_recipients` | list[str] | `[]` | Extra CVE alert recipients (shared mailboxes); empty = recipients left as set in the console. |
| `localai_cve_alert_enabled` | bool | see defaults/main.yml | CVE alert e-mails; unset (null) = on when SMTP is enabled. |
| `localai_cve_alert_min_severity` | str (`critical`, `high`, `medium`, `low`) | `high` | Lowest severity that alerts (CISA KEV findings always alert). |
| `localai_cve_alert_digest` | bool | `true` | One e-mail per scan (false = one e-mail per finding). |
| `localai_cve_alert_max_per_day` | int | `6` | Alert e-mails per rolling 24 hours (1-100, checked by the tool). |
| `localai_cve_alert_include_models` | bool | `true` | Also alert on AI models rated high or critical risk. |
| `localai_timezone` | str | see defaults/main.yml | IANA time zone of the host (`time.timezone`), e.g. Europe/Paris; checked against the host's zoneinfo by the preflight. null = not managed. |
| `localai_ntp_enabled` | bool | see defaults/main.yml | Configure an NTP client (`time.ntp.enabled`); outbound UDP 123. null = not managed. |
| `localai_ntp_servers` | list[str] | see defaults/main.yml | NTP servers (`time.ntp.servers`); null = distribution defaults. |
| `localai_ntp_client` | str (``, `auto`, `chrony`, `timesyncd`) | `''` | NTP client (`time.ntp.client`). |
| `localai_time_display` | str (``, `server`, `browser`) | `''` | Times shown in the consoles in the server zone or the browser zone (`time.display`). |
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
| `localai_security.scan_schedule` | str (`daily`, `weekly`, `off`) | see defaults/main.yml | Set with localai_security_scan_schedule instead. |
| `localai_updates_mode` | str (``, `security`, `all`, `notify`, `off`) | `''` | Automatic OS updates (`updates.mode`); null = not managed. |
| `localai_updates_schedule` | str | see defaults/main.yml | Daily update time HH:MM (`updates.schedule`). |
| `localai_updates_hold_gpu_stack` | bool | see defaults/main.yml | Hold the GPU driver and CUDA/ROCm packages (`updates.hold_gpu_stack`). |
| `localai_updates_hold_kernel` | bool | see defaults/main.yml | Hold the kernel packages (`updates.hold_kernel`). |
| `localai_updates_hold` | list[str] | see defaults/main.yml | Extra packages to hold (`updates.hold`). |
| `localai_updates_reboot` | str (``, `never`, `when-required`) | `''` | Reboot policy after updates (`updates.reboot`). |
| `localai_updates_reboot_window` | str | see defaults/main.yml | Allowed reboot window (`updates.reboot_window`), format of the tool. |
| `localai_updates_notify` | str (``, `on-change`, `always`, `errors`) | `''` | When the update result is e-mailed (`updates.notify`, needs SMTP). |
| `localai_component_pins` | dict | `{}` | Component pins (`components.pins`), keyed by component (llama_cpp, vllm, ollama, caddy, grafana...); validated by the tool's schema. Each declared component is marked IaC-managed in `/etc/local-ai/iac.yaml`. |
| `localai_model_revisions` | dict | `{}` | Model revisions (`components.model_revisions`), catalog id -> full commit SHA or `sha256:` digest. |
| `localai_component_check` | dict | `{}` | Update checks (`components.check`). |
| `localai_component_check.enabled` | bool | see defaults/main.yml | Periodic component update check (local-ai-component-check.timer). |
| `localai_component_check.notify_security` | bool | see defaults/main.yml | E-mail security updates. |
| `localai_component_check.cache_hours` | float | see defaults/main.yml | Cache of upstream release data (0-168 h). |
| `localai_component_check.include_prereleases` | bool | see defaults/main.yml | Offer pre-releases. |
| `localai_component_check.tool_source` | str (`none`, `pypi`, `github`) | see defaults/main.yml | Where to look for local-ai-infra releases. |
| `localai_component_check.tool_index` | str | see defaults/main.yml | Package index URL (tool_source pypi). |
| `localai_component_check.tool_package` | str | see defaults/main.yml | Package name on the index. |
| `localai_component_check.tool_repo` | str | see defaults/main.yml | GitHub repository owner/name (tool_source github). |
| `localai_updates_random_delay_minutes` | int | see defaults/main.yml | Random delay after the scheduled time (0-360 min). (`updates.random_delay_minutes`). |
| `localai_updates_max_runtime_minutes` | int | see defaults/main.yml | Abort an update run after this time (10-720 min). (`updates.max_runtime_minutes`). |
| `localai_updates_min_free_mb` | int | see defaults/main.yml | Free space required before updating (MiB). (`updates.min_free_mb`). |
| `localai_updates_restart_services` | bool | see defaults/main.yml | Restart services using updated libraries. (`updates.restart_services`). |
| `localai_updates_reboot_warning_days` | int | see defaults/main.yml | Warn when a required reboot is pending longer than this (days). (`updates.reboot_warning_days`). |
| `localai_updates_hold_warning_days` | int | see defaults/main.yml | Warn when held packages lag longer than this (days). (`updates.hold_warning_days`). |
| `localai_web_default_language` | str (``, `en`, `fr`, `es`, `pt`, `it`, `nl`, `de`, `zh-Hant`, `ru`, `ja`, `ko`, `id`) | `''` | Default language of the console and the chat (`web.default_language`); null = not managed. Users can change theirs. |
| `localai_chat_default_language` | str (``, `en`, `fr`, `es`, `pt`, `it`, `nl`, `de`, `zh-Hant`, `ru`, `ja`, `ko`, `id`) | `''` | Default language of the chat (`chat.default_language`) when it differs from localai_web_default_language. |
| `localai_security_scan_schedule` | str (`daily`, `weekly`, `off`) | `daily` | Scheduled vulnerability scan (systemd timer, CVE alert e-mails); rendered as `security.scan_schedule`. |
| `localai_clients` | dict | `{}` | clients section. |
| `localai_clients.base_url` | str | see defaults/main.yml | Public URL clients use. |
| `localai_clients.default_model` | str | see defaults/main.yml | Default served model for generated client configs. |
| `localai_clients.max_context_tokens` | int | see defaults/main.yml | Context limit advertised to clients (>= 1024). |
| `localai_chat_settings` | dict | `{}` | Other chat section keys, merged when the chat is enabled (enabled, frontend and public_port come from localai_chat_*). |
| `localai_chat_settings.session_idle_minutes` | int | see defaults/main.yml | Idle session lifetime (5-1440). |
| `localai_chat_settings.session_absolute_hours` | int | see defaults/main.yml | Absolute session lifetime (1-168). |
| `localai_chat_settings.login_max_failures` | int | see defaults/main.yml | Failures before a lockout (3-20). |
| `localai_chat_settings.lockout_base_seconds` | int | see defaults/main.yml | First lockout duration. |
| `localai_chat_settings.lockout_max_seconds` | int | see defaults/main.yml | Longest lockout duration. |
| `localai_chat_settings.history` | bool | see defaults/main.yml | Keep built-in UI conversations server-side. |
| `localai_chat_settings.history_retention_days` | int | see defaults/main.yml | Delete conversations older than this (0 = never). |
| `localai_chat_settings.default_models` | list[str] | see defaults/main.yml | Models a new chat user may use (empty = all). |
| `localai_chat_settings.container_engine` | str (`auto`, `podman`, `docker`) | see defaults/main.yml | Engine of the third-party front ends. |
| `localai_chat_settings.internal_port` | int | see defaults/main.yml | Loopback port of local-ai-chat.service (8091). |
| `localai_chat_settings.frontend_port` | int | see defaults/main.yml | Loopback port of the front-end container (8092). |
| `localai_chat_settings.link_ttl_hours` | int | see defaults/main.yml | Validity of e-mailed invitation and reset links (1-336 h). |
| `localai_chat_settings.personal_tokens` | bool | see defaults/main.yml | Chat users may create personal API tokens (console only, never Ansible). |
| `localai_chat_settings.personal_token_max_per_user` | int | see defaults/main.yml | Personal tokens per user (1-50). |
| `localai_chat_settings.personal_token_max_days` | int | see defaults/main.yml | Longest validity of a personal token (1-730 days). |
| `localai_runtime_params` | dict | `{}` | Typed runtime parameters keyed by runtime (`llama.cpp`, `vllm`, `ollama`), e.g. `{llama.cpp: {ctx_size: 8192}}`. Names, types and ranges are the installed tool's (runtimes/params.py); compiled into runtimes.<rt> of config.yaml. |
| `localai_model_presets` | dict | `{}` | Per-model generation presets (ai-policy.yaml presets; model name or fnmatch pattern -> preset). Validated by the tool. |
| `localai_api_routing` | dict | `{}` | Routing switches of the API front (ai-policy.yaml routing, e.g. disabled_models). |
| `localai_api_routing.disabled_models` | list[str] | see defaults/main.yml | Served models hidden and refused for every client. |
| `localai_api_limits` | dict | `{}` | Request limits and quotas of the API front (ai-policy.yaml limits). |
| `localai_api_limits.per_token` | dict | see defaults/main.yml | Default rule per client token (requests_per_minute, tokens_per_minute, max_concurrent). |
| `localai_api_limits.per_user` | dict | see defaults/main.yml | Default rule per chat user. |
| `localai_api_limits.groups` | dict | see defaults/main.yml | Rules per chat group. |
| `localai_api_limits.users` | dict | see defaults/main.yml | Rules per chat user. |
| `localai_api_limits.tokens` | dict | see defaults/main.yml | Rules per token client label. |
| `localai_api_limits.max_input_tokens` | int | see defaults/main.yml | Estimated prompt size cap (0 = none). |
| `localai_api_limits.max_output_tokens` | int | see defaults/main.yml | Output cap (0 = none). |
| `localai_api_limits.models` | dict | see defaults/main.yml | Per-model concurrency and queue. |
| `localai_model_aliases` | dict | `{}` | Model aliases of the API front (api-front.yaml model_map; fnmatch keys -> served model). |
| `localai_api_front_settings` | dict | `{}` | Other api_front keys (api-front.yaml), validated by the tool's schema. |
| `localai_config_merge_existing` | bool | `true` | Merge the declared keys over the host's config.yaml (undeclared keys stay as the console wrote them). |
| `localai_config_record_history` | bool | `true` | Record Ansible changes in the configuration history (local-ai config record, actor ansible) when available. |
| `localai_runtime_compiled` | dict | `{}` | Internal (compiled runtime parameters). |
| `localai_config_existing` | dict | `{}` | Internal (current host config.yaml). |
| `localai_config_extra` | dict | `{}` | Deep-merged last; for schema keys this role does not know yet. Still validated by the tool. |
| `localai_manage_service_account` | bool | `true` | Create the service user and group before the tool runs. |
| `localai_hf_token` | str | `""` (secret) | Hugging Face token (Ansible Vault). Written 0600 to /etc/local-ai/tokens/hf_token. Secret (no_log). |

#### `config` (entry point `render`)

Render config.yaml to a local file (no host change)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_config_render_dest` | path | **required** | Destination of the rendered file. |

#### `config` (entry point `render_ai`)

Render ai-policy.yaml and api-front.yaml to a local directory (no host change)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_config_render_dir` | path | **required** | Directory receiving ai-policy.yaml and api-front.yaml. |

#### `server`

Run local-ai install (check, plan, apply, verify, rollback on failure)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_install_mode` | str (`apply`, `dry-run`) | `apply` | dry-run runs `local-ai --dry-run install` and never reports changed. Check mode forces dry-run. |
| `localai_install_skip_check` | bool | see defaults/main.yml | Pass --skip-check (default true only with a relocated root). |
| `localai_install_allow_unsupported` | bool | `false` | Pass --allow-unsupported (Tier 3 distributions). |
| `localai_install_skip_packages` | bool | `false` | Pass --skip-packages (distribution packages managed elsewhere). |
| `localai_install_allow_unverified_download` | bool | `false` | Pass --allow-unverified-download (not recommended). |
| `localai_gpu_driver` | str | `auto` | GPU driver step (`--gpu-driver`): auto (install the NVIDIA driver only for a GPU supported for inference without a working driver), none, or a Debian/Ubuntu package name. A driver install requires a reboot, then a second run switches to the GPU. |
| `localai_gpu_driver_replace` | bool | `false` | Pass --gpu-driver-replace (remove NVIDIA driver packages of another branch). |
| `localai_ssh_guard` | bool | `true` | SSH brute-force protection: fail2ban sshd jail written by the installer (incremental bans, ban action of the active firewall manager, current SSH sessions never banned). false passes `--no-ssh-guard`. Tuning: firewall.ssh_guard in localai_config_extra. |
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
| `localai_model_imports` | list[dict] | `[]` | Local models imported into the verified store (local-ai models import). Give path (on the host, under <state>/import), src (controller file) or url + checksum. |
| `localai_model_imports[].name` | str | **required** | Model id (letters, digits, '.', '_', '-'). |
| `localai_model_imports[].path` | str | see defaults/main.yml | File or directory on the host, inside <state>/import. |
| `localai_model_imports[].src` | path | see defaults/main.yml | File on the controller, copied into <state>/import. |
| `localai_model_imports[].url` | str | see defaults/main.yml | HTTPS URL of one file, downloaded into <state>/import (checksum required). |
| `localai_model_imports[].checksum` | str | see defaults/main.yml | sha256:<hex> of the downloaded file. |
| `localai_model_imports[].license` | str | see defaults/main.yml | SPDX id or license name (license or license_file is required). |
| `localai_model_imports[].license_file` | str | see defaults/main.yml | License text on the host (kept next to the files). |
| `localai_model_imports[].base_model` | str | see defaults/main.yml | Model it was fine-tuned from (recorded in models.lock). |
| `localai_model_imports[].accept_license` | bool | `false` | Accept a license that needs acceptance or review. |
| `localai_lora_adapters` | list[dict] | `[]` | LoRA adapters registered and served on a selected base model (local-ai models adapters). |
| `localai_lora_adapters[].name` | str | **required** | Adapter name. |
| `localai_lora_adapters[].base_model` | str | **required** | Selected base model (id or alias of localai_models). |
| `localai_lora_adapters[].source` | str | **required** | hf:<org>/<repo>@<40-hex commit SHA>, or an absolute host path (model store or <state>/import). |
| `localai_lora_adapters[].format` | str (`gguf`, `peft`) | **required** | gguf (llama.cpp, convert with convert_lora_to_gguf.py) or peft (vLLM). |
| `localai_lora_adapters[].scale` | float | `1.0` | Adapter strength, 0 to 4. |
| `localai_lora_adapters[].attached` | bool | `true` | Serve it (false: registered only). |
| `localai_lora_adapters[].expose_as` | str | see defaults/main.yml | Public model name (default <base>+<name>). |
| `localai_lora_adapters[].allowed_users` | list[str] | `[]` | Only these chat users (empty: everyone allowed to use the name). |
| `localai_lora_adapters[].allowed_groups` | list[str] | `[]` | Only these chat groups. |
| `localai_lora_adapters[].license` | str | see defaults/main.yml | SPDX id; required for a local source (hf: the repository's license). |
| `localai_lora_adapters[].accept_license` | bool | `false` | Accept a license that needs acceptance. |
| `localai_lora_adapters[].file` | str | see defaults/main.yml | hf: glob of the adapter file(s) to download. |
| `localai_lora_adapters_prune` | bool | `false` | Remove registered adapters that localai_lora_adapters does not declare. |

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

#### `webconsole` (entry point `admins`)

Create the missing console administrators (localai_admins) with local-ai web set-password

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_admins` | list[dict] | `[]` | Administrators to create when absent; see role common. |
| `localai_admins[].username` | str | **required** | Login. |
| `localai_admins[].password` | str | **required** | Initial password (vault). Secret (no_log). |
| `localai_admins[].email` | str | see defaults/main.yml | Alert e-mail (applied by entry point alerts). |

#### `webconsole` (entry point `alerts`)

CVE alert e-mail policy and administrators' alert addresses (local-ai security alerts)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_admins` | list[dict] | `[]` | Administrators; the `email` of each existing one is applied (idempotent). |
| `localai_admins[].username` | str | **required** | Login. |
| `localai_admins[].password` | str | **required** | Initial password (vault; not used here). Secret (no_log). |
| `localai_admins[].email` | str | see defaults/main.yml | Alert e-mail. |
| `localai_smtp_alert_recipients` | list[str] | `[]` | Extra CVE alert recipients (shared mailboxes); empty = recipients left as set in the console. |
| `localai_cve_alert_enabled` | bool | see defaults/main.yml | CVE alert e-mails; unset (null) = on when SMTP is enabled. |
| `localai_cve_alert_min_severity` | str (`critical`, `high`, `medium`, `low`) | `high` | Lowest severity that alerts (CISA KEV findings always alert). |
| `localai_cve_alert_digest` | bool | `true` | One e-mail per scan (false = one e-mail per finding). |
| `localai_cve_alert_max_per_day` | int | `6` | Alert e-mails per rolling 24 hours (1-100, checked by the tool). |
| `localai_cve_alert_include_models` | bool | `true` | Also alert on AI models rated high or critical risk. |

#### `chat`

Create web chat groups and accounts with local-ai chat (idempotent)

The front end is installed by `local-ai install` (role server); this role only creates missing groups and accounts.

Existing groups and accounts are left unchanged (they are managed in the console afterwards); personal API tokens are never created by Ansible.

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_chat_groups` | list[dict] | `[]` | Chat groups to create when absent (created before the users). |
| `localai_chat_groups[].name` | str | **required** | Group name, pattern `^[a-z0-9][a-z0-9_.-]{0,31}$`. |
| `localai_chat_groups[].allowed_models` | list[str] | see defaults/main.yml | Model names or patterns the members may use (absent = no restriction from this group). |
| `localai_chat_groups[].mfa_required` | bool | `false` | Members must enroll a second factor (TOTP). |
| `localai_chat_users` | list[dict] | `[]` | Chat accounts to create when absent. |
| `localai_chat_users[].username` | str | **required** | Login, pattern `^[a-z_][a-z0-9_.-]{0,31}$`. |
| `localai_chat_users[].email` | str | **required** | E-mail address (unique; used for invitations and resets). |
| `localai_chat_users[].first_name` | str | **required** | First name. |
| `localai_chat_users[].last_name` | str | **required** | Last name. |
| `localai_chat_users[].groups` | list[str] | `[]` | Groups of the user (from localai_chat_groups or the console). |
| `localai_chat_users[].allowed_models` | list[str] | see defaults/main.yml | User-level model allow-list (overrides the groups' lists). |
| `localai_chat_users[].mfa_required` | bool | `false` | Force a second factor for this user. |
| `localai_chat_users[].password` | str | see defaults/main.yml | Initial password (Ansible Vault), passed by file; the user changes it at first login. Omitted or empty, an invitation link is e-mailed instead (needs SMTP, see localai_smtp_host). Secret (no_log). |
| `localai_chat_sso_enabled` | bool | `false` | Single sign-on for chat users (local accounts stay available unless allow_local_login is false). |
| `localai_chat_sso_issuer` | str | see defaults/main.yml | OIDC issuer URL (https; Keycloak https://HOST/realms/REALM). Required when enabled. |
| `localai_chat_sso_client_id` | str | see defaults/main.yml | OIDC client id of the chat. Required when enabled. |
| `localai_chat_sso_display_name` | str | see defaults/main.yml | Label of the login button (1-64 characters). |
| `localai_chat_sso_base_url` | str | see defaults/main.yml | Public URL of the chat (origin only), base of the redirect URI. |
| `localai_chat_sso_group_mapping` | dict | see defaults/main.yml | IdP group or role -> list of local chat groups. |
| `localai_chat_sso_default_groups` | list[str] | see defaults/main.yml | Local groups of every SSO user. |
| `localai_chat_sso_allow_local_login` | bool | `true` | Local password logins stay allowed (false needs break_glass_users). |
| `localai_chat_sso_break_glass_users` | list[str] | see defaults/main.yml | Local accounts that can still log in when local login is off (IdP down). |
| `localai_chat_sso_mfa` | str (``, `idp-or-local`, `idp`, `local`) | `''` | Second factor: idp-or-local, idp or local. |
| `localai_chat_sso_required_acr` | list[str] | see defaults/main.yml | acr values the IdP must assert (empty = none). |
| `localai_chat_sso_provisioning` | str (``, `jit`, `jit+pull`) | `''` | jit (account at first login) or jit+pull (also synchronized from the IdP). |
| `localai_chat_sso_sync_adapter` | str (``, `none`, `keycloak`) | `''` | Pull-sync adapter (provisioning jit+pull). |
| `localai_chat_sso_sync_client_id` | str | see defaults/main.yml | Service-account client allowed to read users (pull sync). |
| `localai_chat_sso_sync_admin_url` | str | see defaults/main.yml | Keycloak admin API URL (empty = derived from the issuer). |
| `localai_chat_sso_sync_realm` | str | see defaults/main.yml | Keycloak realm (empty = derived from the issuer). |
| `localai_chat_sso_sync_interval_minutes` | int | see defaults/main.yml | Pull-sync period (5-1440). |
| `localai_chat_sso_sync_max_disable_ratio` | float | see defaults/main.yml | Safety net: a sync disabling more than this share of SSO users changes nothing. |
| `localai_chat_sso_logout_rp_initiated` | bool | see defaults/main.yml | Sign out from the IdP too (RP-Initiated Logout). |
| `localai_chat_sso_logout_backchannel` | bool | see defaults/main.yml | Accept OIDC Back-Channel Logout. |
| `localai_chat_sso_ca_file` | path | see defaults/main.yml | CA bundle of the IdP (absolute host path). |
| `localai_chat_sso_extra` | dict | `{}` | Any other key of `chat.sso` (scopes, claims, client_auth...), merged over the variables above. No secret here. |
| `localai_chat_sso_client_secret` | str | `""` (secret) | OIDC client secret (Ansible Vault), written 0600 to `/etc/local-ai/secrets/chat-sso-client-secret` by the tool. Secret (no_log). |
| `localai_chat_sso_sync_secret` | str | `""` (secret) | Keycloak service-account secret for pull sync (Ansible Vault; sent only with provisioning jit+pull). Secret (no_log). |
| `localai_chat_sso_replace_secrets` | bool | `false` | Send the secrets even when the host already has them (rotation). Otherwise only missing secrets are sent. |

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
| `localai_verify_api_smoke` | bool | `true` | Smoke-test the API front with local-ai api test (host token). |
| `localai_verify_smtp` | bool | `true` | Check the SMTP relay with local-ai doctor --section smtp (EHLO, no mail). |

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
| `localai_uninstall_components` | list[str] (`firewall`, `chat`, `security`, `web`, `api`, `monitoring`, `runtime`, `tuning`, `all`) | `[]` | Remove only these components with `local-ai uninstall --component` (journaled); the tool, config and data stay. Empty (default) = full removal (journal rollback, Ansible-owned files, optional purge). |
| `localai_uninstall_keep_data` | bool | `false` | Web chat component - keep its history and front-end data (`--keep-data`). |
| `localai_uninstall_purge` | bool | `false` | Also delete models, logs, journal, backups and the service account (irreversible). |

<!-- END GENERATED VARIABLES -->
