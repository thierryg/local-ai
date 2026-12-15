# Role `localai.infra.models`

Model downloads, removals and revision switches through local-ai models.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `models`

Install, remove and switch models with local-ai models

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_models_install_missing` | bool | `true` | Download models of localai_models that are not installed. |
| `localai_models_absent` | list[str] | `[]` | Catalog ids to remove (all revisions). |
| `localai_models_switch` | list[dict] | `[]` | Revisions to activate (imperative; pass with -e, not in group_vars). |
| `localai_models_switch[].id` | str | **required** | Catalog id. |
| `localai_models_switch[].revision` | str | **required** | Installed commit SHA or prefix. |
| `localai_models_timeout` | int | `14400` | Seconds allowed per download. |
