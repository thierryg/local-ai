# Role `localai.infra.uninstall`

Confirmed removal (components via local-ai uninstall, journal rollback, Ansible-owned files, optional purge).

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `uninstall`

Remove local-ai from a host (confirmed)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_uninstall_confirm` | str | **required** | Must equal the inventory hostname. |
| `localai_uninstall_rollback` | bool | `true` | Roll back the recorded install operation first. |
| `localai_uninstall_components` | list[str] (`firewall`, `chat`, `security`, `web`, `api`, `monitoring`, `runtime`, `tuning`, `all`) | `[]` | Remove only these components with `local-ai uninstall --component` (journaled); the tool, config and data stay. Empty (default) = full removal (journal rollback, Ansible-owned files, optional purge). |
| `localai_uninstall_keep_data` | bool | `false` | Web chat component - keep its history and front-end data (`--keep-data`). |
| `localai_uninstall_purge` | bool | `false` | Also delete models, logs, journal, backups and the service account (irreversible). |
