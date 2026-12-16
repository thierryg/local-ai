# Ansible collection `localai.infra`

Deploys and operates [local-ai-infra](../../../../../README.md) on a fleet. Ansible
**orchestrates** the `local-ai` CLI; it never re-implements what the tool does
(installation, transactions, backups, rollback, verification). Full documentation:
[docs/deployment/ansible.md](../../../../../docs/deployment/ansible.md).

| Role | Runs | Purpose |
|---|---|---|
| `common` | - | Shared paths, CLI environment, exit-code policy, deployment model |
| `preflight` | `local-ai --json system check` | Host prerequisites, readiness gate, reports |
| `tool` | `python -m venv`, `pip install` | Python >= 3.11 (distro or uv), venv, wheel |
| `config` | template + `localai_config_check.py` | `config.yaml` validated by the tool's schema, secrets |
| `server` | `local-ai --json install` | Install/upgrade; JSON report -> changed/failed |
| `models` | `local-ai models install/remove/switch` | Day-2 model management |
| `tuning` | `local-ai tune apply/revert/status` | Day-2 optimizations |
| `monitoring` | `local-ai monitoring install` | Day-2 monitoring stack |
| `webconsole` | `local-ai web setup` | Day-2 console / TLS |
| `chat` | `local-ai chat groups add`, `chat users add` | Web chat groups and accounts (created once; no tokens) |
| `clients` | `local-ai clients configure` | Workstation client configs |
| `verify` | read-only probes | Deep health checks, JSON/Markdown reports |
| `backup` | `community.general.archive` | Config + journal archive with retention |
| `rollback` | `local-ai rollback OP_ID` | Confirmed journal rollback |
| `uninstall` | rollback + file removal | Confirmed removal, optional purge |

Filters (`plugins/filter/localai.py`): `cli_json`, `install_changes`, `ss_listeners`,
`exposure_violations`, `check_summary`, `mount_for`, `runtime_endpoint`, `http_check`,
`missing_headers`, `new_operations`, `prune`, `chat_names`, `secret_values`,
`secret_violations`, `iac_patterns`, `sso_assignments`, `alert_set_args`.
