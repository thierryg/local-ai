# Role `localai.infra.backup`

Archive of configuration, journal and models.lock with retention.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `backup`

Archive configuration and state with retention

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_backup_paths` | list[path] | see defaults/main.yml | Paths archived (missing ones are skipped). |
| `localai_backup_keep` | int | `10` | Archives kept on the host. |
| `localai_backup_fetch` | bool | `false` | Copy the archive to the controller. |
| `localai_backup_fetch_dir` | path | see defaults/main.yml | Controller directory receiving archives. |
