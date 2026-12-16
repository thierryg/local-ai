# GPU Computing Stacks on GNU/Linux — Research Audit

- **Project:** local-ai-infra (Phase 1: research and audit)
- **Scope:** NVIDIA, AMD, and Intel compute stacks; vendor-neutral APIs (Vulkan, OpenCL, SYCL); hardware detection methods
- **Verification date for every evolving fact:** 2026-12-15
- **Confidence scale:** **high** means confirmed on the primary vendor source on the verification date. **medium** means a secondary source, an indirect primary source, or a value that cannot be checked live. **low** means plausible but weakly sourced. **unverified** means we could not confirm it, so the tool must not depend on it.

> Rule for implementers: every version number below comes from a source that changes over time. The tool must **discover** these values at runtime from the installed driver, NVML, AMD SMI, or sysfs. It must never hard-code them, except for the minimum-version guards listed in §6.

---

## 0. Executive summary

| Topic | Finding (2026-12-15) | Confidence | Source |
|---|---|---|---|
| CUDA Toolkit, current | **13.5 Update 1** (release notes list R620 as the 13.5 driver branch) | high | [S1] |
| CUDA 13.x minimum driver | **≥ 580** for minor-version compatibility. New 13.5 features need **R620+**. | high | [S1] |
| CUDA 12.x minimum driver | ≥ 525 and < 580 (minor-version compatibility range) | high | [S1] |
| NVIDIA newest Linux driver on download.nvidia.com | `latest.txt` → **620.73.04**. Directory listing also has 620.85.02. Git tags on open-gpu-kernel-modules go up to 621.73.04. | high (files), medium (which is "production") | [S2][S3] |
| NVIDIA kernel-module flavor | **The proprietary kernel modules have been removed. Open kernel modules are the only flavor** (NVIDIA Driver Installation Guide, branch 620). | high | [S4] |
| Pre-Turing NVIDIA (Maxwell/Pascal/Volta) | The **580** series is the last branch to support them. Open modules do not support them. | high | [S5] |
| NVIDIA Container Toolkit | **1.20.3**. CDI spec is generated automatically by the `nvidia-cdi-refresh` systemd service (since 1.18.0). | high | [S6][S7] |
| DCGM | **4.8.0** (packages `datacenter-gpu-manager-4-cuda12` / `-cuda13`) | high | [S8][S9] |
| ROCm, current | **ROCm Core SDK 10.2.0** (release notes dated 2026-11-18). Built with **TheRock** since 7.14.0. Legacy stream ended at 7.2.x. | high | [S10][S11] |
| ROCm packaging change | New package prefix `amdrocm-*`. Install root is `/opt/rocm/core-10.2`. `amdgpu-install` is now **Radeon/Ryzen-only**. | high | [S11][S12] |
| rocm-smi | **Deprecated.** It was removed from the standard build in 10.1.0 and is back in 10.2 but still deprecated. Use **`amd-smi`**. | high | [S13][S14] |
| IPEX-LLM | **Archived** by Intel on 2026-01-28. README: "known security issues", no support. | high | [S15] |
| Intel Extension for PyTorch (IPEX) | **Archived** on 2026-03-30. Same notice. | high | [S16] |
| Intel compute-runtime (NEO) | Latest tag 26.48.41415.14. Exposes Level Zero 1.18 / OpenCL 3.1 on production platforms. | high (tag), high (API levels) | [S17][S18] |
| OpenVINO | **2026.5** (30 Nov 2026). A 2026.5.1 git tag exists. | high / medium | [S19][S20] |
| Intel oneAPI | Unified "Intel oneAPI Toolkit" since 2026.0. Latest is **2026.2** (2026-10-23). | medium (search summary of primary page) | [S21] |
| Intel NPU driver | `intel/linux-npu-driver` latest tag **v1.39.1** | high | [S22] |

---

## 1. NVIDIA

### 1.1 Driver branches

- **Branch types.** NVIDIA publishes Production Branch (PB, also called long-lived branch LLB) and New Feature Branch (NFB, also called short-lived branch SLB) drivers. The definitions are on the Unix driver archive page. That page no longer prints the current version numbers inline. [S2] (high)
- **What the download server shows on 2026-12-15:**
  - `https://download.nvidia.com/XFree86/Linux-x86_64/latest.txt` → `620.73.04`. [S3] (high)
  - The directory listing contains 610.43.02, 610.57.04, 615.71.09, 615.78.08, 620.70.06, 620.73.04, and 620.85.02. [S3] (high)
  - The `NVIDIA/open-gpu-kernel-modules` tags go up to `621.73.04`. [S23] (high)
  - **We could not confirm which of these is the current "Production Branch" on the verification date (unverified).** Cached copies of NVIDIA's archive page disagree (595.x vs 620.x).
- **The Driver Installation Guide** is written for **branch 620** (last updated Nov 24, 2026). [S4] (high)
- **CUDA ↔ driver branch mapping** (from the CUDA 13.5 U1 release notes, Table 2). [S1] (high)

| CUDA | Driver branch |
|---|---|
| 13.5 | R620 |
| 13.4 | R615 |
| 13.3 | R610 |
| 13.2 | R595 |
| 13.1 | R590 |
| 13.0 | R580 |

- **Distribution-packaged drivers lag behind vendor drivers** (2026-12-15):
  - Ubuntu: `nvidia-driver-595-open` 595.112.07 in -updates for 22.04, 24.04, and 26.04. [S24] (high)
  - Debian 13: `nvidia-driver` **550.163.01**. Debian 12: 535.261.03. Debian 11: 470.256.02. [S25] (high)
  - Arch `extra`: `nvidia-open` 620.85.02. The `nvidia` (proprietary-module) package is **gone** from the official repos. [S26] (high)
  - Gentoo `x11-drivers/nvidia-drivers`: 580.x, 595.x, 620.85.02, and 621.73.04 are in the tree. [S27] (high)

### 1.2 Open vs. proprietary kernel modules

- **Current state.** The 620 guide's "Recent Updates" says: *"The proprietary kernel modules have been removed. The open kernel modules are now the only kernel module flavor provided."* [S4] (high)
  - The modules are `nvidia.ko`, `nvidia-modeset.ko`, `nvidia-uvm.ko`, `nvidia-drm.ko`, and `nvidia-peermem.ko`.
  - They are dual-licensed MIT/GPLv2.
- **History.** Open modules became the recommended default in the 560 series. [S5] (high)
- **Hardware floor.** Open modules require **Turing or newer**, because they depend on the GSP firmware. (This is long-standing NVIDIA guidance. We did not re-read it on the verification date: medium.)
- **Pre-Turing GPUs.** *"The release 580 series will be the last to support GPUs based on the Maxwell, Pascal, and Volta architectures"* (NVIDIA forum deprecation schedule, updated 2025-07-01). [S5] (high)
  - Practical consequence: a Pascal or Volta host must stay on the **580** branch, and CUDA ≤ 13.x minor compatibility applies (13.x needs ≥ 580).
  - Press reports say 580 receives security updates "through 2028". **Unverified** on an NVIDIA primary page.
  - RPM Fusion ships `akmod-nvidia-580xx` for GTX 800/900/10-series. [S28] (high)
- **CUDA 13 libraries and pre-Turing.** The cuFFT and cuSPARSE 13.x notes say *"Dropped support for pre-Turing architectures (Maxwell, Volta, and Pascal)"*. [S1] (high)
  - **Recommendation:** treat compute capability **7.5 (Turing)** as the floor for the CUDA 13 stack. Pre-Turing GPUs go to CUDA 12.x + driver 580 (or to Vulkan/llama.cpp).

### 1.3 Package names from the NVIDIA CUDA repository (branch ≥ 590 conventions)

Source: the NVIDIA Driver Installation Guide [S4] (high). The repository base is `https://developer.download.nvidia.com/compute/cuda/repos/<distro>/<arch>/`.

| Distro | Repo codename | Full driver (open) | Compute-only (headless) |
|---|---|---|---|
| Ubuntu 22.04 / 24.04 / 26.04 | `ubuntu2204` / `ubuntu2404` / `ubuntu2604` | `apt install nvidia-open` | `apt -V install libnvidia-compute nvidia-dkms-open` |
| Debian 12 / 13 | `debian12` / `debian13` (needs `contrib`) | `apt install nvidia-open` | `apt -V install nvidia-driver-cuda nvidia-kernel-open-dkms` |
| RHEL/Rocky/Alma/OL 8, 9 | `rhel8` / `rhel9` (+ EPEL, CRB) | `dnf module enable nvidia-driver:open-dkms && dnf install nvidia-open` | `dnf install nvidia-driver-cuda kmod-nvidia-open-dkms` |
| RHEL/Rocky/Alma/OL 10 | `rhel10` (+ EPEL, CRB) | `dnf install nvidia-open` | `dnf install nvidia-driver-cuda kmod-nvidia-open-dkms` |
| Fedora 44 (only Fedora listed) | `fedora44` | `dnf install nvidia-open` | `dnf install nvidia-driver-cuda kmod-nvidia-open-dkms` |
| SLES 15 SP6+ / openSUSE Leap 15 | `sles15` / `opensuse15` | `zypper install nvidia-open` | `zypper -v install nvidia-compute-G07 nvidia-open-driver-G07` |
| SLES 16 / openSUSE Leap 16 | `suse16` | `zypper install nvidia-open` | same as above |

- **Branch pinning:**
  - APT: `apt install nvidia-driver-pinning-<branch>` (new pinning packages).
  - DNF 4 (RHEL 8/9): module streams, e.g. `nvidia-driver:580-open`.
  - DNF 5 (RHEL 10/Fedora): `dnf versionlock`.
  - Zypper: `zypper addlock`. [S4] (high)
- **Ubuntu package rename from 590.** In the NVIDIA repo, branch-suffixed names lose the suffix: `nvidia-driver-580` → `nvidia-driver`, `nvidia-dkms-580-open` → `nvidia-dkms-open`, and so on. Ubuntu's **own archive** still uses branch-suffixed names such as `nvidia-driver-595-open`. [S4][S24] (high)
- **RHEL precompiled streams.** These ship pre-built, signed modules. Per [S4], "UEFI Secure Boot works out of the box via trusted keys already installed in the kernel keyring by Red Hat". They also need no kernel-devel, DKMS, or GCC. (high)
- **Support for RHEL clones is conditional.** "Reported issues are accepted only if they can be reliably reproduced on Red Hat Enterprise Linux itself." [S29] (high)
- **CUDA 13.5 validated distros** (CUDA Installation Guide, x86_64): [S30] (high)
  - RHEL 10.2 / 9.8 / 8.10, Rocky and AlmaLinux 10/9/8, Oracle Linux 10/9 (RHCK + UEK)/8
  - SLES 16 / 15.7, openSUSE Leap 16 / 15.6
  - Ubuntu 26.04.1 / 24.04.5 / 22.04.5, Debian 13.7 / 12.15
  - Fedora **44**, KylinOS V11, Amazon Linux 2023, Azure Linux 3.0
  - **Debian 12 and openSUSE Leap 15.6 are deprecated as of CUDA 13.5** and will be dropped in the next release.
  - Note: the table lists glibc 2.35 for Ubuntu 24.04 x86_64 but 2.39 for arm64. Ubuntu itself states 24.04 ships glibc 2.39 [S31]. Treat the 2.35 cell as an NVIDIA documentation error.
- **Ubuntu 26.04 ships CUDA in the archive** (`sudo apt install cuda-toolkit`, multiverse): 13.1.1 in release, 13.2.2 in -proposed on 2026-12-15. [S31][S24] (high)

### 1.4 NVML and nvidia-smi

- **NVML** (`libnvidia-ml.so.1`) ships with the driver user-space. It is the programmatic source for inventory, utilization, memory, temperature, power, ECC, and MIG state.
  - Python binding: the `nvidia-ml-py` PyPI package. The historical `pynvml` name has been superseded by it. (medium: not re-verified 2026-12-15)
- **`nvidia-smi`** is NVML's CLI.
  - Debian packages it as a separate binary package `nvidia-smi` (550.163.01 in trixie). [S25] (high)
  - Use `nvidia-smi --query-gpu=... --format=csv,noheader,nounits` for machine parsing. Never scrape the default table.
- **Use case for local-ai-infra:** NVML through Python is the preferred probe. `nvidia-smi` is the fallback. When neither is present, fall back to sysfs (§5).

### 1.5 NVIDIA Container Toolkit (CDI, nvidia-ctk)

- **Current version: 1.20.3** (bug-fix release). Packages:
  - `nvidia-container-toolkit`
  - `nvidia-container-toolkit-base` (runtime + `nvidia-ctk` only, enough for CDI-only hosts)
  - `libnvidia-container-tools`
  - `libnvidia-container1` [S6] (high)
- **Repositories:** `https://nvidia.github.io/libnvidia-container/stable/{deb,rpm}/...`. APT, DNF, and Zypper instructions are in the install guide. [S6] (high)
- **CDI.** Since v1.18.0, the **`nvidia-cdi-refresh`** systemd service writes `/var/run/cdi/nvidia.yaml`. It runs on toolkit install/upgrade, driver install/upgrade, and reboot. [S7] (high)
  - It does **not** handle driver removal or MIG reconfiguration. In those cases, regenerate manually with `nvidia-ctk cdi generate`.
  - List devices with `nvidia-ctk cdi list`.
  - 1.20.3 fixed CDI in user namespaces (`hostUsers: false`) and the `NVreg_DeviceFileGID` group case on SUSE.
- **Known issue:** containers can lose GPU access after `systemctl daemon-reload` on systemd-cgroup hosts. [S6] (high)
- **Platform matrix:** Amazon Linux 2023/2, Azure Linux 4, openSUSE/SLES 15.x, Debian 11, CentOS 8, RHEL 8/9/10, Ubuntu 22.04/24.04/26.04, Rocky 9.7. The page notes that releases "can work on more platforms". [S32] (high)
  - Surprise: **Debian 12/13 are not listed**. The APT instructions claim to work for "any Debian-derived distribution".
- **Arch** packages it in `extra` (1.20.2). [S26] (high)

### 1.6 DCGM

- **Current version: 4.8.0.** [S8] (high)
- **Packages:** `datacenter-gpu-manager-4-cuda12` and `-cuda13`. Pick the one that matches the CUDA user-mode-driver major version reported by `nvidia-smi`. [S9] (high)
- **Supported distros:** Amazon Linux 2023, Azure Linux 3.0, Debian 12/13, Fedora **43**, RHEL/Rocky 8/9/10, SLES/openSUSE 15.y/16.y, Ubuntu 22.04/24.04/26.04. Minimum host RAM is 16 GB. [S9] (high)
- **Use case:** data-center health, diagnostics (`dcgmi diag`), and Prometheus export through dcgm-exporter.
- **Recommendation:** optional. NVML is enough for single-node consumer and workstation GPUs, and DCGM targets data-center SKUs. DCGM's own docs list Fedora 43, which reached EOL on 2026-12-02 (see distributions.md).

---

## 2. AMD

### 2.1 ROCm version and the TheRock transition

- **Current: ROCm Core SDK 10.2.0.** The release notes are dated **2026-11-18**. The compatibility-matrix page is dated 2026-08-27 but is titled 10.2.0. [S10][S12] (high)
- **Timeline** (release notes dates):
  - 7.14.0: 2026-07-15. First production release built with **TheRock**.
  - 10.1.0: 2026-10-05.
  - 10.2.0: 2026-11-18. [S10][S11][S13] (high)
  - The **legacy** release stream ended at **7.2.x** (git tag `rocm-7.2.4`). [S33] (high)
- **Breaking packaging changes** (transition guide). [S11] (high)
  - Install root: `/opt/rocm/core-10.2` (legacy: `/opt/rocm-7.2/`). The `amdrocm` meta package keeps `/opt/rocm/{bin,lib}` symlinks through update-alternatives.
  - Package prefix: `amdrocm-<component>` (e.g. `amdrocm-runtime`, `amdrocm-blas`, `amdrocm-llvm`, `amdrocm-amdsmi`). Legacy names were `rocm-*`, `hip*`, and `roc*`.
  - Distribution formats: DEB/RPM from `repo.amd.com`; tarballs `therock-dist-linux-{FAMILY}-{VERSION}.tar.gz`; Python wheels (`pip install --index-url <ROCm index> "rocm[libraries,devel]"`); a Runfile installer.
  - **`amdgpu-install`** remains for **Radeon and Ryzen only**. [S12] (high)
- **AI framework versions validated with 10.2.0:** PyTorch 2.15.0, JAX 0.11.2, **vLLM 0.32.0**, SGLang 0.5.21. [S10] (high)
- **Kernel driver:** amdgpu **31.70.1** (recommended with 10.2.0, because 31.70.0 has MI300A reset issues). Ryzen APUs use the **inbox** kernel driver of the supported Ubuntu release. [S12] (high)

### 2.2 Officially supported GPUs (ROCm 10.2.0)

Source: compatibility matrix and install selector [S12] (high).

| Family | LLVM target | Products |
|---|---|---|
| Instinct CDNA4 | gfx950 | MI355X, MI350X, MI350P |
| Instinct CDNA3 | gfx942 | MI325X, MI300X, MI300A |
| Instinct CDNA2 | gfx90a | MI250X, MI250, MI210 |
| Instinct CDNA | gfx908 | MI100 |
| Radeon RDNA4 | gfx1201 / gfx1200 | RX 9070 XT/GRE/9070, RX 9060 XT/9060/9050; Radeon AI PRO R9700(S)/R9600(D) |
| Radeon RDNA3 | gfx1100 / gfx1101 / gfx1102 | RX 7900 XTX/XT/GRE, 7800 XT, 7700(XT), 7600; PRO W7900(D)/W7800/W7700; PRO V710 |
| Radeon RDNA2 | gfx1030 | PRO W6800, PRO V620 *(consumer RX 6000 is **not** listed)* |
| Ryzen APU RDNA3.5 | gfx1151 / gfx1150 / gfx1152 / gfx1153 | Ryzen AI Max (Strix Halo), Ryzen AI 300/400 |
| Ryzen APU RDNA3 | gfx1103 | Radeon 780M/760M/740M APUs |

- GPUs that are not listed "might be community-enabled through TheRock nightly builds". [S12] (high)

### 2.3 Officially supported Linux distributions (ROCm 10.2.0)

Source: [S12] (high). Support differs **per GPU family**.

| Distro | Versions listed | Scope |
|---|---|---|
| Ubuntu | 26.04.1 (GA 7.0), 24.04.5 (GA 6.8 / HWE 7.0), 22.04.5 (GA 5.15 / HWE 6.8) | All families. Ryzen APUs: 26.04.1 and 24.04.5 only. 22.04.5 only for a subset. |
| RHEL | 10.3, 10.2, 10.0, 9.9, 9.8, 9.6, 9.4, 8.10 | Instinct (8.10 is MI350 only). **Radeon: 10.3 and 9.9 only.** |
| Debian | 13 (6.12), 12 (6.1) | **Instinct only.** 12 only for MI350/MI200. |
| Oracle Linux | 10 (UEK 8.1), 9 (UEK 8), 8 (UEK 7) | Instinct only |
| Rocky Linux | 9 (5.14.0-570) | Instinct MI350 only |
| SLES | 16.1, 16.0 (6.12), 15.7 | Instinct only |
| Windows / WSL2 | 11 25H2 | Radeon/Ryzen |

- **Not supported by AMD:** Fedora, openSUSE Leap/Tumbleweed, Arch, Manjaro, Gentoo, NixOS, Alpine, Linux Mint, AlmaLinux. Consumer Radeon on Debian is also unsupported.
- **Distribution-packaged ROCm**, independent of AMD support:
  - Ubuntu 26.04 universe: `rocm` 7.1.0 (7.2.4 in -proposed). [S31][S24] (high)
  - Fedora 45: `rocm-hip` 7.2.2, `amdsmi` 7.2.1. [S34] (high)
  - Arch `extra`: `rocm-hip-sdk` 10.2. [S26] (high)
  - Gentoo: `dev-util/hip` up to 10.1.0. [S27] (high)
  - Debian 13: an old partial stack (`hipcc` 5.7.1, `rocm-smi` 6.1.2). [S25] (high)

### 2.4 AMD SMI vs. rocm-smi

- ROCm **7.0**: rocm-smi deprecated in favor of amd-smi.
- ROCm **10.1.0**: *"ROCm SMI (rocm-smi-lib) is deprecated and, starting with this release, is no longer built or installed as part of the standard ROCm/TheRock build."* [S13] (high)
- ROCm SMI LIB docs: *"ROCm SMI was left out of TheRock builds for ROCm 10.1 and is included again starting with ROCm 10.2. It remains deprecated, and new deployments should use AMD SMI."* [S14] (high)
- The `ROCm/rocm_smi_lib` GitHub repo is marked "[DEPRECATED] Moved to ROCm/rocm-systems". [S35] (high)
- AMD SMI 27.2.0 is listed in the 10.2.0 matrix. Its package is `amdrocm-amdsmi`, which replaces the legacy `amd-smi-lib` and `rocm-smi-lib`. [S12][S11] (high)
- **Recommendation:** probe `amd-smi` first (the CLI with `--json`, or the Python `amdsmi` module). Fall back to `rocm-smi`, then to sysfs. The amdgpu sysfs files are `gpu_busy_percent`, `mem_info_vram_total`, `mem_info_vram_used`, and the hwmon nodes. They need no ROCm at all (medium: amdgpu kernel ABI, long-standing).

---

## 3. Intel

### 3.1 Compute runtime, Level Zero, OpenCL

- **intel/compute-runtime** ("NEO") provides **Level Zero** and **OpenCL**.
  - Production platforms expose **OpenCL 3.1** and **Level Zero 1.18**. [S18] (high)
  - Production discrete GPUs: **DG1, Alchemist (Arc A), Battlemage (Arc B)**.
  - Production integrated GPUs: Tiger/Rocket/Alder/Raptor Lake, Meteor/Arrow Lake, Lunar Lake, Panther/Wildcat Lake.
  - Pre-release: Crescent Island (discrete), Nova Lake.
  - Gen8/9/11 legacy support comes through `legacy1`-suffixed packages. [S18] (high)
  - Latest tag on 2026-12-15: **26.48.41415.14**. [S17] (high)
- **Ubuntu package names:**
  - Intel PPA `ppa:kobuk-team/intel-graphics`, for 24.04 (HWE kernel required) and 26.04. Install with `apt-get install -y libze-intel-gpu1 libze1 intel-metrics-discovery intel-opencl-icd clinfo intel-gsc`.
  - Optional: `libze-dev intel-ocloc`. [S36] (high)
  - Ubuntu 26.04's own archive has `libze-intel-gpu1` / `intel-opencl-icd` 26.05.37020.3. [S24] (high)
- **Debian:** `libze-intel-gpu1` is **only in forky (testing)**. trixie ships `libze1` 1.20.6 but **no Intel GPU Level Zero driver**. [S25] (high)
- **Fedora 45:** `intel-compute-runtime` 26.35.39758.11, `oneapi-level-zero` 1.33.1. [S34] (high)
- **Alpine 3.25 (community):** `intel-compute-runtime` and `level-zero` are present. [S37] (high)
- **Intel guidance on Ubuntu versions:**
  - "For Panther Lake, Battlemage, and Lunar Lake, Ubuntu 26.04 and later provide full support out of the box."
  - GPUs that need kernel 6.17+ need Ubuntu 26.04. GPUs that need kernel 6.8+ need 24.04+. [S38] (high)
- **Intel OMIX (Open Middleware Xe)** is new: a pinned, validated stack of Level Zero, OpenCL, SYCL compiler, oneDNN, and oneMKL. [S39] (high)
  - Meta-packages: `intel-gpu`, `intel-gpu-compute`, `-dev` / `-devel`.
  - OS support: RHEL 9.8, RHEL 10.2, Ubuntu Desktop 26.04.1, and 24.04.5 with HWE.
  - Hardware: Arc Pro B50/B60/B65/B70, Arc B390/B370, Arc 130V/140V.
  - Data Center GPU Max/Flex keep a separate long-term-support stack. [S38] (high)

### 3.2 oneAPI, SYCL

- **oneAPI.** Intel unified the Base and HPC toolkits as the **Intel oneAPI Toolkit** with 2026.0. The latest listed release is **2026.2 (2026-10-23)**. [S21] (medium: from a search summary of the primary page; the page itself was not fetched directly)
- **Ubuntu 26.04** ships Intel's open-source DPC++ (`dpclang-6`), `onedpl-headers`, and `libdnnl-sycl-dev` / `libdnnl-sycl3` in the archive. Users must be in the `render` group. [S31] (high)
- **SYCL** is the Khronos single-source C++ model. Implementations: Intel DPC++ (oneAPI), and AdaptiveCpp (formerly hipSYCL), which targets CUDA, HIP, and Level Zero (medium: AdaptiveCpp not re-verified).
  - The main use for local inference is llama.cpp's SYCL backend and PyTorch XPU.

### 3.3 Monitoring: xpu-smi, intel_gpu_top

- **XPU Manager / XPU-SMI** (`intel/xpumanager`, **not archived**). [S40] (high)
  - Targets **Intel data-center GPUs**: Flex, Max, and the Arc Pro B-series in OMIX contexts.
  - XPU-SMI and XPU Manager cannot be installed together.
  - The Intel PPA now ships **XPU Manager 2.0.0**. It removes the REST and C APIs, `xpumcli`, and some SMI features (`diag`, performance factor, `--tile`). 1.3.x remains available as a `-legacy` package. [S36] (high)
- **`intel_gpu_top`** is part of IGT GPU Tools. Package names: `intel-gpu-tools` on Debian (2.0 in trixie) [S25], `igt-gpu-tools` on Fedora (2.6) [S34] (high).
  - It works for integrated and Arc GPUs on i915/xe and needs root or `perf_event_paranoid` adjustments (medium).
- **Recommendation:** for consumer Arc and iGPUs, read sysfs/DRM fdinfo (`/proc/<pid>/fdinfo` `drm-engine-*` keys) and `intel_gpu_top -J`. Use xpu-smi only when it is present.

### 3.4 IPEX-LLM and IPEX: archived

- **`intel/ipex-llm`**: "archived by the owner on Jan 28, 2026". The README begins: *"THIS PROJECT IS ARCHIVED. Intel will not provide or guarantee development of or support for this project… This project has been identified as having known security issues."* [S15] (high)
- **`intel/intel-extension-for-pytorch`**: archived on Mar 30, 2026, with the same notice. [S16] (high)
- **Decision for local-ai-infra:** **do not** install or recommend IPEX-LLM or IPEX. Intel's current paths are:
  - upstream PyTorch XPU, or OMIX containers (Intel lists vLLM and SGLang workload guides) [S38]
  - OpenVINO / OpenVINO GenAI
  - llama.cpp SYCL or Vulkan backends

### 3.5 OpenVINO GPU plugin

- **Release cadence (2026):** 2026.0 (Feb 23), 2026.1 (Apr 7), 2026.2 (May 28), 2026.3 (Aug 4), 2026.4 (Sep 16), **2026.5 (Nov 30)**. [S19] (high)
- The GPU plugin runs on Intel iGPU/dGPU through OpenCL/Level Zero, so it needs compute-runtime installed. The NPU plugin needs the NPU driver (§3.6). (medium: plugin internals not re-verified)
- **Use case:** the best-supported Intel path for INT4/INT8 LLM inference on client hardware (OpenVINO GenAI, OpenVINO Model Server).

### 3.6 NPU driver

- **`intel/linux-npu-driver`** is the user-space driver (Level Zero NPU). The latest tag is **v1.39.1**. [S22] (high)
- Hardware: "Intel client CPUs, starting from Intel® Core™ Ultra (formerly Meteor Lake)". The kernel driver is called **VPU** (`intel_vpu`, upstream `drivers/accel/ivpu`). [S41] (high for the naming, medium for the module path)
- Device node: `/dev/accel/accel0` (DRM accel subsystem). Access usually needs the `render` group or a udev rule (medium).
- **AMD XDNA NPU** (Ryzen AI) uses the `amdxdna` accel driver, also exposed as `/dev/accel/accel*` (medium: upstreamed in Linux 6.14 per kernel history; not re-verified).

---

## 4. Vendor-neutral compute APIs

| API | What it gives local inference | Linux implementations | Limits | Confidence |
|---|---|---|---|---|
| **Vulkan compute** | One binary for NVIDIA/AMD/Intel. llama.cpp's Vulkan backend is the universal fallback and also works on **musl/Alpine** (Mesa is native there). | Mesa RADV (AMD), ANV (Intel), NVK (NVIDIA, open-source), NVIDIA proprietary ICD. `mesa-vulkan-drivers` on Debian/Ubuntu. | Slower than CUDA/ROCm for large-batch serving. vLLM does not use it. Feature parity varies by driver (cooperative-matrix, fp16/bf16). | medium |
| **OpenCL** | Legacy/portable kernels. Some llama.cpp builds (Adreno-focused). | Intel NEO (`intel-opencl-icd`), Mesa rusticl (`mesa-opencl-icd`), NVIDIA ICD, ROCm OpenCL. | Little LLM ecosystem traction. Mostly used for capability probing (`clinfo`). | medium |
| **SYCL** | Intel GPU first-class path (llama.cpp SYCL, PyTorch XPU). | oneAPI DPC++, Ubuntu `dpclang-6`, AdaptiveCpp. | Intel-centric in practice. Large toolchain. | medium |

---

## 5. Generic detection methods (no vendor tools required)

Detection must work **before** any driver is installed. Use layers in this order; each layer only adds information.

1. **PCI enumeration from sysfs (authoritative, needs no root and no packages).**
   - Walk `/sys/bus/pci/devices/*/` and read `vendor`, `device`, `class`, `subsystem_vendor`, `subsystem_device`, `numa_node`, and `current_link_speed`/`width`.
   - Read the bound driver from the `driver` symlink basename: `nvidia`, `nouveau`, `amdgpu`, `radeon`, `i915`, `xe`, `intel_vpu`, `amdxdna`, `vfio-pci`.
   - **Vendor IDs:** NVIDIA `0x10de`, AMD/ATI `0x1002`, Intel `0x8086`. (high: PCI-SIG assigned IDs, stable)
   - **Class codes to keep:**
     - `0x0300xx` VGA
     - `0x0302xx` 3D controller (typical for headless NVIDIA data-center cards)
     - `0x0380xx` other display controllers (some AMD Instinct)
     - `0x1200xx` processing accelerators (NPUs and some accelerators)
   - Filter on the class prefix, never on the vendor alone: Intel `0x8086` matches hundreds of non-GPU devices. (high)
   - `lspci -nn -D -k` (package `pciutils`) gives the same data in human-readable form. Use it only as a fallback or for diagnostics. Parsing sysfs avoids the dependency.
2. **DRM nodes.** `/sys/class/drm/card*/device` → a symlink to the PCI device. `/dev/dri/renderD128+` are the unprivileged compute nodes used by ROCm, Level Zero, Vulkan, and VA-API. Access needs membership in the `render` group (sometimes also `video`). [S36] (high)
3. **Vendor character devices.**
   - NVIDIA: `/dev/nvidiactl`, `/dev/nvidia0..N`, `/dev/nvidia-uvm`, `/dev/nvidia-uvm-tools`, `/dev/nvidia-caps/*` (MIG), `/dev/nvidia-modeset`.
   - AMD ROCm: **`/dev/kfd`** (HSA kernel fusion driver) **plus** `/dev/dri/renderD*`.
   - NPUs: **`/dev/accel/accel*`** (Intel VPU, AMD XDNA, Habana).
   - (high for NVIDIA/AMD: long-standing ABI; medium for accel naming)
4. **Kernel module state.** Read `/sys/module/<name>/version` (e.g. `/sys/module/nvidia/version` gives the loaded driver version without nvidia-smi) and `/proc/driver/nvidia/version`. Check whether `nouveau` is bound: it conflicts with the NVIDIA driver. (high)
5. **Vendor tools, when present:** NVML / `nvidia-smi`; `amd-smi` → `rocm-smi` → `rocminfo`; `xpu-smi`; `clinfo`; `vulkaninfo --summary`.
6. **Secure Boot state:** `mokutil --sb-state`, or the EFI variable `/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c` (last byte = 1 when enabled). See distributions.md for the DKMS/MOK implications. (high)
7. **Containers/VMs:** when running in a container, `/dev/nvidia*` may exist without PCI devices (CDI injection). Report "GPU visible via device nodes, PCI not visible" instead of failing. (medium)

---

## 6. Compatibility guards and recommendations for local-ai-infra

| Guard | Rule | Rationale / source |
|---|---|---|
| NVIDIA + CUDA 13.x | Driver major **≥ 580**. Warn if < 620 when CUDA 13.5-only features are needed. | [S1] |
| NVIDIA + CUDA 12.x wheels | Driver ≥ 525 (≥ 525.60.13 for 12.0 GA) | [S1] |
| NVIDIA GPU < Turing | Pin the **580** branch. Do not install the 590+ / CUDA 13 math libs. Suggest Vulkan/llama.cpp. | [S5][S1] |
| NVIDIA driver flavor | Install **open** modules only (`nvidia-open`). The proprietary flavor no longer exists from the vendor in branch 620. | [S4] |
| AMD | Use ROCm only when the GPU's LLVM target is in §2.2 **and** the distro/version is in §2.3 for that family. Otherwise offer Vulkan. | [S12] |
| AMD tooling | Prefer `amd-smi`. Treat `rocm-smi` as deprecated. | [S13][S14] |
| ROCm paths | Do not assume `/opt/rocm-X.Y`. Resolve with `ROCM_PATH`, `/opt/rocm` symlinks, or `/opt/rocm/core-*`. | [S11] |
| Intel | Never install IPEX-LLM or IPEX. Use OpenVINO, PyTorch XPU, llama.cpp SYCL/Vulkan, or OMIX containers. | [S15][S16] |
| Intel kernel | Battlemage / Lunar Lake / Panther Lake → Ubuntu 26.04, or 24.04 with HWE. | [S38] |
| musl hosts | No CUDA/ROCm/vLLM. Vulkan / CPU only. | see distributions.md |

---

## 7. Driver step of `local-ai install`

Implementation: `src/local_ai_infra/hardware/gpu_support.py` (detection, pure) and
`src/local_ai_infra/services/gpu_driver.py` (plan and apply). Operator view:
docs/installation/installation.md, "GPU driver". Verified 2026-12-16 unless noted.

### 7.1 Generation and compute capability without a driver

| Fact | Value used | Confidence | Source |
|---|---|---|---|
| Chip code → architecture (GF Fermi, GK Kepler, GM Maxwell, GP Pascal, GV Volta, TU Turing, GA Ampere, GH Hopper, AD Ada Lovelace, GB Blackwell) | prefix table | high (GP100/GA100/GH100 are absent from the page: data-center chips, same prefixes) | [S42] |
| Compute capability per product: Quadro K2000 3.0, Tesla K40 (GK180) 3.5, Tesla K80 (GK210) 3.7, GTX 750 Ti (GM107) 5.0, Tesla M40 (GM200) 5.2, Tesla P100 (GP100) 6.0, GTX 1080 (GP104) 6.1, V100 (GV100) 7.0, Fermi 2.0 / 2.1 | per-chip table | high | [S43] |
| T4 7.5, A100 8.0, RTX 3090 8.6, RTX 4090 8.9, H100 9.0, B200 10.0, RTX 5090 12.0 | per-chip table | high | [S44] |
| Device name of `10de:0ffe` is `GK107GL [Quadro K2000]` | chip code parsed from the `pci.ids` name (first source) | high | [S45]; real host `lspci` |
| Device-id ranges per chip (fallback when the host has no `pci.ids`) | `NVIDIA_ID_RANGES` | high up to Ampere: all 522 NVIDIA ids of pci.ids 2022.01.22 that carry a chip code map to the same compute capability; **medium** for GH100 (`2330`-`234f`), Ada (`2680`-`28ff`) and GB202 (`2b80`-`2bff`), newer than that file | [S45] |
| Quadro K2000 memory: 2 GB GDDR5 (VRAM unknown without a driver otherwise) | `KNOWN_NVIDIA_VRAM` | medium (product brief, not re-fetched) | [S46] |

Anything not matched is reported as *unknown*: the step then relies on the distribution's own
modalias table (`ubuntu-drivers`).

### 7.2 Inference support decision

| Runtime build | Minimum compute capability | Source |
|---|---|---|
| llama.cpp CUDA asset pinned in `config/runtime-versions.toml` (CUDA 13.5 build) | 7.5 (CUDA 13 dropped Maxwell, Pascal and Volta, §1.2) | [S1] |
| vLLM | 7.0 (CUDA 13 wheels: 7.5) | vLLM GPU installation docs (medium, not re-fetched) |
| Ollama (CUDA) | 5.0 (5.0-6.2 need driver >= 570) | runtimes.md §3 |

A GPU is **supported for inference** when its compute capability is >= 5.0 (the lowest of
these) and its VRAM, when known, holds at least the smallest catalog model (memory estimator,
`models/estimator.py`, lowest estimate). Below 5.0 (Kepler, Fermi) no current CUDA runtime
runs: inference stays on the CPU, whatever driver is installed. When the GPU is older than
7.5, `runtimes.llama_cpp.backend: auto` uses Vulkan instead of the CUDA 13.5 build.

### 7.3 Driver branches and packages

| Fact | Value | Confidence | Source |
|---|---|---|---|
| Last branch for Kepler | 470 (legacy; CUDA <= 11.4) | high (NVIDIA legacy list; Debian 11 still ships 470.256.02, §1.1) | [S5][S25] |
| Last branch for Fermi | 390 | high | [S5] |
| Last branch for Maxwell, Pascal, Volta | 580 | high | [S5] |
| Open kernel modules need Turing or newer | `-open` packages only for compute capability >= 7.5 | medium (§1.2) | [S4] |
| Ubuntu: compute/server drivers | `ubuntu-drivers list --gpgpu`; `-server` (ERD) packages "recommended on servers and for computing tasks"; `ubuntu-drivers install --gpgpu`; then `nvidia-utils-<branch>-server` | high | [S47] |
| Ubuntu: kernel modules | pre-built `linux-modules-nvidia-${BRANCH}${SERVER}-$(uname -r)`, signed by Canonical ("known to work with Secure Boot"); DKMS `nvidia-dkms-${BRANCH}${SERVER}` (+ `linux-headers`) is not signed with Canonical's key and needs MOK enrollment | high | [S47] |
| Ubuntu: user space | `nvidia-driver-${BRANCH}${SERVER}` | high | [S47] |
| Debian: driver | `nvidia-driver` + `firmware-misc-nonfree` from `contrib non-free non-free-firmware`, DKMS (`nvidia-kernel-dkms`), kernel headers; Debian 13 ships 550.163.01 (§1.1) | medium (Debian wiki, not re-fetched) / high (version) | [S25][S48] |
| Debian: DKMS signing key | `/var/lib/dkms/mok.pub` (`mokutil --import`) | medium | [S48] |
| Ubuntu: DKMS/shim MOK key | `/var/lib/shim-signed/mok/MOK.der` | medium (shim-signed packaging, not re-fetched) | — |

The packages the step installs (`nvidia-*`, `libnvidia-*`, `linux-modules-nvidia-*`, ...) all
match the updates wrapper's GPU hold patterns (`updates/backends.py`, `GPU_HOLDS`), so
`updates.hold_gpu_stack` keeps the installed branch (unit test
`test_driver_packages_held_by_updates`).

---

## Sources

| ID | Organization | Title | URL | Type | Date (if known) | Accessed |
|---|---|---|---|---|---|---|
| S1 | NVIDIA | CUDA Toolkit Release Notes (13.5 Update 1) | https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/index.html | Vendor docs | n/a | 2026-12-15 |
| S2 | NVIDIA | Unix Driver Archive | https://www.nvidia.com/en-us/drivers/unix/ | Vendor page | n/a | 2026-12-15 |
| S3 | NVIDIA | Linux-x86_64 driver download directory and latest.txt | https://download.nvidia.com/XFree86/Linux-x86_64/ | Vendor download server | n/a | 2026-12-15 |
| S4 | NVIDIA | Driver Installation Guide (branch 620): Recent Updates; Kernel Modules; per-distro pages | https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/index.html | Vendor docs | Last updated 2026-11-24 | 2026-12-15 |
| S5 | NVIDIA | Unix Graphics Feature Deprecation Schedule (forum) | https://forums.developer.nvidia.com/t/unix-graphics-feature-deprecation-schedule/60588 | Vendor forum announcement | Updated 2025-07-01 | 2026-12-15 |
| S6 | NVIDIA | NVIDIA Container Toolkit: Release Notes; Installing the NVIDIA Container Toolkit | https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/release-notes.html | Vendor docs | n/a | 2026-12-15 |
| S7 | NVIDIA | Support for Container Device Interface | https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/cdi-support.html | Vendor docs | n/a | 2026-12-15 |
| S8 | NVIDIA | DCGM Release Notes | https://docs.nvidia.com/datacenter/dcgm/latest/release-notes/changelog.html | Vendor docs | n/a | 2026-12-15 |
| S9 | NVIDIA | DCGM User Guide: Getting Started | https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/getting-started.html | Vendor docs | n/a | 2026-12-15 |
| S10 | AMD | ROCm Core SDK 10.2.0 release notes | https://rocm.docs.amd.com/en/latest/about/release-notes.html | Vendor docs | 2026-11-18 | 2026-12-15 |
| S11 | AMD | Transition guide from legacy ROCm release stream (TheRock) | https://rocm.docs.amd.com/en/latest/about/transition-guide-TheRock.html | Vendor docs | n/a | 2026-12-15 |
| S12 | AMD | ROCm 10.2.0 compatibility matrix; Install AMD ROCm 10.2.0 | https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html | Vendor docs | 2026-08-27 (page header) | 2026-12-15 |
| S13 | AMD | ROCm Core SDK 10.1.0 release notes | https://rocm.docs.amd.com/en/docs-10.1.0/about/release-notes.html | Vendor docs | 2026-10-05 | 2026-12-15 |
| S14 | AMD | ROCm SMI LIB documentation (latest) | https://rocm.docs.amd.com/projects/rocm_smi_lib/en/latest/ | Vendor docs | n/a | 2026-12-15 |
| S15 | Intel | intel/ipex-llm repository (archived) | https://github.com/intel/ipex-llm | Vendor source repo | Archived 2026-01-28 | 2026-12-15 |
| S16 | Intel | intel/intel-extension-for-pytorch repository (archived) | https://github.com/intel/intel-extension-for-pytorch | Vendor source repo | Archived 2026-03-30 | 2026-12-15 |
| S17 | Intel | intel/compute-runtime git tags | https://github.com/intel/compute-runtime/tags | Vendor source repo | n/a | 2026-12-15 |
| S18 | Intel | compute-runtime README (supported platforms) | https://github.com/intel/compute-runtime/blob/master/README.md | Vendor docs | n/a | 2026-12-15 |
| S19 | Intel / OpenVINO | OpenVINO Release Notes (2026) | https://docs.openvino.ai/2026/about-openvino/release-notes-openvino.html | Vendor docs | 2026-11-30 (2026.5) | 2026-12-15 |
| S20 | Intel / OpenVINO | openvinotoolkit/openvino git tags | https://github.com/openvinotoolkit/openvino/tags | Vendor source repo | n/a | 2026-12-15 |
| S21 | Intel | Intel oneAPI Toolkit Release Notes 2026 | https://www.intel.com/content/www/us/en/developer/articles/release-notes/oneapi-toolkit/2026.html | Vendor docs (via search summary) | 2026-10-23 (2026.2) | 2026-12-15 |
| S22 | Intel | intel/linux-npu-driver git tags | https://github.com/intel/linux-npu-driver/tags | Vendor source repo | n/a | 2026-12-15 |
| S23 | NVIDIA | NVIDIA/open-gpu-kernel-modules git tags | https://github.com/NVIDIA/open-gpu-kernel-modules/tags | Vendor source repo | n/a | 2026-12-15 |
| S24 | Canonical | Launchpad API: published binaries (nvidia-driver-595-open, cuda-toolkit, rocm, libze-intel-gpu1, python3) | https://api.launchpad.net/1.0/ubuntu/+archive/primary | Distro package archive | n/a | 2026-12-15 |
| S25 | Debian | madison (qa.debian.org): nvidia-driver, nvidia-smi, hipcc, rocm-smi, libze1, libze-intel-gpu1, intel-gpu-tools, python3 | https://qa.debian.org/madison.php | Distro package archive | n/a | 2026-12-15 |
| S26 | Arch Linux | Package search JSON API (nvidia-open, nvidia-utils, cuda, rocm-hip-sdk, amdsmi, nvidia-container-toolkit) | https://archlinux.org/packages/ | Distro package archive | n/a | 2026-12-15 |
| S27 | Gentoo | packages.gentoo.org: x11-drivers/nvidia-drivers, dev-util/hip | https://packages.gentoo.org/packages/x11-drivers/nvidia-drivers | Distro package archive | n/a | 2026-12-15 |
| S28 | RPM Fusion | Howto/NVIDIA | https://rpmfusion.org/Howto/NVIDIA | Community repo docs | n/a | 2026-12-15 |
| S29 | NVIDIA | Driver Installation Guide: Introduction (supported distributions, RHEL-compatible policy) | https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/introduction.html | Vendor docs | 2026-11-24 | 2026-12-15 |
| S30 | NVIDIA | CUDA Installation Guide for Linux (13.5) | https://docs.nvidia.com/cuda/cuda-installation-guide-linux/index.html | Vendor docs | n/a | 2026-12-15 |
| S31 | Canonical | Ubuntu 26.04 LTS release notes: summary for LTS users | https://documentation.ubuntu.com/release-notes/26.04/summary-for-lts-users/ | Distro release notes | 2026-04-23 | 2026-12-15 |
| S32 | NVIDIA | NVIDIA Container Toolkit: Platform Support | https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/supported-platforms.html | Vendor docs | n/a | 2026-12-15 |
| S33 | AMD | ROCm/ROCm git tags | https://github.com/ROCm/ROCm/tags | Vendor source repo | n/a | 2026-12-15 |
| S34 | Fedora Project | mdapi (f45): python3, rocm-hip, amdsmi, intel-compute-runtime, oneapi-level-zero, igt-gpu-tools | https://mdapi.fedoraproject.org/ | Distro package metadata | n/a | 2026-12-15 |
| S35 | AMD | ROCm/rocm_smi_lib repository (deprecated) | https://github.com/ROCm/rocm_smi_lib | Vendor source repo | n/a | 2026-12-15 |
| S36 | Intel | Installing Packages from Ubuntu PPA | https://dgpu-docs.intel.com/legacy/installation-guides/installing-packages-from-the-intel-ppa.html | Vendor docs | n/a | 2026-12-15 |
| S37 | Alpine Linux | pkgs.alpinelinux.org (v3.25): intel-compute-runtime, level-zero, gcompat; NVIDIA search | https://pkgs.alpinelinux.org/packages | Distro package archive | n/a | 2026-12-15 |
| S38 | Intel | Installation Guides (Intel Xe GPU Software documentation) | https://dgpu-docs.intel.com/legacy/installation-guides.html | Vendor docs | n/a | 2026-12-15 |
| S39 | Intel | Intel OMIX Bare-Metal Installation Guide | https://dgpu-docs.intel.com/getting-started/installing-omix.html | Vendor docs | n/a | 2026-12-15 |
| S40 | Intel | intel/xpumanager README | https://github.com/intel/xpumanager | Vendor source repo | n/a | 2026-12-15 |
| S41 | Intel | intel/linux-npu-driver README | https://github.com/intel/linux-npu-driver | Vendor source repo | n/a | 2026-12-15 |
| S42 | freedesktop.org (nouveau) | CodeNames | https://nouveau.freedesktop.org/CodeNames.html | Community driver docs | n/a | 2026-12-16 |
| S43 | NVIDIA | Legacy CUDA GPU Compute Capability | https://developer.nvidia.com/cuda-legacy-gpus | Vendor page | n/a | 2026-12-16 |
| S44 | NVIDIA | CUDA GPUs - Compute Capability | https://developer.nvidia.com/cuda-gpus | Vendor page | n/a | 2026-12-16 |
| S45 | The PCI ID Repository | pci.ids (local copy version 2022.01.22, `/usr/share/misc/pci.ids`) | https://pci-ids.ucw.cz/ | Community database | 2022-01-22 | 2026-12-16 |
| S46 | NVIDIA | Quadro K2000 product brief | https://www.nvidia.com/content/PDF/data-sheet/DS_NV_Quadro_K2000_OCT13_NV_US_LR.pdf | Vendor datasheet | 2013 | not re-fetched |
| S47 | Canonical | Ubuntu Server docs: Install NVIDIA drivers | https://ubuntu.com/server/docs/how-to/graphics/install-nvidia-drivers/ | Distro docs | n/a | 2026-12-16 |
| S48 | Debian | NvidiaGraphicsDrivers (wiki) | https://wiki.debian.org/NvidiaGraphicsDrivers | Distro wiki | n/a | not re-fetched |
