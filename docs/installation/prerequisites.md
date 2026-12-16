# Prerequisites

This page lists what must exist **before** `local-ai install` runs, and shows which
prerequisites apply to your hardware and runtime choices. Exact package names, pinned
versions and download sources are in [dependencies.md](dependencies.md). This page does not
repeat them.

The installer detects prerequisites and reports what is missing. It installs the NVIDIA GPU
driver only through its GPU driver step (Debian and Ubuntu, `--gpu-driver`, see
[installation.md](installation.md#gpu-driver)); it never installs a container engine or the
NVIDIA Container Toolkit. Run `local-ai system check` first: it is read-only and needs no
root.

## 1. Which prerequisites apply

```mermaid
flowchart TD
    START(["New server"]) --> OS{"Distribution tier (D-07)"}
    OS -->|"Tier 1 or Tier 2"| SYSD{"systemd is PID 1?"}
    OS -->|"Tier 3"| T3["Only with --allow-unsupported; no support claim"]
    OS -->|"EOL or unknown"| NO["Refused (exit 3)"]
    T3 --> SYSD
    SYSD -->|no| NO
    SYSD -->|yes| PY["Python 3.11+ with venv for the tool"]
    PY --> GPU{"Accelerator?"}
    GPU -->|"none: CPU only"| CPU["AVX2 recommended (x86_64) or NEON (aarch64)"]
    GPU -->|NVIDIA| NV["NVIDIA driver branch 580 or later, open kernel modules; compute capability 7.5+ for CUDA 13"]
    GPU -->|AMD| AMDD["amdgpu + ROCm Core SDK 10.2 for a supported gfx target, otherwise Vulkan"]
    GPU -->|Intel| INT["Compute runtime / Level Zero, or Vulkan"]
    NV --> SB{"Secure Boot enabled?"}
    SB -->|yes| SIGNED["Distribution-signed driver or enrolled MOK key"]
    SB -->|no| RT
    SIGNED --> RT
    AMDD --> RT
    INT --> RT
    CPU --> RT
    RT{"Runtime"}
    RT -->|"llama.cpp (default)"| LC["Nothing more: release binary per backend"]
    RT -->|vLLM| VL["NVIDIA GPU + Podman or Docker + NVIDIA Container Toolkit with CDI"]
    RT -->|Ollama| OLL["Ollama 0.35.0 or later already installed by the operator"]
    LC --> MON
    VL --> MON
    OLL --> MON
    MON{"Monitoring stack?"}
    MON -->|"yes (default)"| MONR["smartmontools + nvme-cli (auto-installed); DCGM exporter needs a container engine + toolkit on NVIDIA"]
    MON -->|"--no-monitoring"| WEB
    MONR --> WEB
    WEB{"Web console TLS mode"}
    WEB -->|letsencrypt| LE["Public DNS name; TCP 80 and the HTTPS port reachable from the ACME CA"]
    WEB -->|internal| CA["Distribute the Caddy root certificate to clients"]
    WEB -->|provided| PEM["Certificate chain and key in PEM"]
    WEB -->|"--no-web"| DONE
    LE --> CHAT
    CA --> CHAT
    PEM --> CHAT
    CHAT{"Web chat front end"}
    CHAT -->|"builtin / --no-chat"| DONE
    CHAT -->|"openwebui / librechat"| ENG["podman or docker; access to ghcr.io (and docker.io for MongoDB)"]
    ENG --> DONE
    DONE(["local-ai system check, then local-ai --dry-run install"])
```

## 2. Hardware

| Item | Minimum (FAIL below) | Recommended (WARN below) | Check id |
|---|---|---|---|
| Architecture | x86_64 or aarch64 | — | `cpu.arch` |
| CPU instruction set | — | AVX2 on x86_64 | `cpu.isa` |
| RAM | 8 GiB | 16 GiB | `memory.total` |
| Free RAM | — | 4 GiB available | `memory.available` |
| Model store free space | `models.min_free_disk_gib` (default 20 GiB) | twice that value | `storage.free` |
| Model store media | — | solid state, local (not HDD, not network FS) | `storage.media` |
| GPU PCIe link | — | full width | `pcie.*` |
| NVIDIA compute capability | — | 7.5 (Turing) or later | `nvidia.cc.*` |

These thresholds come from `hardware/readiness.py`. Models need more than these minimums.
Estimate the memory a model needs with `local-ai models inspect ID --quant Q --context N`.
The result is an estimate with a margin, never a guarantee (decision D-10).

## 3. Operating system and drivers

| Item | Requirement | Check id |
|---|---|---|
| Distribution | Tier 1: Ubuntu 24.04/26.04, Debian 13, RHEL/Rocky 9–10. Tier 2: see [dependencies.md §1](dependencies.md#1-server-operating-system-and-hardware). | `distro.tier` |
| Init system | systemd as PID 1 | `systemd` |
| cgroup | v2 (needed by unit resource limits) | `cgroup.version` |
| libc | glibc (CUDA, ROCm and vLLM do not support musl) | `libc` |
| Python | 3.11 or later for the tool | `python` |
| NVIDIA driver | branch 580 or later (525–579: CUDA 12 only, WARN; below 525: FAIL) | `nvidia.driver.*` |
| AMD | gfx target in the ROCm 10.2 matrix, otherwise Vulkan | `amd.gfx.*` |
| GPU device nodes | readable and writable by the service account (`render`, `video` groups) | `gpu.nodes.*` |
| Secure Boot | out-of-tree modules signed (otherwise WARN) | `secureboot` |
| Container engine | Podman or Docker, only for vLLM and container exporters | `container.engine` |

### 3.1 GPU support matrix

What local-ai does with each GPU family (sources: [gpu-stacks.md §7](../research/gpu-stacks.md#7-driver-step-of-local-ai-install)).
"Inference" means a runtime uses the GPU; otherwise inference runs on the CPU.

| GPU (compute capability) | Inference | Driver installed by `--gpu-driver auto` (Ubuntu / Debian) | Runtimes able to use it |
|---|---|---|---|
| NVIDIA Fermi (2.x), Kepler (3.x), e.g. Quadro K2000 | **no** (CPU) | none; legacy 390/470 only on explicit request (monitoring, Vulkan) | none |
| NVIDIA Maxwell (5.x), Pascal (6.x) | yes | branch 580 (last for these GPUs), proprietary modules | Ollama CUDA, llama.cpp Vulkan |
| NVIDIA Volta (7.0) | yes | branch 580 | Ollama CUDA, vLLM, llama.cpp Vulkan |
| NVIDIA Turing (7.5) and newer (Ampere 8.0/8.6, Ada 8.9, Hopper 9.0, Blackwell 10.0/12.0) | yes | current `-server-open` branch | llama.cpp CUDA (13.5 build), vLLM, Ollama CUDA |
| AMD Radeon / Instinct | yes (Vulkan; ROCm for supported gfx targets) | nothing: `amdgpu` is in the kernel; ROCm userspace advisory | llama.cpp Vulkan/ROCm, Ollama, vLLM (Instinct) |
| Intel Arc / iGPU | yes (Vulkan, SYCL) | nothing: `i915`/`xe` are in the kernel | llama.cpp Vulkan/SYCL |

A GPU also needs enough VRAM for at least one catalog model (memory estimator,
`models/estimator.py`); otherwise the step reports it and inference stays on the CPU.

## 4. Network

### 4.1 Outbound access during installation

The server needs outbound HTTPS to the destinations in
[dependencies.md §4](dependencies.md#4-network-access-needed-during-installation), or to
mirrors of them. Air-gapped hosts must mirror the artifacts. Downloads are verified against
the pinned hashes whatever their origin.

### 4.2 Inbound access and ports

| Port | Who must reach it | Needed when |
|---|---|---|
| Web console HTTPS (default 9443, `--web-port`) | Administrators; clients using the `/v1` route | Web console enabled |
| Web chat HTTPS (default 443, `--chat-port`) | Chat users (browsers) | Web chat enabled (needs the console) |
| 80/tcp | The Let's Encrypt validation servers | `--tls-mode letsencrypt` only (HTTP-01). Otherwise it serves the HTTP→HTTPS redirect. |
| Every other port (9931, 8000, 11434, 8090, 8091, 8092, 8093, 9090, 9093, 9100, 9633, 9400, 5000, 3100, 12345, 3000, 9464) | Nobody off-host: they listen on 127.0.0.1 | Always loopback |

These ports must be free on 127.0.0.1 before installation. `local-ai system check` tests the
API front port (`server.api_port`), the agent port and each enabled runtime port (`port.N`).
See [deployment.md §2](../architecture/deployment.md#2-port-table) for the full table.

Firewall: open only the web console port (and the chat port), plus port 80 in `letsencrypt` mode, and restrict
them to the networks that need them. The tool does not manage the host firewall.

### 4.3 DNS and certificates

| TLS mode | DNS | Certificate |
|---|---|---|
| `letsencrypt` | A public DNS name (`--web-domain`) that resolves to this host from the Internet | Obtained and renewed by Caddy. Needs `--acme-email`. |
| `internal` (default) | Optional. Extra names and IP addresses go in `web.extra_names`. | Caddy internal CA. Distribute its root certificate, and use `clients check-backend --ca-file`. |
| `provided` | Must match your certificate | `--tls-cert`, `--tls-key` (PEM) |

## 5. Accounts and access

| Item | Requirement |
|---|---|
| Operator | root or `sudo` for `install`, `rollback`, `tune apply`, `models install` and runtime start/stop. `--dry-run` and the read-only commands need no root. |
| Service accounts | Created by the tool: `local-ai`, `local-ai-mon`, `local-ai-caddy` ([deployment.md §3](../architecture/deployment.md#3-accounts)). Do not create them by hand with other settings. |
| Web console administrator | A user name and a password of at least 12 characters, given in a file (`--admin-password-file`) or at the prompt. Never on the command line. |
| Hugging Face token | Only for gated models: `HF_TOKEN` or `/etc/local-ai/tokens/hf_token` |
| Ansible (Path B) | Controller with ansible-core, SSH key access and `become` on the servers, a Vault password ([dependencies.md §7](dependencies.md#7-path-b--ansible-infrastructure-as-code)) |

## 6. Check before installing

```bash
local-ai system check                      # verdict + remediation (read-only)
local-ai --json system check | jq -r '.checks[] | select(.status != "pass") | "\(.status)\t\(.id)\t\(.remediation)"'
sudo local-ai install --check-only; echo $?   # 0 READY, 14 READY_WITH_WARNINGS, 4 NOT_READY
```

Then continue with [installation.md](installation.md).
