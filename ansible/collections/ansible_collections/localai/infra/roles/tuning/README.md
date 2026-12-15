# Role `localai.infra.tuning`

Host and runtime optimizations through local-ai tune.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `tuning`

Apply or revert optimizations with local-ai tune

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_tuning_action` | str (`apply`, `revert`) | `apply` | `tune apply` with the shared localai_tuning_* settings, or `tune revert`. |
| `localai_tuning_revert_ids` | list[str] | `[]` | Optimization ids to revert (empty = all recorded). |
| `localai_tuning_drift_is_failure` | bool | `false` | Fail when `tune status` reports drift (exit 14). |
