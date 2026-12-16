# Dependencies

This page lists everything a deployment needs, for the two supported paths:

* **Path A — standalone installer**: an operator runs `local-ai install` on the server.
* **Path B — Infrastructure as Code**: an Ansible controller drives `local-ai` on one or
  many servers (`ansible/`, see [docs/deployment/ansible.md](../deployment/ansible.md)).

Both paths end with the same software on the server: Ansible orchestrates the installer, it
does not replace it. Versions below are the pins of this repository, verified on
2026-12-15 (`config/*-versions.toml`, `pyproject.toml`, `ansible/requirements.yml`).

Legend: **Auto** = installed by `local-ai install` (or by the Ansible role that calls it);
**Operator** = must exist beforehand (the installer detects it and stops or warns, it never
installs it); **Optional** = only for the feature named.

## 1. Server: operating system and hardware

| Item | Requirement | Who | Checked by |
|---|---|---|---|
| Distribution | Tier 1: Ubuntu 24.04/26.04, Debian 13, RHEL/Rocky 9–10. Tier 2: Ubuntu 22.04, Debian 12, EL8, AlmaLinux, Oracle Linux, Fedora 44–45, openSUSE Leap 16, SLES 15 SP7/16, Mint 22, Arch. Tier 3 (detection only, `--allow-unsupported`): Tumbleweed, Manjaro, Gentoo, NixOS, Alpine | Operator | `local-ai system check` (`distro.tier`) |
| Architecture | x86_64 or aarch64 | Operator | `system check` |
| Init system | systemd (services are systemd units; no fake support for other inits) | Operator | `system check` |
| Kernel features | cgroup v2 recommended | Operator | `system check` |
| CPU | AVX2 recommended for CPU inference (AVX-512/AMX used when present) | Operator | `system check` |
| RAM / VRAM / disk | Depend on the models; the installer refuses a download leaving less than `models.min_free_disk_gib` (default 20 GiB) free | Operator | `system check`, `models inspect` (estimate) |
| Root access | `sudo`/root for the installer (read-only commands need no root) | Operator | installer preflight |

## 2. Server: prerequisites the operator installs

| Item | When needed | Notes |
|---|---|---|
| **Python ≥ 3.11** with `venv` | Always (the tool itself) | Distro defaults range from 3.6 to 3.15. Use the distro's 3.11+ package (`python3.12` on EL8/EL9, `python313` on SUSE 16) or a uv-managed CPython. Ubuntu 22.04 ships 3.10: install a 3.11+ interpreter first. |
| **GPU driver** | NVIDIA / AMD / Intel GPU inference | NVIDIA: open kernel modules (only flavor from branch 620); CUDA 13.x needs driver ≥ 580; with Secure Boot prefer distro-signed drivers (`ubuntu-drivers`, RHEL precompiled streams). AMD: ROCm Core SDK 10.2 (`amdrocm-*`) on supported distros. Intel: compute runtime / Level Zero. See `docs/research/gpu-stacks.md`. |
| **NVIDIA Container Toolkit** (CDI) | vLLM (container method) and the DCGM exporter on NVIDIA hosts | Without it the installer refuses vLLM and skips the DCGM exporter with an explicit reason. |
| **Container engine** (Podman or Docker) | vLLM, DCGM exporter, AMD device-metrics exporter | Not needed for llama.cpp, Ollama or the rest of the monitoring stack. |
| **Ollama ≥ 0.35.0** | Only if Ollama is the chosen runtime | The installer never runs Ollama's `curl \| sh` script; it detects and hardens an existing install and refuses versions below 0.35.0 (CVE-2026-103663). |
| **smartmontools**, **nvme-cli** | Disk health in the monitoring stack | Installed automatically when the smartctl exporter is part of the monitoring plan; otherwise the exporter is skipped with a warning. |
| **DNS name + reachable TCP 80/443** | Web console with Let's Encrypt | Not needed for the `internal` (Caddy local CA) or `provided` certificate modes. |

## 3. Server: what the installer installs

### 3.1 The tool

| Component | Version / constraint | Source |
|---|---|---|
| `local-ai-infra` | this repository (wheel) | built from the repo or a pinned artifact |
| typer, rich, pydantic, httpx, psutil, PyYAML | see `pyproject.toml` `dependencies` | PyPI, into `/opt/local-ai/venv` |
| nvidia-ml-py | extra `nvidia` (NVML GPU metrics) | PyPI |
| fastapi, uvicorn, jinja2, python-multipart, argon2-cffi, cryptography | extra `web` (admin console) | PyPI |

Install with hashes from the lock file for production (`uv pip install --require-hashes`).

### 3.2 System packages (Auto, via the distribution's package manager)

Logical names are mapped per family in `src/local_ai_infra/distributions/packages.py`; an
unmapped name is an error, never a guess.

| Logical package | Debian/Ubuntu | RHEL family | SUSE | Arch | When |
|---|---|---|---|---|---|
| ca-certificates | ca-certificates | ca-certificates | ca-certificates | ca-certificates | always |
| tar | tar | tar | tar | tar | always |
| libgomp | libgomp1 | libgomp | libgomp1 | gcc-libs | llama.cpp |
| vulkan-runtime | libvulkan1, mesa-vulkan-drivers | vulkan-loader, mesa-vulkan-drivers | libvulkan1, Mesa-vulkan-device-select | vulkan-icd-loader | llama.cpp Vulkan backend |
| smartmontools | smartmontools | smartmontools | smartmontools | smartmontools | monitoring (smartctl exporter) |
| nvme-cli | nvme-cli | nvme-cli | nvme-cli | nvme-cli | monitoring (smartctl exporter) |

### 3.3 Runtimes (`config/runtime-versions.toml`)

| Runtime | Pinned version | Method | Integrity |
|---|---|---|---|
| llama.cpp `llama-server` | 1.1.1 (build b12977) | official GitHub release asset per backend (CPU, CUDA, Vulkan, ROCm…) → `/opt/local-ai/llama.cpp/<version>` | SHA-256 per asset; refused without it unless `--allow-unverified-download` |
| vLLM | 0.35.0 (minimum 0.35.0) | official image `docker.io/vllm/vllm-openai`, NVIDIA only | image pinned by digest |
| Ollama | detected (minimum 0.35.0, tested 0.40.22) | existing install, hardened by a systemd drop-in | operator-installed |

### 3.4 Monitoring and logging stack (`config/monitoring-versions.toml`)

| Component | Version | Method |
|---|---|---|
| Prometheus | 3.17.0 | release tarball + SHA-256 |
| Alertmanager | 0.35.1 | release tarball + SHA-256 |
| node_exporter | 1.13.1 | release tarball + SHA-256 |
| smartctl_exporter | 0.15.0 | release tarball + SHA-256 (needs smartmontools) |
| Loki | 3.7.11 | release zip + SHA-256 |
| Grafana Alloy (log shipper; replaces Promtail, EOL 2026-03-02) | 1.23.0 | release zip + SHA-256 |
| Grafana OSS | 13.4.0 | official tarball + SHA-256 |
| NVIDIA DCGM exporter | 4.10.0 | container, pinned by digest (NVIDIA + container engine + toolkit) |
| AMD device-metrics exporter | v1.5.4 | container, pinned by digest (AMD + container engine) |

### 3.5 Web console (`config/web-versions.toml`)

| Component | Version | Method |
|---|---|---|
| Caddy (TLS front: Let's Encrypt, internal CA, or provided certificate) | 2.11.9 | release tarball + SHA-256/SHA-512 |
| htmx (vendored, no CDN at runtime) | 2.0.11 | vendored file with SRI hash |
| Pico.css (vendored in both web UIs, no CDN at runtime; MIT) | 2.1.1 | vendored file, SHA-256 pinned and checked by a unit test |

### 3.6 Web chat (`config/chat-frontends.toml`)

| Component | Version | Method |
|---|---|---|
| Built-in chat (`local-ai-chat.service`, part of the tool) | tool version | Python package |
| Open WebUI (`--chat openwebui`) | 0.14.0 | container, pinned by digest (podman or docker) |
| LibreChat (`--chat librechat`) | 0.8.9 | container, pinned by digest (podman or docker) |
| MongoDB (LibreChat only) | 8.0.20 | container, pinned by digest |

## 4. Network access needed during installation

Outbound HTTPS from the server (or a mirror reachable from it):

| Destination | Used for |
|---|---|
| Distribution package mirrors | system packages |
| `pypi.org`, `files.pythonhosted.org` | the tool's Python dependencies |
| `github.com`, `objects.githubusercontent.com` | llama.cpp, Prometheus stack, Loki, Alloy, Caddy releases |
| `dl.grafana.com` | Grafana |
| `docker.io`, `nvcr.io` | vLLM, DCGM exporter, AMD exporter images, MongoDB (LibreChat) |
| `ghcr.io` | Open WebUI and LibreChat images (`--chat openwebui\|librechat` only) |
| the SMTP relay (`--smtp-host`) | invitation and reset e-mails (runtime, optional) |
| `huggingface.co` (+ its CDN), `registry.ollama.ai` | catalog refresh and model downloads |
| `acme-v02.api.letsencrypt.org` | Let's Encrypt certificates (`letsencrypt` mode only) |
| `cveawg.mitre.org`, `services.nvd.nist.gov`, `www.cisa.gov`, `api.github.com` | CVE checks (CVE.org, NVD, CISA KEV, GitHub advisories) |
| Distribution package mirrors (security channels) | automatic OS updates (`local-ai-update.timer`, daily; runtime) |

Outbound **UDP 123** (NTP) to the configured NTP servers (`--ntp-server`, `time.ntp.servers`)
or, by default, the distribution's servers (for example `*.pool.ntp.org`,
`ntp.ubuntu.com`, `*.fedora.pool.ntp.org`): time synchronization (chrony or
systemd-timesyncd). Without it the clock drifts; `local-ai doctor --section time` warns.

Air-gapped servers: mirror these artifacts and keep the pinned SHA-256 values; downloads are
verified against the pins whatever their origin.

## 5. Ports used on the server

All bind to `127.0.0.1` except the TLS front, which is the only externally reachable port
when the operator opts in (`--expose-lan`, `--web-port`).

| Port | Service |
|---|---|
| 8443 | authenticated API front (Caddy TLS → `apifront` on loopback; **in development**, see PROGRESS.md) |
| 9443 (default, configurable) | web console (Caddy, TLS) |
| 443 (default, `--chat-port`) | web chat (Caddy, TLS) |
| 8091 | chat service `local-ai-chat.service` (login, forward auth, built-in chat) |
| 8092 / 8093 | Open WebUI or LibreChat / LibreChat's MongoDB (third-party front ends only) |
| 80 | ACME HTTP-01 challenge (Let's Encrypt mode only) |
| 9931 | llama.cpp `llama-server` |
| 8000 | vLLM |
| 11434 | Ollama |
| 8090 | web console application (behind Caddy) |
| 9090 / 9093 | Prometheus / Alertmanager |
| 9100 / 9633 / 9400 | node_exporter / smartctl_exporter / DCGM exporter |
| 3100 | Loki |
| 12345 | Grafana Alloy (status/UI, loopback) |
| 5000 | AMD device-metrics exporter (AMD hosts only) |
| 3000 | Grafana |
| 9464 | local-ai metrics agent |

## 6. Path A — standalone installer, step by step

```bash
# 1. Prerequisites (example: Ubuntu 24.04 with an NVIDIA GPU)
sudo apt-get install -y python3 python3-venv smartmontools nvme-cli
sudo ubuntu-drivers install            # signed NVIDIA driver (Secure Boot friendly)
# optional for vLLM / DCGM: podman or docker + NVIDIA Container Toolkit

# 2. The tool
sudo python3 -m venv /opt/local-ai/venv
sudo /opt/local-ai/venv/bin/pip install 'local-ai-infra[nvidia,web]'   # or the repo wheel
sudo ln -s /opt/local-ai/venv/bin/local-ai /usr/local/bin/local-ai

# 3. Check the machine, preview, install
local-ai system check                  # verdict + recommendations (read-only)
sudo local-ai --dry-run install        # full plan, nothing changed
sudo local-ai install --select-models  # interactive: models, tuning, web console, TLS, admin
```

## 7. Path B — Ansible (Infrastructure as Code)

### 7.1 Controller (the machine that runs Ansible)

| Item | Version | Notes |
|---|---|---|
| Python | ≥ 3.13 | required by ansible-core 2.22 (managed servers only need Python ≥ 3.9 for Ansible modules, ≥ 3.11 for the tool) |
| ansible-core | 2.22.1 | pinned in `tests/iac/requirements.txt` |
| Collections | `community.general` 14.1.0 (`ansible/requirements.yml`) | `ansible-galaxy collection install -r ansible/requirements.yml` |
| SSH client + key access to the servers | — | `become` (sudo) on the servers |
| Ansible Vault password | — | secrets: admin password file, HF token, NVD API key |

### 7.2 Test tooling (CI or the engineer's workstation)

Pinned in `tests/iac/requirements.txt` and `tests/iac/requirements.yml`; run with `make iac`
(full) or `make iac-static` (no container).

| Item | Version |
|---|---|
| ansible-lint | 26.11.1 (production profile, strict) |
| molecule / molecule-plugins[docker] | 26.12.0 / 26.11.0 |
| yamllint | 1.38.0 |
| pytest | 9.2.0 |
| docker (Python SDK) / requests | 7.2.0 / 2.34.2 |
| Collections (tests) | community.general 14.1.0, community.docker 5.4.2, ansible.posix 2.2.2 |
| uv + Docker engine | required by Molecule scenarios (Debian 13, Rocky 9, Ubuntu 24.04) |

The `tool` role installs uv 0.13.15 on the servers, verified by SHA-256.

### 7.3 Managed servers

Exactly the prerequisites of sections 1 and 2. The roles install Python 3.11+ and the tool
(section 3.1) when missing, then call `local-ai install`, which installs sections 3.2–3.5.
GPU drivers and the NVIDIA Container Toolkit stay operator prerequisites (or a site-specific
role): driver installation depends on Secure Boot/MOK policy and is deliberately not automated.
