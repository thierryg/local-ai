# Automatic OS updates

| | |
|---|---|
| Scope | Operating system packages, installed by the distribution's own update mechanism. Models, runtimes, images and the local-ai tool are pinned and covered by [component updates](component-updates.md). |
| Console | **Operations → OS updates** (`/admin/updates`), JSON API `/admin/api/updates` |
| CLI | `local-ai updates status \| plan \| run \| pending \| changelog PKG \| history \| show ID \| configure` |
| Settings | `updates:` in `/etc/local-ai/config.yaml`; the console and `local-ai updates configure` write the overlay `/etc/local-ai/updates.yaml` (it wins) |
| Units | `local-ai-update.timer` and `local-ai-update.service` (root, the daily run and console runs), `local-ai-update-config.service` (root, one console request: settings, refresh, changelog, reboot) |
| State | `/var/lib/local-ai/updates/` (`state.json`, `pending.json`, `history/*.json`, `changelogs/`, `requests/`); logs in `/var/log/local-ai/updates-*.log` |
| Code | `src/local_ai_infra/updates/`, `cli/updates.py`, `webadmin/updates_view.py` |

## What happens every day

`local-ai-update.timer` starts `local-ai-update.service` at `schedule`, plus a random delay
of up to `random_delay_minutes`. With `Persistent=true`, a run missed while the server was
off happens at the next boot. The service runs `local-ai updates run --unit` as root:

1. **Lock.** One run or console request at a time (`flock` on
   `/var/lib/local-ai/updates/.lock`). A second one reports `skipped`.
2. **Pre-checks.** The run is aborted before any change, with an e-mail, when one of these
   fails: free space (`min_free_mb` on `/` and `/var`, 100 MiB on `/boot`), another
   package manager is running or holds the database lock, `dpkg --audit` reports
   half-configured packages, a local-ai install, upgrade or rollback is in progress, or a
   local-ai operation failed in the last 24 hours without a rollback.
3. **Snapshot.** The installed package versions (`dpkg-query` or `rpm -qa`), the kernels in
   `/usr/lib/modules`, and the health of the services: active `local-ai-*` units, each
   enabled runtime's `/health`, the API front `/readyz`, and `nvidia-smi -L` when present.
4. **Metadata refresh** (`apt-get update`, `zypper refresh`; dnf refreshes by itself),
   then the **pending list** is recomputed and cached for the console.
5. **Native updater**, with the holds applied (see the table below). It gets
   `max_runtime_minutes`. When the time is up it receives SIGTERM and has 15 minutes to stop
   cleanly. It never receives SIGKILL, because an interrupted dpkg or rpm transaction is
   much worse than a late one (`KillMode=process`, as in Debian's `apt-daily-upgrade.service`).
6. **What changed.** The second snapshot is compared to the first (upgraded, installed,
   removed).
7. **Restarts.** Services that still map a deleted shared library (`/proc/PID/maps`) are
   restarted with `systemctl try-restart`, if `restart_services` is on. The inference
   runtimes (`local-ai-llama`, `local-ai-vllm`, `ollama`) are **never** restarted
   automatically, because a restart reloads the model. They are listed as "restart pending"
   instead.
8. **Post-checks.** A check is reported as a regression only if it passed before the run
   and fails after it. A runtime that was already down is not blamed on the update. A new
   kernel without the DKMS modules (NVIDIA) built for it is also a regression.
9. **Reboot required?** `/run/reboot-required` or `needrestart -b` (Debian/Ubuntu),
   `dnf needs-restarting -r` (exit 1), `zypper needs-rebooting` (exit 102), or a new
   directory in `/usr/lib/modules`.
10. **Report.** The run is saved in `history/ID.json` (the last 200 are kept). The state
    is updated (last run, last success, reboot required since, held security updates since,
    alert). The report is e-mailed according to `notify`. When packages changed, a
    vulnerability re-scan is started (`local-ai-security-scan.service`).
11. **Reboot**, only with `reboot: when-required`, after a successful run, inside
    `reboot_window`, and only when the API front reports zero in-flight inference requests
    (`local_ai_api_in_flight_requests` on the internal metrics port). If the API front
    cannot be reached, the reboot is deferred. The reboot itself is `shutdown -r +2`.

**No automatic rollback.** Package downgrades are not reliably supported by any of these
package managers: maintainer scripts, database migrations and configuration changes are not
reversible. When a post-check fails, the run is `failed`:

- an `[local-ai] ACTION REQUIRED` e-mail lists the regression and every package that
  changed;
- the console shows a red banner until a later run succeeds;
- `local-ai doctor` reports the failure.

Recovery is manual and described in the report:

1. Read the native log.
2. Restart the failed unit.
3. If needed, downgrade the culprit with the package manager (`apt-get install PKG=VERSION`,
   `dnf downgrade PKG`, `zypper install --oldpackage PKG-VERSION`) and add it to `hold`.
4. On a snapshot-capable root file system (btrfs + snapper on openSUSE), roll back the
   snapshot that zypper took.

## Settings

```yaml
updates:
  mode: security              # security | all | notify | off
  schedule: "03:00"           # daily, server time (HH:MM)
  random_delay_minutes: 60    # 0..360
  hold_gpu_stack: true        # NVIDIA driver/CUDA/container toolkit, ROCm
  hold_kernel: false
  hold: []                    # extra package globs, e.g. ["postgresql*"]
  reboot: never               # never | when-required
  reboot_window: "03:00-05:00"
  notify: on-change           # on-change | always | errors
  max_runtime_minutes: 120    # 10..720
  min_free_mb: 1024
  restart_services: true
  reboot_warning_days: 7      # doctor warns when a reboot has been pending longer
  hold_warning_days: 30       # doctor warns when a held package has had a security update for longer
```

- **`mode`**
  - `security` installs security updates only.
  - `all` installs every update from the configured repositories, but never a release
    upgrade.
  - `notify` lists the pending updates and e-mails them, and installs nothing.
  - `off` disables the timer. `local-ai updates run` still works by hand.
- **Why `security` by default.** It fixes vulnerabilities with the smallest change set. A
  normal update can change behavior (new upstream versions on Fedora or Arch). The other
  updates are listed in the console and can be installed with one click.
- **Why `hold_gpu_stack: true`.** A driver, CUDA or ROCm update unloads or replaces kernel
  modules and user-space libraries in use. Inference breaks until a reboot, or until DKMS
  rebuilds the modules, sometimes for a CUDA version the runtimes were not built for. Update
  these packages in a maintenance window: **Update held package** in the console, or
  `local-ai updates run --scope packages -p NAME --allow-held`.
- **Why `hold_kernel: false`.** A new kernel only takes effect at the next reboot, and
  holding it blocks kernel security fixes. The post-check catches a kernel that has no
  NVIDIA DKMS module.
- **Why `reboot: never`.** A reboot unloads the models and interrupts users. When a reboot
  is required, the report says so, the console shows it, and the doctor warns after
  `reboot_warning_days`.
- The `hold` globs accept letters, digits, `.+-_:` and `*?`. They are rendered as anchored
  regular expressions (apt) or used as-is (dnf `excludepkgs`, zypper locks).
- Environment override, as for every section: `LOCAL_AI__UPDATES__MODE=notify`.
- E-mail goes through the SMTP settings of [smtp.md](smtp.md). The recipients are the same as
  for the CVE alerts: the administrators' addresses plus `alerts.recipients`.
- The daily e-mail also includes the summary of available component updates (models,
  runtimes, images) from `local_ai_infra.components.updates.component_updates_summary`.
  Those updates stay manual.

## Mechanism per distribution

These sources were checked on 2026-12-15 in disposable containers (`debian:13`,
`ubuntu:24.04`, `rockylinux:9`, `almalinux:10`, `fedora:44`, `opensuse/leap:16.0`) and
against the documentation below.

| Distribution | Mechanism | What local-ai writes | Holds |
|---|---|---|---|
| Debian 12/13, Ubuntu 22.04/24.04 | `unattended-upgrades` (u-u 2.12 on Debian 13, 2.9.1+nmu4ubuntu1 on Ubuntu 24.04) | `/etc/apt/apt.conf.d/52local-ai-unattended-upgrades`, `/etc/needrestart/conf.d/50-local-ai.conf` | `Unattended-Upgrade::Package-Blacklist` (regular expressions) |
| RHEL/Rocky/Alma 9 and 10 | `dnf-automatic` (dnf 4.14 on Rocky 9, dnf 4.20 on Alma 10) | `/etc/local-ai/updates/dnf-automatic.conf` (private: the distribution's `automatic.conf` is untouched) | `excludepkgs` in its `[base]` section |
| Fedora (dnf5) | `dnf5 automatic` (dnf5 5.4) | `/etc/dnf/automatic.conf.d/50-local-ai.conf` | `excludepkgs` in its `[base]` section |
| openSUSE Leap 16, SLES 15/16 | `zypper patch` (zypper 1.14) | zypper locks with the comment `local-ai-updates` | `zypper addlock --comment local-ai-updates` |
| Arch Linux | notify-only (`checkupdates`) | nothing | - |
| Alpine, NixOS, Gentoo, openSUSE Tumbleweed | detect-only | nothing | - |

### Debian and Ubuntu

- **Our drop-in.**
  - It uses `#clear` on `Unattended-Upgrade::Origins-Pattern` and `Allowed-Origins`, then
    sets our own origins:
    - `security`: Debian `label=Debian-Security`, codename and codename-security; Ubuntu
      `-security`, `UbuntuESMApps -apps-security` and `UbuntuESM -infra-security`.
    - `all` adds the Debian point releases and `-updates`.
  - It sets `Package-Blacklist`, `Automatic-Reboot "false"` and `Mail ""`.
  - It sets `APT::Periodic::Unattended-Upgrade "0"`. `apt-daily-upgrade.service` then no
    longer runs u-u, while `apt-daily.timer` keeps refreshing the lists. The timer units
    themselves are not modified.
- **Why the native runner sees our settings.** `unattended-upgrade` never reads
  `APT::Periodic`; only `/usr/lib/apt/apt.systemd.daily` does. So `unattended-upgrade -v`,
  started by our service, applies our origins and blacklist.
- `Package-Blacklist` is the only key read by u-u 2.9 and 2.12 (there is no
  `Package-Blocklist`). Its entries are matched with `re.match`.
- **needrestart.** Our drop-in excludes the runtime units from automatic restarts:
  `$nrconf{override_rc}{qr(^local-ai-(llama|vllm)\.service$)} = 0` and the same for
  `ollama.service`.
- **Console scopes** ("Update selected", security, all) run
  `apt-get install --only-upgrade -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold -- NAMES`.
  The list of names comes from the root-owned pending list.
- **Changelog.** `apt-get changelog PKG` downloads it from the distribution's changelog
  server. Only the entries newer than the installed version are kept. If the server cannot be
  reached (proxy, TLS interception), the page shows the error.
- **Sources:**
  - [unattended-upgrade(8)](https://manpages.debian.org/trixie/unattended-upgrades/unattended-upgrade.8.en.html)
  - [unattended-upgrades 2.12 source](https://sources.debian.org/src/unattended-upgrades/2.12/unattended-upgrade/)
    and its [default configuration](https://sources.debian.org/src/unattended-upgrades/2.12/data/50unattended-upgrades.Debian/)
  - [apt.systemd.daily](https://sources.debian.org/src/apt/3.0.4/debian/apt.systemd.daily/)
  - [apt.conf(5)](https://manpages.debian.org/trixie/apt/apt.conf.5.en.html) (`#clear`)
  - [needrestart batch mode](https://github.com/liske/needrestart/blob/master/README.batch.md)
    and [needrestart.conf](https://github.com/liske/needrestart/blob/master/ex/needrestart.conf)
  - [Ubuntu unattended-upgrades](https://launchpad.net/ubuntu/+source/unattended-upgrades)

### RHEL, Rocky, AlmaLinux (dnf 4)

- **Configuration.** Our private configuration is passed as a positional argument:
  `dnf-automatic /etc/local-ai/updates/dnf-automatic.conf --installupdates`. It contains:
  - `upgrade_type = security|default`
  - `apply_updates = no` (the CLI flag decides)
  - `reboot = never`
  - `emit_via = stdio`
  - `[base] excludepkgs`
- **Dry run.** `--no-installupdates --no-downloadupdates`.
- **Native timers.** `dnf-automatic*.timer` are disabled (single scheduler) and recorded in
  `state.json`. `local-ai uninstall` enables them again.
- **Console scopes** run `dnf upgrade -y -- NAMES`.
- **Advisories.** `dnf updateinfo list --security --updates`, with links to the Red Hat,
  Rocky or Alma errata pages.
- **Changelog.** `dnf changelog --upgrades PKG` (dnf-plugins-core), plus
  `dnf updateinfo info` for the advisories.
- **Reboot.** `dnf needs-restarting -r`: exit 1 means a reboot is needed.
- **Sources:**
  - [dnf-automatic](https://dnf.readthedocs.io/en/latest/automatic.html)
  - [dnf.conf](https://dnf.readthedocs.io/en/latest/conf_ref.html)
  - [dnf commands](https://dnf.readthedocs.io/en/latest/command_ref.html)
  - [needs-restarting](https://dnf-plugins-core.readthedocs.io/en/latest/needs_restarting.html)

### Fedora (dnf5)

- **Configuration.** `dnf5 automatic` has no option to pass a configuration path. Our
  settings are a drop-in in `/etc/dnf/automatic.conf.d/`. Its `[base]` section overrides
  `dnf5.conf` for the automatic run only.
- **Native timers.** `dnf5-automatic.timer` and `dnf-automatic.timer` are disabled and
  recorded.
- **Advisories.** `dnf advisory list` (alias `updateinfo`), with links to Bodhi.
- **Sources:**
  - [dnf5 automatic](https://dnf5.readthedocs.io/en/latest/dnf5_plugins/automatic.8.html)
  - [dnf5.conf](https://dnf5.readthedocs.io/en/latest/dnf5.conf.5.html)
  - [advisory](https://dnf5.readthedocs.io/en/latest/commands/advisory.8.html)
  - [needs-restarting](https://dnf5.readthedocs.io/en/latest/dnf5_plugins/needs_restarting.8.html)

### openSUSE Leap 16, SLES

- **Commands.**
  - `security`: `zypper --non-interactive patch --skip-not-applicable-patches --category security`
  - `all`: the same without `--category`
- **Exit codes.**
  - 103: zypper updated itself, so the command is run again.
  - 102: a reboot is needed.
  - 106: some repositories were skipped (warning).
- **Holds** are zypper locks carrying our comment. Locks with any other comment are never
  touched. A console update of a held package removes our lock, updates, and puts the lock
  back.
- **Native timer.** `os-update.timer` is disabled when it is enabled, and restored on
  uninstall.
- **Security status.** It is known per patch, not per package. The console lists the patches
  separately.
- **Sources:**
  - [zypper(8)](https://manpages.opensuse.org/Tumbleweed/zypper/zypper.8.en.html)
  - [os-update(8)](https://manpages.opensuse.org/Leap-16.0/os-update/os-update.8.en.html)
  - [SLES 15 online update](https://documentation.suse.com/sles/15-SP6/html/SLES-all/cha-onlineupdate-you.html)

### Arch, Alpine, NixOS, Tumbleweed

- **Arch Linux** is notify-only. Partial upgrades are unsupported and an unattended
  `pacman -Syu` can need manual intervention
  ([System maintenance](https://wiki.archlinux.org/title/System_maintenance)). The daily run
  lists the updates with `checkupdates`
  ([checkupdates(8)](https://man.archlinux.org/man/checkupdates.8)) and e-mails them.
- **Alpine** is detect-only. `apk-autoupdate` is only in the testing repository.
- **NixOS** is detect-only. Use `system.autoUpgrade` in `configuration.nix`
  ([manual](https://nixos.org/manual/nixos/stable/#sec-upgrading-automatic)).
- **Tumbleweed** is detect-only, because it is a rolling release: `zypper dup` with
  snapshots is the supported path.
- **Fedora Atomic / ostree** systems are skipped (`ConditionPathExists=!/run/ostree-booted`).

## Console (Operations → OS updates)

- **Status.** Mechanism, mode, holds, next and last run, reboot required, pending counts.
  While the last run has failed, a red banner is shown.
- **Pending package updates.** For each package:
  - installed → candidate version, repository
  - security flag, with advisory ids linked to their official pages (Debian security
    tracker, Ubuntu USN, Red Hat / Rocky errata, Fedora Bodhi, cve.org)
  - held flag with its reason
  - reboot hint (kernel, glibc, systemd, GPU driver, firmware)
  - a link to the changelog

  The list comes from the last refresh. **Refresh the list** starts a root job that updates
  it.
- **Changelog.** It is fetched on demand by the root unit, capped at 64 KiB, cached, and
  rendered as escaped text. Only the entries newer than the installed version are shown.
- **Buttons.**
  - **Run now**: the configured policy.
  - **Install security updates**.
  - **Update all**: held packages are excluded.
  - **Update selected**.
  - **Update held package**: a confirmation checkbox is required, and the warning is
    repeated on the confirmation page.
  - **Reboot now**: only when a reboot is required. It is refused while inference requests
    are in flight, unless forced.

  Every action asks for confirmation and runs as a job (Jobs page). It is audited:
  `updates.run`, `updates.configure`, `updates.refresh`, `updates.changelog`,
  `updates.reboot`, and `updates.report` for the e-mail.
- **Policy** form: written through the root unit, validated twice (console and root).
- **History** of the runs, and one page per run with the checks before and after, what
  changed, the restarts, the native output and the recovery steps.

**Privilege model.** The console runs as the unprivileged `local-ai` user.

1. It writes a request (`/var/lib/local-ai/web/update-requests/request.json` or
   `run.json`, mode 0600, valid for 15 minutes).
2. It starts `local-ai-update-config.service` or `local-ai-update.service`, which the polkit
   rule allows (`local-ai-*` units).
3. The root unit reads the request with `O_NOFOLLOW`, size-limited, and validates it again.
   Package names must be in the root-owned pending list, and held packages need
   `allow_held`.
4. The console follows the request through its log and result files in
   `/var/lib/local-ai/updates/requests/`.

No package name typed in the browser ever reaches a command line unless it is in that list.

### JSON API

| Method | Path | Body | Effect |
|---|---|---|---|
| GET | `/admin/api/updates` | | status, pending, history, banner, doctor checks |
| GET | `/admin/api/updates/pending` | | cached pending list |
| GET | `/admin/api/updates/history[?limit=N]` | | run summaries |
| GET | `/admin/api/updates/history/{id}` | | one run report |
| GET | `/admin/api/updates/changelog/{package}` | | cached changelog (404 if not pending) |
| GET | `/admin/api/updates/requests/{rid}` | | result of a bridge request |
| POST | `/admin/api/updates/settings` | `{"confirm": true, "mode": ...}` | configure (job) |
| POST | `/admin/api/updates/refresh` | `{"confirm": true}` | refresh the pending list (job) |
| POST | `/admin/api/updates/changelog` | `{"confirm": true, "package": "libc6"}` | fetch a changelog (job) |
| POST | `/admin/api/updates/run` | `{"confirm": true, "scope": "default\|security\|all\|packages", "packages": [...], "allow_held": false}` | run (job) |
| POST | `/admin/api/updates/reboot` | `{"confirm": true, "force": false}` | reboot in 1 minute (job) |

POST requests need the session's `X-CSRF-Token` header, like every console API.

## CLI

```
local-ai updates status [--json]          # mechanism, policy, timer, last run, reboot, pending
local-ai updates plan [--json]            # what install/configure would change
local-ai updates run [--dry-run] [--scope default|security|all|packages] [-p PKG]... [--allow-held]
local-ai updates pending [--refresh]      # the cached list; --refresh (root) recomputes it
local-ai updates changelog PKG            # root: fetch and cache; otherwise the cached copy
local-ai updates history [--limit N]
local-ai updates show ID
local-ai updates configure --mode all --hold 'postgresql*' --reboot when-required --reboot-window 02:00-04:00
```

The exit codes follow the other commands: 0 on success (also `no-change`, `notify`,
`dry-run`, `skipped`), the "aborted" code for `aborted` or `refused`, and the failure code
for `failed`.

## Doctor

`updates_status(ctx)` contributes these checks:

- the mode is not `off`
- the timer is installed and enabled
- the last run did not fail and was not aborted
- a successful run happened in the last 48 hours
- the native tool is installed
- a reboot has not been pending for more than `reboot_warning_days`
- a held package has not had a security update pending for more than `hold_warning_days`

## Unverified points

- **RHEL 10.** That it uses dnf 4 (not dnf5) was checked on AlmaLinux 10 (dnf 4.20) only.
  Red Hat's "Considerations in adopting RHEL 10" page could not be fetched (HTTP 403).
- **SLES 16.** The YaST online update was replaced by Cockpit and `zypper`. The use of
  `zypper patch` is assumed to be identical to Leap 16, but this was not tested on a
  registered SLES.
- **Alpine.** The status of `apk-autoupdate` comes from pkgs.alpinelinux.org (testing). The
  Alpine wiki could not be fetched (HTTP 403).
- **dnf 4 `--installupdates`.** Combined with a configuration path given as a positional
  argument, it was checked with `dnf-automatic --help` and a dry run on Rocky 9 only. Its
  behavior on RHEL 9 proper is assumed to be identical.
