# Role `localai.infra.server`

Runs local-ai install and maps its JSON report and exit code to changed/failed.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `server`

Run local-ai install (check, plan, apply, verify, rollback on failure)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_install_mode` | str (`apply`, `dry-run`) | `apply` | dry-run runs `local-ai --dry-run install` and never reports changed. Check mode forces dry-run. |
| `localai_install_skip_check` | bool | see defaults/main.yml | Pass --skip-check (default true only with a relocated root). |
| `localai_install_allow_unsupported` | bool | `false` | Pass --allow-unsupported (Tier 3 distributions). |
| `localai_install_skip_packages` | bool | `false` | Pass --skip-packages (distribution packages managed elsewhere). |
| `localai_install_allow_unverified_download` | bool | `false` | Pass --allow-unverified-download (not recommended). |
| `localai_gpu_driver` | str | `auto` | GPU driver step (`--gpu-driver`): auto (install the NVIDIA driver only for a GPU supported for inference without a working driver), none, or a Debian/Ubuntu package name. A driver install requires a reboot, then a second run switches to the GPU. |
| `localai_gpu_driver_replace` | bool | `false` | Pass --gpu-driver-replace (remove NVIDIA driver packages of another branch). |
| `localai_ssh_guard` | bool | `true` | SSH brute-force protection: fail2ban sshd jail written by the installer (incremental bans, ban action of the active firewall manager, current SSH sessions never banned). false passes `--no-ssh-guard`. Tuning: firewall.ssh_guard in localai_config_extra. |
| `localai_install_force` | bool | `false` | Global --force (replace files not managed by local-ai; backups kept). |
| `localai_install_extra_args` | list[str] | `[]` | Extra install options appended verbatim (new tool options). |
| `localai_install_timeout` | int | `7200` | Seconds before Ansible stops waiting for the install. |
| `localai_install_poll` | int | `10` | Polling interval of the asynchronous install, in seconds. |
