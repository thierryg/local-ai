# Role `localai.infra.uninstall`

Confirmed removal (journal rollback, Ansible-owned files, optional data purge).

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `uninstall`

Remove local-ai from a host (confirmed)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_uninstall_confirm` | str | **required** | Must equal the inventory hostname. |
| `localai_uninstall_rollback` | bool | `true` | Roll back the recorded install operation first. |
| `localai_uninstall_purge` | bool | `false` | Also delete models, logs, journal, backups and the service account (irreversible). |
