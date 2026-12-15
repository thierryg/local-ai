# Role `localai.infra.rollback`

Confirmed rollback of one journaled operation through local-ai rollback.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `rollback`

Roll back one journaled operation (explicit and confirmed)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_rollback_op_id` | str | **required** | Operation id (`local-ai rollback --list`) or `last-install`. |
| `localai_rollback_confirm` | str | **required** | The same value typed again (confirmation). |
