# Installation

`local-ai install` turns a supported GNU/Linux host into a local AI inference server: one or
more inference runtimes as hardened systemd units bound to loopback, an API token, the
selected models, host optimizations, the monitoring and logging stack and the web
administration console. It is **transactional** (any failure rolls back), **idempotent** (a
second run changes nothing) and **auditable** (operation log + change journal).

Facts in this page were verified on 2026-12-15 (sources: `docs/research/*.md`).

## 1. Prerequisites

| Requirement | Detail |
|---|---|
| Distribution | Tier 1 or Tier 2 (decision D-07): Ubuntu 24.04/26.04, Debian 13, RHEL/Rocky 9/10 (Tier 1); Ubuntu 22.04, Debian 12, EL8, Alma, Oracle, Fedora, Leap 16, SLES 15/16, Mint 22, Arch (Tier 2). Tier 3 only with `--allow-unsupported`; anything else is refused. |
| Init system | systemd running as PID 1. Without systemd the installer stops with exit 3 (no fake service support). |
| Privileges | root (`sudo`). `--dry-run` and `--check-only` work without root. |
| Network | `github.com` (llama.cpp release), `docker.io` (vLLM image), Hugging Face (models). |
| Disk | Runtime (25 MiB CPU build to ~700 MiB CUDA build) + models; `models.min_free_disk_gib` (default 20 GiB) is kept free. |
| GPU stack | Installed beforehand (driver, and for vLLM the NVIDIA Container Toolkit ≥ 1.18 with CDI). `local-ai system check` reports what is missing. |

## 2. Check the host first

```bash
local-ai system check            # full readiness report (hardware, drivers, disk, ports)
sudo local-ai install --check-only
echo $?                          # 0 READY, 14 READY_WITH_WARNINGS, 4 NOT_READY
```

`--check-only` runs stages 0 and 1 only (no root needed, nothing written).

## 3. Step by step

```bash
# 1. Preview everything; nothing is changed, the plan is printed.
sudo local-ai --dry-run install --models Qwen/Qwen3-8B-GGUF

# 2. Install (interactive: questions are asked up front, then one confirmation).
sudo local-ai install --models Qwen/Qwen3-8B-GGUF

# 3. Non-interactive (automation): review the dry-run plan, then
sudo local-ai --yes install --models Qwen/Qwen3-8B-GGUF \
    --web-domain ai.example.lan --tls-mode internal --admin-user admin \
    --admin-password-file /root/local-ai-admin.pw

# 4. Check
local-ai runtime status llama.cpp
```

`--yes` may be given before or after `install`.

## 4. Options

Global options (`--dry-run`, `--yes`, `--force`, `--no-rollback`, `--json`, `-v`, `--config`)
apply to every command; see `local-ai --help`.

| Option | Effect |
|---|---|
| `--runtime NAME` (repeatable or `a,b`) | `llama.cpp` (default), `vllm`, `ollama`. Default: runtimes `enabled` in the configuration. |
| `--models ID,...` | Catalog ids to install (overrides `models.selected`). |
| `--select-models` | Interactive model selection (also offered when interactive and nothing is configured). |
| `--skip-check` | Skip the readiness check (hardware inventory still used when available). |
| `--check-only` | Stop after pre-flight; exit 0 / 14 / 4. |
| `--skip-packages` | Do not install distribution packages (Gentoo/NixOS, air-gapped hosts). |
| `--allow-unsupported` | Allow Tier 3 distributions (no support claim). |
| `--allow-unverified-download` | Accept a release asset or image without a pinned digest (a warning prints the computed SHA-256). Never needed with the shipped pins. Also required for a `runtimes.<name>.version` override that has no integrity data in `config/runtime-versions.toml` (see below). |
| `--gpu-driver auto\|none\|PACKAGE` | GPU driver step (stage 3, [GPU driver](#gpu-driver)). `auto` (default with `--yes`; interactive runs ask when there is something to decide) installs the NVIDIA driver **only** when a GPU is supported for inference (compute capability >= 5.0) and no working driver is bound. `none` skips the step. A package name (Debian/Ubuntu, e.g. `nvidia-driver-580-server-open`, or `nvidia-driver-470-server` for monitoring a Kepler card) installs that package. |
| `--no-ssh-guard` | Do not configure the fail2ban SSH brute-force protection (`sshd` jail with incremental bans, current SSH sessions never banned; see [firewall.md §4.1](../administration/firewall.md#41-ssh-brute-force-protection-fail2ban)). |
| `--gpu-driver-replace` | Allow the step to remove NVIDIA driver packages of **another branch** already installed (critical confirmation, like `--expose-lan`). Without it they are never removed, and the step installs nothing while they are present. |
| `--expose-lan` | Configure the API **front** on `0.0.0.0` (critical confirmation). Runtimes always stay on loopback. |
| `--no-monitoring` | Do not install the monitoring and logging stack. |
| `--monitoring-components a,b` | Install only these monitoring components (names from the plan). |
| `--no-web` | Do not install the web administration console. |
| `--chat builtin\|openwebui\|librechat` | Web chat front end (default: asked interactively; `builtin` in non-interactive mode when the console is installed, otherwise skipped). Needs the web console. |
| `--no-chat` | Do not install the web chat (an installed one is left as it is). |
| `--chat-port N` | Public HTTPS port of the chat (default 443). |
| `--chat-mfa off\|optional\|required` | Two-factor (TOTP) policy of the chat users (`chat.mfa`). |
| `--admin-mfa off\|optional\|required` | Two-factor policy of the console administrators. |
| `--language LANG` | Default language of the console and the chat (`web.default_language`, `chat.default_language`; codes from `local_ai_infra.i18n`, e.g. `en`, `fr`). Each user can change it in their account. Interactive runs ask, listing the native names; the default answer is the configured value, else the system locale's language (`LC_ALL`, `LC_MESSAGES`, `LANG`) when available, else English. Non-interactive runs keep the configured value (English on a first install). An unknown code exits with code 2. |
| `--chat-language LANG` | Default language of the chat only (overrides `--language` for `chat.default_language`). |
| `--smtp-host`, `--smtp-port`, `--smtp-security starttls\|tls\|none`, `--smtp-user`, `--smtp-password-file FILE`, `--smtp-from` | Console outgoing mail (chat invitations, password resets), written to `/etc/local-ai/smtp.yaml` and `/etc/local-ai/secrets/smtp.password` (0600). `none` only towards a loopback relay. Interactive runs ask for the relay (empty = none). |
| `--no-api-front` | Do not install the authenticated API front (`local-ai-api.service`). Also skipped when `api_front.enabled: false`. |
| `--web-port N`, `--web-domain NAME` | Web console listener and DNS name. |
| `--tls-mode letsencrypt\|internal\|provided` | Certificate source: ACME (Let's Encrypt), Caddy internal CA, or your files. |
| `--acme-email`, `--tls-cert`, `--tls-key` | ACME account / provided certificate and key. |
| `--admin-user NAME`, `--admin-password-file FILE` | Web console administrator. The password is **never** an argument: a file or an interactive prompt (no echo). The file is the **initial** password: it is applied only when the account is created; a later run ignores it (a password changed since is kept). Change it with `local-ai web set-password` or in the console. |
| `--no-tuning` | No host optimizations and no tuned runtime profile (upstream defaults). |
| `--tuning-profile safe\|balanced\|max` | Optimization aggressiveness (default `balanced`). |
| `--tune-include ID,...`, `--tune-exclude ID,...` | Force or skip individual optimizations. |
| `--no-security-scan-timer` | Do not install (or remove) `local-ai-security-scan.timer`, the scheduled vulnerability scan that also sends the CVE alert e-mails. Without it, `security.scan_schedule` (`daily` by default, `weekly`, `"off"`) decides; see [SBOM and vulnerabilities, section 10](../security/sbom-and-vulnerabilities.md#10-scheduled-scan). |
| `--timezone ZONE` | Time zone of the server (`time.timezone`, IANA name such as `Europe/Paris`; checked against the host's zoneinfo, exit 2 otherwise). Interactive runs ask, the host's current zone being the default (Enter keeps it). Applied early in stage 3, before any service starts, so logs and certificates carry the right time; displayed in the console and the chat (`time.display`) and editable later in the console (Date & time). |
| `--ntp-server HOST` | NTP server (repeatable; `time.ntp.servers`). Default: the configured list, else the distribution's servers (pool). The NTP client is chrony or systemd-timesyncd (`time.ntp.client: auto` keeps the active one; chrony is installed only when no client exists). An unsynchronized clock after 30 s is a warning, not a failure. Outbound UDP 123. |
| `--no-ntp` | Leave the host's NTP configuration as it is (`time.ntp.enabled: false`; status and warnings are still reported). Another active client (ntpd, openntpd) stops the install with exit 13 unless `--force` or `--no-ntp`. |
| `--updates MODE` | Automatic OS updates (`updates.mode`): `security` (default: security fixes daily), `all`, `notify` (check and e-mail, install nothing), `off`. Interactive runs ask. Installs `local-ai-update.timer` (single scheduler: native timers such as `dnf-automatic` are disabled and restored by `uninstall`); the GPU driver stack is held (`updates.hold_gpu_stack`). When the console saved its own settings (`/etc/local-ai/updates.yaml`, which overrides config.yaml), the explicit choice is written there too. |
| `--update-time HH:MM` | Daily start time of the updates (`updates.schedule`, server local time; default `03:00`, spread over `random_delay_minutes`). |
| `--reboot-policy POLICY` | `never` (default: a pending reboot is reported, never forced) or `when-required` (reboot inside `updates.reboot_window` when no inference request is in flight). |

## 5. What each stage does

Every stage is timed; the summary and `--json` output list them.

| # | Stage | Actions | On failure |
|---|---|---|---|
| 0 | start | Opens `/var/log/local-ai/install-<UTC>.log`; resolves the runtimes. | — |
| 1 | preflight | Distribution and support tier; root; `local-ai system check` (NOT_READY stops with exit 4 unless `--force`); systemd present; hardware inventory. | Nothing changed. |
| 2 | questions | Model selection; GPU driver (only when the step has something to decide); web console answers (port, domain, TLS, admin); web chat; default language; SMTP; time zone and NTP servers; automatic OS updates; host optimizations proposed from the inventory and the selected models (checklist), tuned runtime profile (llama.cpp args, vLLM args, Ollama env). **All questions are asked here**, before any change. | Nothing changed. |
| 2 | plan | Prints the full plan table: packages, service account, directories and modes, configuration file, token, optimizations, runtime (version, backend, asset size, integrity), runtime profile, units, models, monitoring components (version, method, port), web console, ports. Then asks for confirmation; `--expose-lan` adds a critical confirmation. | Exit 15 if declined. |
| 3 | apply | One transaction (`install`): missing packages; GPU driver (see [GPU driver](#gpu-driver)); system user/group `local-ai` (`useradd --system`); directories (`/etc/local-ai` 0751 root:local-ai, traversable but not listable by other accounts so that Caddy (`local-ai-caddy`) reaches `/etc/local-ai/caddy/`; an existing 0750 directory is changed, undone on rollback; `/etc/local-ai/tokens` 0750 root:local-ai (an existing 0700 directory is changed, undone on rollback), `/var/lib/local-ai` 0750, models 0750, logs 0750, cache 0750; `/etc/local-ai/secrets`, `/etc/local-ai/security`, `/var/lib/local-ai/security` and `/var/cache/local-ai/security` 0750 `local-ai:local-ai`, written by the console and the scan timer); `/etc/local-ai/config.yaml` (0640); time zone and NTP client (`time:`, through `timedatectl` and the client's drop-in, before any service starts); API token (0640 root:local-ai); API front unit `local-ai-api.service` (`enable --now`) and its Caddy site `/etc/local-ai/caddy/conf.d/api-front.caddy`; host optimizations; runtime install (download + SHA-256 + extract, or image pull by digest); models (`models install`, at the reviewed revision `components.model_revisions.<id>` when one is pinned); runtime configuration and units (`daemon-reload`, `enable --now`); monitoring and logging stack; web console; web chat; SMTP settings; vulnerability scan timer `local-ai-security-scan.timer` (`security.scan_schedule`, `enable --now`; removed when `"off"`); model and component update units (`local-ai-component-check.timer`, daily read-only check as `local-ai`, enabled when `components.check.enabled`; `local-ai-component-update.service`, root oneshot started by the console); automatic OS updates (`local-ai-update.timer`, native drop-ins, `updates:`); `systemctl reload-or-restart local-ai-caddy` when the API site changed. | Rollback of everything done so far, exit 6 (130 on SIGINT/SIGTERM, 7 if the rollback itself fails). |
| 4 | verify | Per runtime endpoint: health with retries and exponential backoff (llama.cpp `/health` returns 503 while loading; vLLM `/health`; Ollama `/api/version`) up to 300 s; API smoke test `GET /v1/models` with the token; the port must be bound to loopback **only** (psutil, fallback `ss -Hltn`). Then the API front (`GET http://127.0.0.1:8081/readyz`, same retries), time (zone, NTP client, synchronization, offset, RTC: warnings only), automatic updates, monitoring, web console and optimization checks; once the console is up with `web.tls_mode: internal`, the public root certificate of Caddy's local CA is copied to `/etc/local-ai/public/local-ca.pem` (its SHA-256 fingerprint is printed in the summary, to check on the workstations that import it; a missing CA is a warning only). | Runtime failure: `VerificationError`, exit 8, **rollback**. API front/monitoring/web/tuning failure: warning, exit 14 at the end, no rollback. |
| 5 | summary | Components and versions, loopback endpoints, token file path, log file, journal op-id, reboot-required items (optimizations, `GPU driver`), each GPU with its status, next steps. | — |

### Why optional checks do not roll back

The runtimes are the service: if they are not healthy and private, the installation is
wrong and is undone. The monitoring stack, the web console and host optimizations are
operational add-ons; a Grafana that is still starting or an ACME challenge that cannot
complete yet must not remove a working inference server. These failures are reported as
`[WARN]`, the command exits **14 (DEGRADED)**, and the component can be fixed and re-run
(`local-ai install` is idempotent). Their *installation* errors (stage 3) still roll back the
whole transaction, because a half-written configuration is never left behind.

### Monitoring and logging stack

Installed after the runtimes, in the same transaction: Prometheus, node_exporter, the GPU
exporter matching the hardware (DCGM / AMD), smartctl_exporter, Loki, **Grafana Alloy** as log
shipper (Promtail reached end of life on 2026-03-02) and Grafana with provisioned dashboards.
Log flow: **journald + `/var/log/local-ai/*.log` → Alloy → Loki → Grafana**. Disabled by
`--no-monitoring` or `monitoring.stack: none`. Details: `docs/monitoring/`.

### Authenticated API front

`local-ai-api.service` (per-client tokens, model routing, limits) listens on
`127.0.0.1:8081` (`api_front.internal_port`). Caddy publishes it with TLS on
`server.api_port` (8443) through the site file
`/etc/local-ai/caddy/conf.d/api-front.caddy`, which uses the console's TLS mode and names.
The unit and the site file are written right after the API token. Caddy is reloaded after
the console step, and only when the site file changed.

With `--no-web` on a host without the console, the installer does **not** install Caddy for
the API alone. The front then stays on loopback only, and the plan and summary say so. The
reasons are:

- The TLS answers (mode, domain, ACME e-mail or certificate) belong to the console
  questionnaire. Asking them a second time would duplicate it.
- Loopback-only is the safe default of decision D-02.

Running `local-ai web setup` later publishes port 8443, because the console's Caddyfile
imports `conf.d/*.caddy`.

A failed `/readyz` check is a warning (exit 14), not a rollback. The runtimes behind the
front were verified just before and remain usable on loopback. A rollback would also discard
the downloaded models. Fix the cause (`journalctl -u local-ai-api -e`), then re-run
`local-ai install`, which is idempotent.

The tokens directory is `0750 root:local-ai`, so the console and the front (service account)
can read `api-tokens.json` (0640) and `api.token` (0640). The runtimes and the front receive
`api.token` through systemd `LoadCredential=`. The other secrets stay `0600 root`: Grafana
admin password, `vllm.env`, `hf_token`, the console administrators and session key (in
`/etc/local-ai/web/`, 0700).

### Runtime version override

`runtimes.<name>.version` (for example `runtimes.llama_cpp.version: "1.1.0"`) overrides the
version pinned in `config/runtime-versions.toml`. The override is honored only when the pin
file has integrity data for that version:

- llama.cpp: an `[[llama_cpp.alternates]]` entry with `version`, `build`, `commit` and
  `assets` (SHA-256 per file).
- vLLM: an `[[vllm.alternates]]` entry with `version` and `digest`.

Otherwise the installer stops with exit 5 (CONFIG) and a hint. With
`--allow-unverified-download`, the download proceeds without a reference digest and a
warning starting with `UNVERIFIED` is printed:

- llama.cpp: the value must be a build tag such as `b13000`.
- vLLM: the image is pulled by tag.

The security minimum (`min_version`) always applies. For Ollama, which local-ai never
downloads, the value only sets the expected version: a different installed version produces
a warning.

### Web administration console

Installed last (after runtimes and monitoring). Model management, usage, model switching and
GPU usage, behind TLS and an administrator login. TLS modes: `letsencrypt` (needs a public DNS
name and port 80/443 reachability), `internal` (Caddy internal CA; distribute its root
certificate to clients), `provided` (`--tls-cert`/`--tls-key`).

### Web chat

Installed right after the console, before the firewall. Interactive runs ask:

```text
Web chat front end:
  builtin    built-in chat (no extra dependency)
  openwebui  Open WebUI (podman or docker; its license requires keeping its branding)
  librechat  LibreChat (podman or docker, + MongoDB container; MIT)
  none       no web chat
Front end [builtin]:
Chat HTTPS port [443]:
```

Prerequisites per front end: `builtin` none; `openwebui` and `librechat` a container engine
(podman or docker, `chat.container_engine`) and outbound access to `ghcr.io` (and `docker.io`
for MongoDB) unless the pinned images are mirrored. The summary prints the chat URL and the
next step: create chat users in the console (`<console URL>chat-users`) or with
`local-ai chat users add`. A failed chat verification is a warning (exit 13), never a
rollback. Architecture, files and ports per front end: `docs/architecture/web-chat.md` §8.

### GPU driver

Stage 1 detects every GPU on the PCI bus, with or without a driver
(`hardware/gpu_support.py`): NVIDIA generation and compute capability are taken from the
driver when one is bound, otherwise inferred from the `pci.ids` chip name (`GK107GL [Quadro
K2000]` → Kepler, 3.0) or from a device-id range table; VRAM when known; the bound driver;
the installed NVIDIA driver packages; Secure Boot (`mokutil --sb-state`); kernel headers.
Sources: [gpu-stacks.md §7](../research/gpu-stacks.md#7-driver-step-of-local-ai-install).

| GPU | `auto` does | Why |
|---|---|---|
| NVIDIA, compute capability >= 5.0, no driver (or nouveau) | installs the driver (below) | CUDA runtimes need it: llama.cpp CUDA 13.5 build >= 7.5, vLLM >= 7.0, Ollama >= 5.0 |
| NVIDIA, compute capability < 5.0 (Kepler, Fermi) | nothing; warning in the plan and the summary, e.g. `Quadro K2000 (Kepler, compute capability 3.0, 2 GiB): not supported by current CUDA runtimes; inference stays on CPU` | no current CUDA runtime runs on it. The last driver (Kepler: 470 legacy, CUDA <= 11.4) gives monitoring and Vulkan only: `--gpu-driver nvidia-driver-470-server` on explicit request |
| NVIDIA with a working driver | nothing | — |
| NVIDIA, generation unknown | installs only what `ubuntu-drivers` recommends, branch >= 525 | the distribution's modalias table decides |
| AMD | nothing (`amdgpu` is in the kernel: Vulkan works); advice when no driver is bound (firmware) | ROCm userspace is optional and advisory ([gpu-stacks.md §2](../research/gpu-stacks.md#2-amd)) |
| Intel | nothing (`i915`/`xe` are in the kernel); advice when no driver is bound | — |

Per distribution:

- **Ubuntu**: the `-server` (ERD, recommended for compute) variant from
  `ubuntu-drivers list --gpgpu`, `-open` for Turing and newer (open kernel modules need
  Turing), the highest branch. Packages: Canonical's pre-built **signed** kernel modules
  `linux-modules-nvidia-<branch>-server[-open]-<running kernel>` when they exist (Secure Boot
  works without MOK), otherwise `nvidia-dkms-<branch>-server[-open]` and the running kernel's
  headers; `nvidia-driver-<branch>-server[-open]`; `nvidia-utils-<branch>-server`.
- **Debian**: `nvidia-driver` + `firmware-misc-nonfree`, which need the `contrib non-free
  non-free-firmware` components (the installer never edits `sources.list`: when the package
  is not available the step is advisory), plus the running kernel's headers (DKMS).
- **Fedora / RHEL family / SUSE / Arch**: advisory only (RPM Fusion, NVIDIA CUDA repository,
  `nvidia-open`); `--gpu-driver PACKAGE` is refused there.

Safety rules:

- NVIDIA driver packages of another branch already installed (for example
  `nvidia-driver-590` and `nvidia-driver-595` next to `nvidia-dkms-470`) are shown in the
  plan and **never removed automatically**: `auto` then installs nothing, an explicit package
  stops with exit 13, and `--gpu-driver-replace` (critical confirmation) removes them in the
  same apt command.
- The install is one journaled apt command inside the transaction. Its undo purges exactly
  the packages `apt-get -s` reported as newly installed by this step and reinstalls the ones
  it removed: pre-existing packages are never purged (upgrades pulled in by apt are listed in
  the plan and not undone). `/var/lib/local-ai/gpu-driver.json` records what was installed and
  in which boot.
- Secure Boot enabled with a DKMS module: the plan warns that the module loads only after its
  key is enrolled: `sudo mokutil --import /var/lib/shim-signed/mok/MOK.der` (Ubuntu) or
  `sudo mokutil --import /var/lib/dkms/mok.pub` (Debian), a one-time password, a reboot and
  *Enroll MOK* in the MOK manager.
- The driver packages are covered by the automatic updates' GPU hold
  (`updates.hold_gpu_stack`, row `updates.hold_gpu_stack` of the plan).
- On a GPU older than the pinned llama.cpp CUDA build supports (compute capability < 7.5),
  `runtimes.llama_cpp.backend: auto` uses Vulkan (>= 5.0) or the CPU instead of CUDA.

**Two-pass flow (reboot).** A new kernel module is not loaded by the install. Verification
does not fail on it: the runtimes are installed and verified on their **CPU backend**, and
the summary reports `reboot required for: GPU driver`. After the reboot, run
`local-ai install` again: the NVIDIA device nodes now exist, the runtime backend switches to
CUDA (llama.cpp downloads its CUDA build; vLLM becomes possible), and the GPU step reports
`ready`. Until the reboot, the console's GPU page shows *driver installed, reboot required*.

```bash
sudo local-ai --yes install --gpu-driver auto      # pass 1: runtimes on CPU, driver installed
sudo reboot
sudo local-ai --yes install                         # pass 2: runtimes switch to the GPU
```

### Host optimizations

Proposed from the hardware inventory and the selected models (for example CPU governor,
hugepages, NUMA, GPU persistence mode). The selected ones are applied before the runtime units
start, since some are unit drop-ins. Items marked *reboot required* are listed in the summary.

## 6. Files, logs, journal

| Path | Content |
|---|---|
| `/etc/local-ai/config.yaml` | Effective configuration (values different from the packaged defaults). You may edit it: the installer leaves it untouched while its effective settings match the request. |
| `/etc/local-ai/tokens/api.token` | API token (0640 root:local-ai). Its value is never printed; read it with `sudo cat`. |
| `/var/log/local-ai/install-<UTC>.log` | Operation log: every console line, uncolored, timestamped, secrets redacted. Shipped to Loki by Alloy. |
| `/var/log/local-ai/` | `1770 root:local-ai`: the console and the chat append their audit trails (`web-audit.log`, `chat-audit.log`); the sticky bit keeps the service account from deleting or replacing root's operation logs. A POSIX ACL (`setfacl`, package `acl`) lets Alloy's account `local-ai-mon` read the directory and its `*.log` files (default ACL for new files), so the logs reach Loki without giving that account the `local-ai` group (which reads the tokens). |
| `journalctl -u local-ai-llama.service` | Runtime logs. |
| `/var/lib/local-ai/journal/<op-id>.json` | Change journal of the operation (actions, backups, undo commands, status). The directory is `1770 root:local-ai`: the console journals its own transactions there; the sticky bit protects root's records. The model catalog (`/var/lib/local-ai/catalog/`) is `root:local-ai` (read by the console) and the registry of managed files (`managed-files.json`) stays root-only: a process that cannot read it (the console, acting on explicit admin requests) skips the overwrite check. |
| `/var/backups/local-ai/<op-id>/` | Copies of every file replaced by the operation (0600). The directory is `1770 root:local-ai`: the console service (which runs its own transactions) can create its backups there, and the sticky bit keeps it from removing or replacing those of root. It must exist before `local-ai-web.service` starts (`ReadWritePaths=`; a missing path fails the unit with 226/NAMESPACE). |
| `/var/lib/local-ai/managed-files.json` | SHA-256 of every file written by local-ai (conflict detection). |

## 7. Rollback

A failed installation is rolled back automatically (unless `--no-rollback`, for debugging).
A **committed** installation can be undone later:

```bash
local-ai rollback --list
sudo local-ai rollback 20261215T101500Z-3fa9c1
```

The command replays the journal in reverse order inside a new (itself journaled) transaction:
replaced files are restored from their backups, created files are removed, created
directories are removed when empty, recorded undo commands run (`systemctl disable --now`,
`userdel`...). Files modified after the operation are refused unless `--force`. In-process
steps (switching the `current` llama.cpp symlink, extracted release directories) are listed as
*manual action*. Distribution packages and pulled container images are never removed.

### Uninstall

`local-ai uninstall` removes what local-ai installed, in reverse installation order
(`firewall`, `chat`, `security`, `updates`, `components`, `web`, `api`, `monitoring`, `runtime`, `tuning`; `security` is the scan timer, reports kept; `updates` removes `local-ai-update*` and re-enables the distribution's update timers the installer disabled, history kept; `components` removes `local-ai-component-check.timer`/`.service` and `local-ai-component-update.service`, keeps `/var/lib/local-ai/components/updates.json` and the pins in config.yaml; `web` also removes the console's `local-ai-time-apply.service` and the public copy of Caddy's local CA (`/etc/local-ai/public/local-ca.pem`); the host's time zone and NTP configuration are left as they are). Each step is planned first, and the whole
removal runs in one journaled transaction.

```bash
sudo local-ai uninstall --dry-run                     # plan only (or --component runtime ...)
sudo local-ai uninstall --component web --component api
sudo local-ai uninstall                               # every component (= --component all)
sudo local-ai uninstall --purge-config --purge-models  # also data (critical confirmation)
sudo local-ai rollback OP-ID                          # re-install what an uninstall removed
```

- Only files listed in `/var/lib/local-ai/managed-files.json` with an unchanged SHA-256 are
  removed. A file edited since, or not created by local-ai, is kept and listed in the plan
  (`--force` removes an edited file; a backup is kept).
- Units are stopped and disabled (`systemctl disable --now`, undo `enable --now`), then
  removed, followed by one `systemctl daemon-reload`.
- Removing `api` alone reloads Caddy so the console keeps working.
- `chat` removes the front end, its units, the Caddy site and the gateway token; the history
  and session key go too unless `--keep-data`; `users.json` stays (unless `--purge-config`).
  `chat.enabled` is set to `false` in `config.yaml` in the same transaction (only that line;
  comments, other keys and the file mode are kept), so a later `install` does not reinstall the
  chat; a `config.yaml` edited since local-ai wrote it is left alone (the plan says so) unless
  `--force`.
- Removing `runtime` also removes the Ollama hardening drop-in and restarts Ollama
  (`try-restart`).
- `tuning` restores the recorded previous values through the tuning module (same as
  `local-ai tune revert`).
- Kept by default:
  - models (`--purge-models` deletes the store and `models.lock`);
  - configuration, tokens and state (`--purge-config`);
  - backups, the journal and logs;
  - release binaries under `/opt/local-ai` (reported for manual removal);
  - the service account, distribution packages and container images.
- Exit codes: 0, 2 (unknown component), 6 or 7 (failed and rolled back, or rollback failed),
  12 (not root), 15 (declined). `--purge-*` needs a critical confirmation, which `--yes`
  gives explicitly.

## 8. Idempotency

Re-running `local-ai install` with the same request reports `unchanged`, writes no journal and
runs no mutating command: files are compared by SHA-256, units are only restarted when their
configuration or binary changed, the user is only created when missing, packages only when
missing, the token is never regenerated. Changing a request (another model, `--runtime vllm`)
changes only what differs.

## 9. Exit codes

From `local_ai_infra/core/errors.py` (stable public interface):

| Code | Name | Meaning |
|---|---|---|
| 0 | OK | Success. |
| 1 | FAILURE | Unclassified failure (bug or unexpected environment). |
| 2 | USAGE | Invalid arguments or options. |
| 3 | UNSUPPORTED | Distribution, hardware, runtime or init system not supported. |
| 4 | PRECHECK | A pre-flight check failed; nothing was changed. |
| 5 | CONFIG | Invalid or conflicting configuration; nothing was changed. |
| 6 | APPLY | A change failed and was rolled back. |
| 7 | ROLLBACK | A change failed **and** its rollback failed: manual intervention (see the journal). |
| 8 | VERIFY | Changes were applied but post-checks failed (rolled back unless `--no-rollback`). |
| 9 | NETWORK | A download or API call failed. |
| 10 | INTEGRITY | A checksum or digest did not match, or is missing without `--allow-unverified-download`. |
| 11 | RESOURCES | Not enough disk, RAM or VRAM. |
| 12 | PERMISSION | Root privileges or file permissions missing. |
| 13 | CONFLICT | A file not written by local-ai (or edited since) would be overwritten; use `--force` after review. |
| 14 | DEGRADED | Completed with warnings (READY_WITH_WARNINGS, monitoring/web/tuning check failed). |
| 15 | ABORTED | The operator declined a confirmation. |
| 130 | INTERRUPTED | SIGINT/SIGTERM; in-flight changes were rolled back. |

## 10. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Exit 3 `os-release ... not found` | `/etc/os-release` missing (or `LOCAL_AI_ROOT` points to an empty tree). |
| Exit 3 `needs systemd` | Host or container without systemd; run the runtime yourself. |
| Exit 4 `NOT_READY` | Run `local-ai system check`; fix the blocking items or `--force`. |
| Exit 4 `Ollama ... below the security minimum` | Upgrade Ollama to ≥ 0.35.0 (CVE-2026-103663). |
| Exit 10 `refusing an unverified download` | The pin has no SHA-256 for this asset; add it to `config/runtime-versions.toml`. |
| Exit 10 `sha256 mismatch` | Corrupted download or upstream asset changed. Do not override; report it. |
| Exit 13 `refusing to overwrite /etc/...` | The file exists and was not written by local-ai. Review it, then `--force` (backup kept). |
| Exit 8 `health ... 503` | Model still loading after 300 s or failing: `journalctl -u local-ai-llama.service -e`. |
| Exit 8 `GET /v1/models -> 401` | Token mismatch: check `/etc/local-ai/tokens/api.token` and the unit's `LoadCredential=`. |
| Exit 8 `bound to non-loopback` | Something (extra args, another process) listens on the runtime port on a LAN address. |
| Exit 14 after install | Read the `[WARN]` lines: monitoring, web console or optimization checks; fix and re-run. |
| Exit 7 | Inspect `/var/lib/local-ai/journal/<op-id>.json` and `/var/backups/local-ai/<op-id>/`. |
