# Role `localai.infra.common`

Shared paths, CLI conventions and exit-code policy of the localai.infra collection.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `common`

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

## `common` (entry point `journal_snapshot`)

Snapshot of the operation journal (local-ai rollback --list)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_journal_snapshot_var` | str | **required** | Name of the fact receiving the list of journal entries. |
