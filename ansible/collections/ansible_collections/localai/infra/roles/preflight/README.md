# Role `localai.infra.preflight`

Host prerequisites and the tool's readiness report, with per-host and fleet reports.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `preflight`

Host prerequisites and readiness report (read-only)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_preflight_supported_families` | list[str] | `[Debian, RedHat]` | Accepted ansible_facts.os_family values. |
| `localai_preflight_supported_architectures` | list[str] | `[x86_64, aarch64]` | Accepted CPU architectures. |
| `localai_preflight_min_memory_mb` | int | `7680` | Minimum RAM in MiB (below = warn). |
| `localai_preflight_min_free_gib` | int | `30` | Minimum free space per checked path (below = warn). |
| `localai_preflight_paths` | list[path] | `[/opt, /var]` | Paths whose filesystem free space is checked. |
| `localai_preflight_require_systemd` | bool | see defaults/main.yml | Fail without systemd as PID 1 (default true unless the root is relocated). |
| `localai_preflight_system_check` | bool | `true` | Run `local-ai --json system check` when the tool is installed. |
| `localai_preflight_waived_checks` | list[str] | `[]` | Ids of failing `local-ai system check` checks downgraded to warnings (e.g. systemd in containers). |
| `localai_preflight_fail_on_not_ready` | bool | `true` | Fail the host on a FAILED verdict. |
| `localai_preflight_write_reports` | bool | `true` | Write preflight.json/.md per host and the fleet summary on the controller. |
