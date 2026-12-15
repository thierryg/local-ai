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
| `localai_web_admin_user` | str | `''` | Console administrator login (tool default when empty). |
| `localai_web_admin_password` | str | `""` (secret) | Console administrator password. Ansible Vault only; written 0600 and passed by file. Secret (no_log). |
| `localai_tuning_enabled` | bool | `true` | Let the installer apply host optimizations (false = `install --no-tuning`). |
| `localai_tuning_profile` | str (`safe`, `balanced`, `max`) | `balanced` | Optimization risk profile. |
| `localai_tuning_include` | list[str] | `[]` | Optimization ids to force. |
| `localai_tuning_exclude` | list[str] | `[]` | Optimization ids to skip. |

## `common` (entry point `journal_snapshot`)

Snapshot of the operation journal (local-ai rollback --list)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_journal_snapshot_var` | str | **required** | Name of the fact receiving the list of journal entries. |
