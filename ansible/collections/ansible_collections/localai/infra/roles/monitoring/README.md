# Role `localai.infra.monitoring`

Monitoring and logging stack (re)installation through local-ai monitoring install.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `monitoring`

(Re)install the monitoring stack with local-ai monitoring install

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_monitoring_allow_unverified_download` | bool | `false` | Pass --allow-unverified-download. |
| `localai_monitoring_no_verify` | bool | `false` | Pass --no-verify (skip the tool's readiness checks). |
| `localai_monitoring_timeout` | int | `3600` | Seconds allowed for the installation. |
