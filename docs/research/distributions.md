# Linux Distribution Support — Research Audit

- **Project:** local-ai-infra (Phase 1: research and audit)
- **Scope:** detection, lifecycle, packaging, and security defaults for every candidate distribution, plus the GPU-stack fit for each.
- **Verification date for every evolving fact:** 2026-12-15
- **Confidence scale:**
  - **high**: confirmed on a primary source (distro release notes, distro package archive, or vendor docs) on the verification date.
  - **medium**: secondary source (e.g. endoflife.date, Repology), or a long-standing value that we did not re-read live.
  - **low**: weakly sourced.
  - **unverified**: could not be confirmed. The tool must not rely on it.
- **Companion document:** `gpu-stacks.md`. Tags written `[Gx]` in this file refer to `gpu-stacks.md` sources (for example `[G4]` = `[S4]` in that file). Tags written `[Dx]` refer to the Sources section of this file.

> **Method note.** We tried to read `/etc/os-release` from official container images, but container execution was not permitted in this session. The `os-release` values below therefore come from distro source packages where we could fetch them (Arch, Rocky, NixOS, Fedora). The other values are long-standing ones and are marked **medium**. Phase 2 CI must capture the real `/etc/os-release` of every Tier 1 and Tier 2 target and commit it as a test fixture.

---

## 0. Key findings (surprises first)

1. **Ubuntu 26.04 LTS "Resolute Raccoon" is released** (2026-04-23); 26.04.1 is out. [D1][D2] (high) Notable changes:
   - Python 3.14, glibc 2.43, GCC 15.2, kernel 7.0.
   - `sudo-rs` is now the default sudo.
   - Chrony replaces systemd-timesyncd.
   - **CUDA (`cuda-toolkit`), ROCm 7.1.0 (`rocm`), and Intel DPC++/oneDNN are now in the Ubuntu archive.** [D2] (high)
2. **openSUSE Leap 16.x and SLES 16.x use SELinux by default.** AppArmor cannot be selected at install time on Leap 16. [D3][D4][D5] (high)
3. **Fedora 45 is current** (released 2026-11-03, medium [D6]), and Fedora 43 reached EOL on 2026-12-02 (medium [D6]).
   - Fedora 45's `python3` is **3.15.3**. [D7] (high)
   - **NVIDIA's CUDA repo and Driver Installation Guide list only Fedora 44** [G29][G30] (high), so Fedora 45 currently needs RPM Fusion or Fedora 44 packages.
4. **Linux Mint 27 "Adrien" (Ubuntu "Resolute" base, kernel 7.0) is in BETA** (2026-11-27). The numbering jumps from 22.x to 27. The current stable release is 22.3 "Zena". [D8][D9] (high)
5. **NixOS 26.11 "Zokor"** was released on 2026-12-03. NixOS 26.05 reaches EOL on 2026-12-31. [D10] (high)
6. **Alpine 3.25** was released on 2026-12-03 (medium [D6]). Alpine has **no NVIDIA driver packages** in v3.25 main/community: only `linux-firmware-nvidia`, with `nvidia-src` in *edge/testing*. [D11] (high)
7. **Debian 11 LTS ended on 2026-08-31** (high [D12]).
   - **Debian 12 is deprecated in CUDA 13.5** and will be dropped in the next CUDA release. [G30] (high)
   - Debian 13 ships **no Intel GPU Level Zero driver** (`libze-intel-gpu1` exists only in forky). [G25] (high)
8. **ROCm 10.2.0 supports consumer Radeon only on Ubuntu and RHEL** (10.3, 9.9). Debian, SLES, and Oracle Linux are Instinct-only. Fedora, Arch, and Gentoo ship distro-built ROCm that AMD does not support. [G12] (high)
9. **Arch no longer ships the `nvidia` (proprietary-module) package.** Only `nvidia-open` (620.85.02) is in the official repos. `cuda` is 13.5.1 and `rocm-hip-sdk` is 10.2. [G26] (high)

---

## 1. Detection via `/etc/os-release`

**Algorithm:**

1. Parse `/etc/os-release`, falling back to `/usr/lib/os-release` (the precedence defined by os-release(5)).
2. Match on `ID` first.
3. If `ID` is unknown, walk `ID_LIKE` left to right.
4. Use `VERSION_ID` for gating. **Never parse `PRETTY_NAME`.**
5. For Linux Mint, map `UBUNTU_CODENAME` (or the Debian base on LMDE) to the parent repositories.

| Distro | `ID` | `ID_LIKE` | `VERSION_ID` format (example) | Extra keys worth reading | Confidence |
|---|---|---|---|---|---|
| Debian | `debian` | — | `"12"`, `"13"` (major only; absent on testing/sid) | `VERSION_CODENAME` (`bookworm`, `trixie`) | medium |
| Ubuntu | `ubuntu` | `debian` | `"22.04"`, `"24.04"`, `"26.04"` (point release **not** included) | `VERSION_CODENAME` (`jammy`, `noble`, `resolute`), `UBUNTU_CODENAME` | medium |
| Linux Mint | `linuxmint` | `"ubuntu debian"` (LMDE: `debian`) | `"22.3"` | `UBUNTU_CODENAME=noble` (22.x) → use it to choose Ubuntu repos | medium |
| RHEL | `rhel` | `"fedora"` | `"9.7"`, `"10.1"` (major.minor) | `PLATFORM_ID="platform:el9"` | medium |
| Rocky Linux | `rocky` | `"rhel centos fedora"` | `"9.x"` (full release) | `PLATFORM_ID="platform:el9"` | **high** (rocky-release spec [D13]) |
| AlmaLinux | `almalinux` | `"rhel centos fedora"` | `"9.x"` | `PLATFORM_ID` | medium |
| Oracle Linux | `ol` | `"fedora"` | `"9.x"` | `PLATFORM_ID` | medium |
| Fedora (Server) | `fedora` | — | `45` (unquoted integer) | `VARIANT_ID=server` (Server edition) | **high** (fedora-release spec [D14]) |
| openSUSE Leap | `opensuse-leap` | `"suse opensuse"` | `"16.0"` | — | medium |
| openSUSE Tumbleweed | `opensuse-tumbleweed` | `"opensuse suse"` | snapshot date, e.g. `"20261210"` | — | medium |
| SLES | `sles` | `"suse"` | `"15.7"`, `"16.0"` | — | medium |
| Arch Linux | `arch` | — | **absent** | `BUILD_ID=rolling` | **high** (filesystem pkg [D15]) |
| Manjaro | `manjaro` | `arch` | absent or release string | — | low |
| Gentoo | `gentoo` | — | baselayout version (not meaningful) | — | medium |
| NixOS | `nixos` | — (derivatives set `ID_LIKE=nixos`) | `"26.11"` | `VERSION_CODENAME=zokor`, `BUILD_ID` | **high** (nixpkgs version.nix [D16]) |
| Alpine | `alpine` | — | `"3.25.0"` (**three components**) | — | medium |

**Implementation traps:**

- `VERSION_ID` formats differ: `"12"`, `"24.04"`, `"9.7"`, `45`, `"3.25.0"`. Compare with a tolerant version parser.
- On RHEL clones, gate on `PLATFORM_ID` / major version rather than `ID`.
- Absent `VERSION_ID` means a rolling release.

---

## 2. Per-distribution details

Package-name conventions in this section:

- "venv" means a separate package is needed to get `python3 -m venv`.
- "build" means the compiler toolchain used for DKMS and for source builds of Python wheels.
- **Python** is the distro's default `python3` interpreter.

### 2.1 Debian 11 / 12 / 13

- **Lifecycle** (Debian LTS wiki [D12], high):
  - 11 bullseye: LTS ended **2026-08-31**. Only third-party paid ELTS remains (out of scope).
  - 12 bookworm: LTS runs from 2026-06-11 to **2028-06-30**.
  - 13 trixie: released 2025-08-09. Regular security support until about 2028-08-09, then LTS to **2030-06-30**. The latest point release is 13.8 (2026-11-21, medium [D6]).
- **Package manager:** `apt`.
  - Python: `python3`, **`python3-venv`** (required: venv is split out), `python3-pip`.
  - Build: `build-essential`, `linux-headers-$(uname -r)`.
  - Tools: `pciutils`. [G25] (high)
- **Default Python:** 11 → 3.9.2, 12 → 3.11.2, 13 → 3.13.5. [G25] (high)
- **NVIDIA:**
  - Distro packages need the `non-free` + `contrib` components and `non-free-firmware`. Versions: 11 → 470.256.02 (too old for CUDA 12), 12 → 535.261.03, 13 → **550.163.01**. Packages: `nvidia-driver`, `nvidia-kernel-dkms` (non-free), `nvidia-open-kernel-dkms` (contrib), `nvidia-smi`. Distro CUDA: `nvidia-cuda-toolkit` 12.4 on trixie. [G25] (high)
  - Vendor path: NVIDIA CUDA repo `debian12` / `debian13` with `cuda-keyring_1.1-1_all.deb` → `nvidia-open` (enable `contrib`). [G4] (high)
  - Debian 11 is **not** in the CUDA 13.5 support table. [G30] (high)
- **ROCm:**
  - AMD 10.2.0 supports Debian 13/12 for **Instinct only**. [G12] (high)
  - Distro packages are an old partial stack (`hipcc` 5.7.1, `rocm-smi` 6.1.2, `librocblas0` 5.5.1 in trixie). Not usable for vLLM. [G25] (high)
- **Intel:** trixie has `libze1` 1.20.6 but **no `libze-intel-gpu1` / `intel-opencl-icd`** (forky only). [G25] (high)
- **Defaults:**
  - Init: systemd. MAC: AppArmor (enabled by default since Debian 10, medium).
  - Firewall: no manager enabled by default. The nftables framework is available (medium).
  - glibc: 12 → 2.36, 13 → 2.41. [G30] (high)
- **Secure Boot:**
  - Debian's shim is signed, but DKMS modules "will be signed using a machine owner key (MOK)" at `/var/lib/dkms/mok.key`.
  - The public key must be enrolled with `sudo mokutil --import /var/lib/dkms/mok.pub`, which needs a reboot and console interaction.
  - Lockdown "will block out-of-tree modules including DKMS-managed drivers" until the key is enrolled. [D17] (high)

### 2.2 Ubuntu 22.04 / 24.04 / 26.04

- **Lifecycle** (ubuntu.com release cycle and 26.04 release notes, [D1][D18], high):
  - 22.04 jammy: standard support to **May 2027**, Pro/ESM to May 2032, Legacy add-on to May 2037.
  - 24.04 noble: standard to May 2029, ESM to 2034 (medium [D6]). The latest point release is 24.04.5.
  - 26.04 resolute: released **2026-04-23**. Standard support to **April 2031**, 10 years with Pro. 26.04.1 is out.
- **Package manager:** `apt`.
  - Python: `python3`, **`python3-venv`**, `python3-pip`.
  - Build: `build-essential`, `linux-headers-$(uname -r)`. Tools: `pciutils`.
- **Default Python:** 22.04 → 3.10, 24.04 → 3.12.3, 26.04 → **3.14** (3.14.3 in release). [G24][D2] (high)
- **NVIDIA:**
  - **Canonical-supported path:** `sudo ubuntu-drivers install --recommended` or `sudo ubuntu-drivers install nvidia:595`. *"The only drivers Ubuntu supports officially are those installed by the above methods."* [D2] (high)
  - Package example: `nvidia-driver-595-open` 595.112.07 (restricted on 24.04/26.04, multiverse on 22.04). [G24] (high)
  - **Vendor path:** CUDA repo `ubuntu2204` / `ubuntu2404` / `ubuntu2604` → `nvidia-open`. Compute-only: `libnvidia-compute nvidia-dkms-open`. [G4] (high)
  - **Distro CUDA (26.04 only):** `apt install cuda-toolkit` (13.1.1, with 13.2.2 in -proposed). [D2][G24] (high)
- **ROCm:**
  - AMD 10.2.0 supports 26.04.1, 24.04.5, and 22.04.5 (some families only). Ryzen APUs are supported on 26.04.1 and 24.04.5 only. [G12] (high)
  - Distro ROCm 7.1.0 is in universe on 26.04 (`apt install rocm`), and Canonical runs CI on gfx908, gfx1151, and gfx1201. [D2] (high)
- **Intel:** PPA `ppa:kobuk-team/intel-graphics` (24.04 with HWE, and 26.04). OMIX is supported on 26.04.1 and on 24.04.5 with HWE. [G36][G39] (high)
- **Defaults:**
  - Init: systemd. MAC: AppArmor; 26.04 adds many new AppArmor profiles. [D2] (high)
  - Firewall: `ufw`, present but inactive by default (medium).
  - glibc: 22.04 → 2.35, 24.04 → 2.39, 26.04 → 2.43. [D2] (high)
  - `sudo-rs` is the default sudo on 26.04. [D2] (high)
- **Secure Boot:**
  - `ubuntu-drivers` installs Canonical-signed pre-built NVIDIA kernel modules (`linux-modules-nvidia-*`) for archive kernels. No MOK enrollment is needed in that case (medium: mechanism not re-read on 2026-12-15).
  - DKMS paths (NVIDIA CUDA repo, `amdgpu-dkms`) need MOK enrollment, as on Debian.

### 2.3 Linux Mint (22.x, 27 beta, LMDE 7)

- **Lifecycle:**
  - 22 / 22.1 / 22.2 / 22.3 "Zena" (released 2026-01-11): supported to **2029-04-30**. [D6] (medium)
  - **Mint 27 "Adrien"**: BETA on 2026-11-27, LTS "until 2031", "Linux kernel 7.0 and an Ubuntu Resolute package base". [D8][D9] (high)
  - LMDE 7 "Gigi" (Debian-based), released 2025-10-14. [D6] (medium)
- **Package manager:** `apt`, with package names identical to the Ubuntu base (22.x = noble). NVIDIA through Mint's Driver Manager, which wraps `ubuntu-drivers` (medium).
- **GPU vendor support:** no vendor lists Mint. NVIDIA, AMD, and Intel repos must be selected by **`UBUNTU_CODENAME`**, not by Mint's own version.
- **Defaults:** systemd, AppArmor, `ufw` (medium).
- **Proposal:** treat Mint as "Ubuntu-of-codename X" with Tier 2 support.

### 2.4 RHEL 8 / 9 / 10 and rebuilds (Rocky, AlmaLinux, Oracle Linux)

- **Lifecycle** (end of maintenance; Red Hat policy as summarized by endoflife.date [D6], medium):

| Release | GA | Latest minor | Full support until | End of maintenance |
|---|---|---|---|---|
| RHEL 8 | 2019-05-07 | 8.10 | ended | **2029-05-31** |
| RHEL 9 | 2022-05-18 | 9.9 (2026-11-11) | 2027-05-31 | **2032-05-31** |
| RHEL 10 | 2025-05-20 | 10.3 (2026-11-11) | 2030-05-31 | **2035-05-31** |

  - Rocky and Alma track the same dates; Rocky/Alma 10.3 and 9.9 were released 2026-11-16 (medium [D6]).
  - Oracle Linux: 8 → 2029-07, 9 → 2032-06, 10 → 2035-06 (medium [D6]). The latest Oracle minor releases are unverified.
  - The 9.9 and 10.3 minors are also confirmed by the AMD ROCm 10.2.0 OS table. [G12] (high)
- **Package manager:** `dnf`.
  - Python: `python3` (venv is in the standard library, no extra package), `python3-pip`.
  - Build: `gcc gcc-c++ make` (or the "Development Tools" group), `kernel-devel-matched kernel-headers` (RHEL 9/10) or `kernel-devel-$(uname -r)` (RHEL 8). Tools: `pciutils`. [G4] (high for kernel-devel)
- **Default Python** (high [D19]):
  - RHEL 10 → **3.12**, the non-modular `python3` in BaseOS, supported for the whole RHEL 10 lifecycle. 3.14 is available in AppStream from 10.2.
  - RHEL 9 → 3.9; 3.11 and 3.12 are in AppStream (medium).
  - RHEL 8 → `platform-python` 3.6. `python3.11` and `python3.12` are in AppStream (medium [D20]). **The tool must install `python3.12` explicitly on EL8.**
- **NVIDIA:**
  - CUDA repo `rhel8` / `rhel9` / `rhel10`. Needs **EPEL** + CodeReady Builder (`crb` on clones). [G4] (high)
  - EL8/9: `dnf module enable nvidia-driver:open-dkms && dnf install nvidia-open`.
  - EL10: `dnf install nvidia-open`.
  - Compute-only: `nvidia-driver-cuda kmod-nvidia-open-dkms`.
  - **Precompiled signed streams** remove the DKMS/GCC requirement and make Secure Boot work out of the box. [G4] (high)
  - NVIDIA supports the clones only conditionally (bugs must reproduce on RHEL). [G29] (high)
  - RPM Fusion EL is an alternative (`akmod-nvidia`). [G28] (high)
- **ROCm** (AMD 10.2.0) [G12] (high):
  - RHEL 10.3/10.2/10.0/9.9/9.8/9.6/9.4 for Instinct; **10.3 and 9.9 for Radeon**. 8.10 for MI350 only.
  - Oracle Linux 10/9/8: Instinct.
  - Rocky 9: MI350 only.
  - **AlmaLinux is not listed.**
- **Intel:** OMIX supports RHEL 9.8 and 10.2. [G39] (high)
- **Defaults:**
  - Init: systemd. MAC: **SELinux enforcing**. Firewall: **firewalld** (high-level fact, medium).
  - glibc: 8 → 2.28, 9 → 2.34, 10 → 2.39. [G30] (high)
  - Kernels: 4.18 / 5.14 / 6.12.
- **Secure Boot:** DKMS needs MOK enrollment. NVIDIA's precompiled streams avoid it. With akmods (RPM Fusion), the key must be created and enrolled *before* the kmod is installed. [G28] (high)

### 2.5 Fedora (Server)

- **Lifecycle:** 45 released 2026-11-03, EOL about 2027-12-08. 44 released 2026-04-28, EOL about 2027-06-02. 43 EOL 2026-12-02. [D6] (medium)
- **Package manager:** `dnf` (DNF 5).
  - Python: `python3`, `python3-pip`.
  - Build: `gcc gcc-c++ make`, `kernel-devel-matched kernel-headers`. Tools: `pciutils`.
- **Default Python:** 45 → **3.15.3**, 44 → 3.14.11. [D7] (high)
  - Risk: PyTorch and vLLM wheel availability for CPython 3.15 is **unverified**. Use a uv-managed or `python3.12` interpreter (Fedora ships parallel 3.10–3.14 packages [D21], medium).
- **NVIDIA:**
  - **RPM Fusion**: `akmod-nvidia` + `xorg-x11-drv-nvidia-cuda`. The prebuilt **open** variant is the default. Pre-Turing GPUs need `akmod-nvidia-580xx`. [G28] (high)
  - NVIDIA CUDA repo: **`fedora44` only**. [G29] (high)
- **ROCm:** not supported by AMD. Fedora's native packages are `rocm-hip` 7.2.2, `rocm-runtime` 7.2.1, and `amdsmi` 7.2.1 (f45). [G34] (high)
- **Intel:** native `intel-compute-runtime` 26.35, `oneapi-level-zero` 1.33.1, `igt-gpu-tools`. [G34] (high)
- **Defaults:** systemd, **SELinux enforcing**, **firewalld**, glibc 2.43 on Fedora 44 [G30] (high for glibc; medium for the other defaults).
- **Secure Boot:** akmods + MOK enrollment, which must be done before the kmod build. [G28] (high)
- **Limit:** a 13-month lifecycle and vendor lag (CUDA repo is one release behind) make Fedora unsuitable as a "tested" production target.

### 2.6 openSUSE Leap 16.x / Tumbleweed, SLES 15 SP7 / 16.x

- **Lifecycle:**
  - Leap: "Each openSUSE Leap minor release is published once every 12 months … a full 24 months of community support". The final release, 16.6, ships in fall 2031. [D3] (high)
    - Leap 16.0: released 2025-10-01, EOL 2027-10-31.
    - Leap 16.1: release-notes publication 2026-09-24 [D5] (high). GA 2026-11-03 and EOL 2028-11-30 (medium [D6]).
    - Leap 15.6: EOL 2026-04-30 (medium [D6]).
  - SLES:
    - 16.0: GA 2025-11-04 (SUSE blog [D4], high).
    - 16.1: GA 2026-11-10 (medium [D6]).
    - 15 SP7: GA 2025-06-17; general support to 2031-07-31, LTSS to 2034-07-31 (medium [D6]).
- **Package manager:** `zypper`.
  - Python: Leap/SLES 16 `/usr/bin/python3` = **Python 3.13**, packages `python313`, `python313-pip`. Leap 16.1 adds 3.14 as a short-term interpreter **without** a full module stack. [D3][D5] (high)
  - Build: `zypper install -t pattern devel_basis` (medium), `kernel-default-devel`. Tools: `pciutils`.
  - **SLES 15 SP7 / Leap 15.6:** `python3` = 3.6. Use `python311` or `python312` (medium [D21]).
  - Tumbleweed: the default `python3` version is unverified.
- **NVIDIA:**
  - Leap 16: *"On supported GPUs, NVIDIA's open driver is installed by default along with the NVIDIA graphics driver repository."* [D3] (high)
  - Vendor CUDA repo `suse16` (SLES 16 / Leap 16) and `sles15` / `opensuse15`.
  - Packages: `nvidia-open`. Compute-only: `nvidia-compute-G07 nvidia-open-driver-G07`. SLES needs `SUSEConnect --product PackageHub/16.0/<arch>` first. [G4] (high)
  - Tumbleweed is **not** in the CUDA support table. [G30] (high)
- **ROCm:**
  - AMD 10.2.0: SLES 16.1, 16.0, and 15.7, **Instinct only**. [G12] (high)
  - openSUSE is not supported by AMD.
- **MAC:**
  - **SELinux on Leap 16.x / SLES 16.x** [D3][D4][D5] (high):
    - Leap 16: "Leap users cannot select AppArmor as the Linux Security Module (LSM) during a new installation. AppArmor can still be enabled post-installation."
    - SLES 16: SELinux is enforcing by default; it is permissive on SLES for SAP.
    - Upgrades from 15.6 keep AppArmor.
  - Tumbleweed new installs also default to SELinux (medium: implied by the openSUSE wiki "Switching from SELinux to AppArmor for Leap 16.0 and Tumbleweed" cited in [D3]).
  - SLES 15 SP7 / Leap 15.x: AppArmor (medium).
- **Other defaults:**
  - Init: systemd. Firewall: **firewalld** (Leap 16 notes discuss firewalld known issues [D3], high).
  - Leap 16 notes also warn that Docker may fail with nftables-only setups and suggest `firewall_backend = "iptables"`. [D3] (high)
  - glibc 2.40 on SLES 16 / Leap 16. [G30] (high)
  - **Leap 16 removed 32-bit support** (32-bit execution requires `grub2-compat-ia32`). [D3] (high)
- **Secure Boot:** SUSE-signed NVIDIA open-driver packages are installed automatically on Leap 16 [D3] (high for auto-install; the signing mechanism is medium). The vendor DKMS path needs MOK.

### 2.7 Arch Linux and Manjaro

- **Lifecycle:** rolling; no versions, no EOL.
- **Package manager:** `pacman`.
  - Python: `python` (3.14.10; venv included), `python-pip`.
  - Build: `base-devel`. Tools: `pciutils`. [G26] (high)
- **NVIDIA:**
  - `nvidia-open` / `nvidia-open-dkms` + `nvidia-utils` (620.85.02), `cuda` 13.5.1, `nvidia-container-toolkit` 1.20.2.
  - The **proprietary `nvidia` package is gone** from the official repos.
  - Pre-Turing GPUs need an AUR legacy branch (unverified package name). [G26] (high)
- **ROCm:** `rocm-hip-sdk`, `rocm-smi-lib`, and `amdsmi` are all **10.2**, so Arch is current with AMD. AMD does not support Arch. [G26] (high)
- **Intel:** `level-zero-loader` 1.34.0 [G26] (high). `intel-compute-runtime` could not be queried because of API rate limiting (unverified).
- **Defaults:**
  - Init: systemd.
  - MAC: none by default (AppArmor/SELinux optional; medium).
  - Firewall: none enabled by default (medium).
  - glibc: rolling.
- **Manjaro:**
  - Same package names, delayed by Manjaro's staging (stable branch `python` 3.14.10 matches Arch today [D21], medium).
  - NVIDIA through `mhwd` (medium).
  - **Not supported** by any GPU vendor. The `ID_LIKE` value is unverified (low).
- **Secure Boot:** not configured by default. The user must handle signing (e.g. sbctl/MOK). The tool should only *detect and warn*.
- **Limit:** a rolling ABI means kernel/driver/CUDA can move on any `pacman -Syu`. Pin nothing and expect breakage.

### 2.8 Gentoo

- **Lifecycle:** rolling.
- **Package manager:** `emerge` (Portage).
  - Python: `dev-lang/python`; 3.13, 3.14, and 3.15 slots are in the tree [D21] (medium). The default `PYTHON_TARGETS` value is unverified.
  - Tools: `sys-apps/pciutils`.
- **NVIDIA:** `x11-drivers/nvidia-drivers` (580.x, 595.x, 620.85.02, and 621.73.04 in the tree) [G27] (high). The `kernel-open` USE flag selects open modules (medium).
- **ROCm:** `dev-util/hip` up to 10.1.0 in the tree. [G27] (high)
- **Defaults:**
  - Init: **OpenRC** in the default profiles; systemd profiles exist (medium).
  - MAC: none; SELinux exists in hardened/selinux profiles (medium).
  - Firewall: none (medium).
  - libc: glibc, with musl profiles available.
- **Limit:** source-based builds mean CUDA/ROCm installs take hours and are configuration-dependent. The tool cannot reliably automate `make.conf`, USE flags, or kernel config. **Detect only**, and emit guidance.

### 2.9 NixOS

- **Lifecycle:** 26.11 "Zokor" released 2026-12-03 and supported to 2027-06-30. 26.05 "Yarara" EOL 2026-12-31. [D10] (high)
- **Package manager:** `nix`, with a **declarative** system configuration (`/etc/nixos/configuration.nix` or flakes).
  - Python: `python3` = 3.14.10 on 26.11 (3.13.18 on 26.05). [D21] (medium)
- **NVIDIA:** configured declaratively. Options include `hardware.nvidia.open`, `hardware.graphics.enable`, and `services.xserver.videoDrivers = [ "nvidia" ]` (medium: option names not re-verified for 26.11). CUDA comes from nixpkgs with `cudaSupport` (unfree).
- **ROCm:** `rocmPackages` in nixpkgs (version unverified).
- **Defaults:**
  - Init: systemd. MAC: none (AppArmor optional).
  - Firewall: the NixOS firewall module (`networking.firewall`) is enabled by default (medium).
  - glibc. No FHS.
- **Limits:**
  - The tool **must not** imperatively install packages or edit `/etc`. Changes are lost on rebuild, or impossible because `/etc` is generated.
  - Pip-installed manylinux wheels (PyTorch, vLLM) need `programs.nix-ld` or an FHS environment (medium).
  - **Proposal: detect, then emit a Nix snippet; never mutate the system.**

### 2.10 Alpine Linux

- **Lifecycle:** 3.25 released 2026-12-03 (EOL 2028-11-01), 3.24 (EOL 2028-06-01), 3.23 (EOL 2027-11-01). [D6] (medium)
- **Package manager:** `apk`.
  - Python: `python3` (3.14.11 on 3.25 [D21]; venv is included, medium), `py3-pip`.
  - Build: `build-base`. Tools: `pciutils`. [D11] (high)
- **libc:** **musl.** The NVIDIA CUDA user-space, CUDA toolkit, ROCm, and PyTorch/vLLM manylinux wheels are glibc-only builds, and **no vendor lists Alpine**.
  - `gcompat` exists in main, but it is a partial compatibility shim and no vendor supports it.
  - **Classification: CUDA/ROCm/vLLM unsupported.** (high that no vendor supports it [G12][G30]; the gcompat inadequacy is medium)
- **NVIDIA:** no driver packages in v3.25. Only `linux-firmware-nvidia`; `nvidia-src` is in edge/testing. [D11] (high)
- **Intel:** `intel-compute-runtime` and `level-zero` are in community. [D11] (high)
- **Vulkan:** Mesa Vulkan (`vulkan-tools` in main) [D11] (high), so llama.cpp CPU/Vulkan builds are the only realistic path.
- **Defaults:**
  - Init: **OpenRC**. MAC: none.
  - Firewall: none by default (`awall` optional) (medium).

---

## 3. Secure Boot, DKMS, and MOK: cross-distro summary

| Distro | Signed NVIDIA modules without MOK? | Mechanism | Tool behavior |
|---|---|---|---|
| Ubuntu | Yes, via `ubuntu-drivers` (medium) | Canonical-signed `linux-modules-nvidia-*` | Prefer `ubuntu-drivers` when SB is on |
| RHEL/Rocky/Alma/OL 9–10 | Yes, with NVIDIA **precompiled streams** [G4] (high) | Pre-built kmods; SB "works out of the box" per [G4] | Prefer precompiled when SB is on |
| openSUSE Leap 16 / SLES 16 | Yes, with distro-installed open driver (medium) | SUSE-built packages | Prefer distro packages |
| Debian | **No** [D17] (high) | DKMS + MOK (`/var/lib/dkms/mok.pub`) | Explain the `mokutil --import` + reboot. Never automate the MOK password. |
| Fedora | **No** [G28] (high) | akmods + MOK, before the kmod build | Same |
| Arch/Manjaro/Gentoo | No | User-managed | Detect and warn only |
| AMD `amdgpu-dkms`, any distro | No (DKMS) | MOK | Prefer the **inbox** amdgpu where AMD allows it (Ryzen APUs use inbox [G12]) |

- Detect SB state with `mokutil --sb-state` or the EFI variable (see gpu-stacks.md §5).
- If SB is on and the driver path is DKMS, **stop before installing** and require explicit operator acknowledgment.

---

## 4. Full compatibility matrix and proposed support tiers

**Column legend:**

- **NVIDIA path:** the recommended install path. "Vendor" is the NVIDIA CUDA repo, "Distro" is the distribution's own packages.
- **ROCm:** "AMD" means listed in the AMD 10.2.0 matrix. "Distro" means community or distro packages that AMD does not support.
- **Intel:** Level Zero compute-runtime availability.

**Tier definitions:**

- **Tier 1 (tested):** CI on every release, full install, monitoring, and hardening.
- **Tier 2 (best effort):** code paths exist, community-tested, bugs accepted.
- **Tier 3 (detect only):** inventory and report; no install actions.
- **Unsupported:** detect, then refuse with an explanation.

| Distro | Versions | os-release `ID` (`ID_LIKE`) | Pkg mgr | Init | MAC (default) | Python (default) | NVIDIA path | ROCm | Intel | Proposed tier |
|---|---|---|---|---|---|---|---|---|---|---|
| Ubuntu | **26.04** | `ubuntu` (`debian`) | apt | systemd | AppArmor | 3.14 | Distro `ubuntu-drivers` (595) or Vendor `ubuntu2604`; CUDA in archive | AMD 10.2 (all families incl. Radeon and Ryzen); Distro 7.1.0 | PPA, OMIX, archive | **Tier 1** |
| Ubuntu | **24.04** | `ubuntu` (`debian`) | apt | systemd | AppArmor | 3.12 | Distro or Vendor `ubuntu2404` | AMD 10.2 (all families) | PPA (HWE), OMIX (HWE) | **Tier 1** |
| Ubuntu | 22.04 | `ubuntu` (`debian`) | apt | systemd | AppArmor | 3.10 | Distro or Vendor `ubuntu2204` | AMD 10.2 (subset, HWE 6.8) | archive (old) | Tier 2 |
| Debian | **13** | `debian` | apt | systemd | AppArmor | 3.13 | Vendor `debian13` (distro 550 is too old for CUDA 13) | AMD: Instinct only; Distro: old | **none in trixie** | **Tier 1** (NVIDIA / CPU / Vulkan); AMD Radeon and Intel Tier 3 |
| Debian | 12 | `debian` | apt | systemd | AppArmor | 3.11 | Vendor `debian12` (deprecated in CUDA 13.5) | AMD: MI350/MI200 only | old | Tier 2 (until CUDA drops it) |
| Debian | 11 | `debian` | apt | systemd | AppArmor | 3.9 | Distro 470 only; no CUDA 13 | no | old | **Unsupported** (LTS ended 2026-08-31) |
| Linux Mint | 22.x (noble); 27 beta (resolute); LMDE 7 | `linuxmint` (`ubuntu debian`) | apt | systemd | AppArmor | as Ubuntu base | As Ubuntu by `UBUNTU_CODENAME` | Via Ubuntu base (unofficial) | Via Ubuntu base | Tier 2 (LMDE: Tier 3) |
| RHEL | **10** (10.3) | `rhel` (`fedora`) | dnf | systemd | SELinux | 3.12 | Vendor `rhel10` (precompiled or DKMS) + EPEL | AMD 10.2 (Instinct and Radeon on 10.3) | OMIX (10.2) | **Tier 1** |
| RHEL | **9** (9.9) | `rhel` (`fedora`) | dnf | systemd | SELinux | 3.9 (3.12 available) | Vendor `rhel9` + EPEL | AMD 10.2 (Instinct; Radeon on 9.9) | OMIX (9.8) | **Tier 1** |
| RHEL | 8 (8.10) | `rhel` (`fedora`) | dnf | systemd | SELinux | 3.6 (3.12 available) | Vendor `rhel8` | AMD: MI350 only | — | Tier 2 (needs `python3.12`) |
| Rocky Linux | 10, 9 (8) | `rocky` (`rhel centos fedora`) | dnf | systemd | SELinux | as RHEL | Vendor `rhel*` (conditional support) | AMD: Rocky 9 MI350 only; otherwise as RHEL (unofficial) | as RHEL (unofficial) | **Tier 1 CI stand-in for EL9/EL10**; 8 → Tier 2 |
| AlmaLinux | 10, 9 (8) | `almalinux` (`rhel centos fedora`) | dnf | systemd | SELinux | as RHEL | Vendor `rhel*` (conditional) | Not listed by AMD | as RHEL (unofficial) | Tier 2 |
| Oracle Linux | 10, 9, 8 | `ol` (`fedora`) | dnf | systemd | SELinux | as RHEL | Vendor `rhel*` (RHCK and UEK validated in CUDA 13.5) | AMD: Instinct (UEK) | — | Tier 2 |
| Fedora Server | 45 (44) | `fedora`, `VARIANT_ID=server` | dnf | systemd | SELinux | 3.15 (44: 3.14) | RPM Fusion `akmod-nvidia`; Vendor only `fedora44` | Distro 7.2.x (unofficial) | Distro | Tier 2 |
| openSUSE Leap | 16.1, 16.0 | `opensuse-leap` (`suse opensuse`) | zypper | systemd | **SELinux** | 3.13 | Distro (open driver auto-installed) or Vendor `suse16` | no | — | Tier 2 |
| openSUSE Tumbleweed | rolling | `opensuse-tumbleweed` (`opensuse suse`) | zypper | systemd | SELinux (new installs, medium) | unverified | Distro (not in CUDA table) | no | — | Tier 3 |
| SLES | 16.1, 16.0 | `sles` (`suse`) | zypper | systemd | **SELinux** | 3.13 | Vendor `suse16` (+ PackageHub) | AMD: Instinct only | — | Tier 2 |
| SLES | 15 SP7 | `sles` (`suse`) | zypper | systemd | AppArmor | 3.6 (3.11/3.12 available) | Vendor `sles15` | AMD: Instinct only | — | Tier 2 |
| Arch Linux | rolling | `arch` | pacman | systemd | none | 3.14 | Distro `nvidia-open` + `cuda` 13.5.1 | Distro 10.2 (unofficial) | Distro | Tier 2 |
| Manjaro | rolling (stable branch) | `manjaro` (`arch`, low) | pacman | systemd | none (medium) | 3.14 | Distro via `mhwd` | Distro (unofficial) | Distro | Tier 3 |
| Gentoo | rolling | `gentoo` | emerge | **OpenRC** (systemd optional) | none | multi-slot | Distro `nvidia-drivers` (source) | Distro (unofficial) | Distro | Tier 3 |
| NixOS | 26.11 (26.05 EOL 2026-12-31) | `nixos` | nix (declarative) | systemd | none | 3.14 | Declarative module (emit config only) | nixpkgs (unofficial) | nixpkgs | Tier 3 |
| Alpine | 3.25, 3.24, 3.23 | `alpine` | apk | **OpenRC** | none | 3.14 | **None** (no driver packages) | **None** | compute-runtime (community) | Tier 3 (CPU/Vulkan only); **CUDA/ROCm/vLLM unsupported** |
| openSUSE Leap 15.6 / Fedora ≤ 43 / Ubuntu interim / Debian ≤ 11 | EOL | — | — | — | — | — | — | — | — | **Unsupported** |

### 4.1 Tier justification

- **Tier 1: Ubuntu 24.04 and 26.04, Debian 13, RHEL 9 and 10 (CI on Rocky Linux 9/10).**
  - These are the only targets where all of the following hold:
    - The NVIDIA CUDA repo and Driver Installation Guide list them. [G4][G30]
    - The NVIDIA Container Toolkit and DCGM list them, except Debian 13 for the Container Toolkit. [G32][G9]
    - AMD lists them for ROCm 10.2, with Debian 13 for Instinct only. [G12]
    - Upstream security support runs to at least 2028. [D1][D12][D6]
  - The two Ubuntu LTS releases also have the broadest Intel (PPA, OMIX) and AMD Radeon/Ryzen coverage.
  - RHEL is the reference for vendor support on enterprise hosts. Rocky Linux is listed by name in the CUDA 13.5 table [G30] and the Container Toolkit table [G32], so it is the most defensible free CI stand-in. The `rocky-release` spec confirms `ID_LIKE="rhel centos fedora"` [D13].
  - **Debian 13 is Tier 1 for NVIDIA/CPU/Vulkan only.** AMD Radeon is not AMD-supported on Debian, and trixie ships no Intel Level Zero driver.
- **Tier 2:**
  - Ubuntu 22.04: standard support ends May 2027.
  - Debian 12: deprecated by CUDA 13.5.
  - RHEL/Rocky/Alma/OL 8: Python 3.6 default, kernel 4.18, ROCm limited to MI350.
  - AlmaLinux and Oracle Linux: binary-compatible, but conditional NVIDIA support and not AMD-listed (Alma).
  - Fedora: 13-month lifecycle, Python 3.15, vendor repo lags.
  - openSUSE Leap 16 / SLES 15 SP7 / 16: vendor-listed for NVIDIA. AMD is Instinct-only. SELinux policy work is needed on 16.
  - Linux Mint 22.x: Ubuntu-derived, so it is handled by codename mapping.
  - Arch: current vendor-equivalent packages, but rolling.
- **Tier 3 (detect only):**
  - Tumbleweed and Manjaro: rolling and not vendor-listed.
  - Gentoo: source-based, OpenRC default, not automatable safely.
  - NixOS: declarative; the tool must not mutate the system.
  - Alpine: musl, no GPU vendor stack. Inventory, CPU and Vulkan advice only.
  - LMDE: Debian-based Mint variant.
- **Unsupported:** every release past its upstream EOL on 2026-12-15 (Debian 11, Leap 15.6, Fedora 43 and older, Ubuntu interim releases past EOL). Detection still runs and reports the reason.

---

## 5. Recommendations for Phase 2

1. Build the detection layer on `/etc/os-release` + sysfs (§1, and gpu-stacks.md §5). Commit real `os-release` fixtures for all Tier 1 and Tier 2 targets. Container-based capture was not possible in Phase 1.
2. Choose the Python interpreter independently of the distro default:
   - The defaults range from **3.6 (EL8, SLES 15) to 3.15 (Fedora 45)**.
   - Pin a project-supported range (for example 3.10–3.13) and install a matching interpreter: `python3.12` on EL8/EL9, `python313` on SUSE 16, or a uv-managed CPython.
   - PyTorch/vLLM wheel availability for 3.14 and 3.15 is **unverified**.
3. Driver-install policy:
   - Prefer distro-signed paths when Secure Boot is on: `ubuntu-drivers`, RHEL precompiled streams, SUSE distro packages.
   - Otherwise use the NVIDIA CUDA repo with `nvidia-open` and branch pinning.
4. Implement SELinux handling (file contexts for model and cache directories, `container_t` access to GPU devices) for the RHEL family, Fedora, **and SUSE 16**. Do not assume AppArmor on SUSE.
5. Re-verify this document at each upstream release. These facts move fastest: NVIDIA production branch, CUDA minor version, ROCm minor version, Fedora/Alpine/NixOS release, and CUDA distro deprecations.

---

## Sources

| ID | Organization | Title | URL | Type | Date (if known) | Accessed |
|---|---|---|---|---|---|---|
| D1 | Canonical | Ubuntu 26.04 LTS release notes | https://documentation.ubuntu.com/release-notes/26.04/ | Distro release notes | 2026-04-23 | 2026-12-15 |
| D2 | Canonical | Ubuntu 26.04 LTS summary for LTS users | https://documentation.ubuntu.com/release-notes/26.04/summary-for-lts-users/ | Distro release notes | 2026-04-23 | 2026-12-15 |
| D3 | openSUSE Project | openSUSE Leap 16.0 Release Notes (txt) | https://doc.opensuse.org/release-notes/x86_64/openSUSE/Leap/16.0/release-notes-leap-160.txt | Distro release notes | file dated 2026-11-02 | 2026-12-15 |
| D4 | SUSE | SUSE Linux Enterprise Server 16.0 Release Notes; "What is new in SLES 16.0" | https://documentation.suse.com/releasenotes/sles/html/releasenotes_sles_16.0/index.html ; https://www.suse.com/blog/what-is-new-in-suse-linux-enterprise-server-16-0/ | Distro release notes / vendor blog (via search summary) | GA 2025-11-04 | 2026-12-15 |
| D5 | openSUSE Project | openSUSE Leap 16.1 Release Notes (txt) | https://doc.opensuse.org/release-notes/x86_64/openSUSE/Leap/16.1/release-notes-leap-161.txt | Distro release notes | Publication 2026-09-24 | 2026-12-15 |
| D6 | endoflife.date | Lifecycle API: debian, ubuntu, linuxmint, rhel, rocky-linux, almalinux, oracle-linux, fedora, opensuse, sles, alpine-linux, nixos | https://endoflife.date/api/ | Secondary aggregator (medium) | n/a | 2026-12-15 |
| D7 | Fedora Project | mdapi: python3 (f44, f45) | https://mdapi.fedoraproject.org/f45/pkg/python3 | Distro package metadata | n/a | 2026-12-15 |
| D8 | Linux Mint | The Linux Mint Blog: "Linux Mint 27 'Adrien' – BETA Release" | https://blog.linuxmint.com/ | Distro announcement | 2026-11-27 | 2026-12-15 |
| D9 | Linux Mint | What's new in Linux Mint 27 | https://www.linuxmint.com/rel_adrien_whatsnew.php | Distro release notes | n/a | 2026-12-15 |
| D10 | NixOS | NixOS blog (26.11 "Zokor", 26.05 "Yarara" announcements) | https://nixos.org/blog/ | Distro announcement | 2026-12-03 | 2026-12-15 |
| D11 | Alpine Linux | Alpine package index (v3.25 / edge) | https://pkgs.alpinelinux.org/packages | Distro package archive | n/a | 2026-12-15 |
| D12 | Debian | Debian LTS wiki (schedule) | https://wiki.debian.org/LTS | Distro lifecycle page | n/a | 2026-12-15 |
| D13 | Rocky Enterprise Software Foundation | rocky-release.spec (r9) | https://git.rockylinux.org/staging/rpms/rocky-release/-/raw/r9/SPECS/rocky-release.spec | Distro source package | n/a | 2026-12-15 |
| D14 | Fedora Project | fedora-release.spec (rawhide) | https://src.fedoraproject.org/rpms/fedora-release/raw/rawhide/f/fedora-release.spec | Distro source package | n/a | 2026-12-15 |
| D15 | Arch Linux | filesystem package: os-release | https://gitlab.archlinux.org/archlinux/packaging/packages/filesystem/-/raw/main/os-release | Distro source package | n/a | 2026-12-15 |
| D16 | NixOS | nixpkgs nixos/modules/misc/version.nix | https://github.com/NixOS/nixpkgs/blob/nixos-unstable/nixos/modules/misc/version.nix | Distro source | n/a | 2026-12-15 |
| D17 | Debian | SecureBoot wiki (DKMS and MOK) | https://wiki.debian.org/SecureBoot | Distro documentation | n/a | 2026-12-15 |
| D18 | Canonical | Ubuntu release cycle | https://ubuntu.com/about/release-cycle | Distro lifecycle page | n/a | 2026-12-15 |
| D19 | Red Hat | RHEL 10: Installing and using dynamic programming languages — Installing and using Python | https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/10/html/installing_and_using_dynamic_programming_languages/installing-and-using-python | Vendor docs (via search summary) | n/a | 2026-12-15 |
| D20 | Red Hat | RHEL 9: Installing and using Python | https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/installing_and_using_dynamic_programming_languages/assembly_installing-and-using-python_installing-and-using-dynamic-programming-languages | Vendor docs (not fetched; medium) | n/a | 2026-12-15 |
| D21 | Repology | Project "python" across repositories | https://repology.org/project/python/versions | Secondary aggregator (medium) | n/a | 2026-12-15 |
| G4, G9, G12, G24–G30, G32, G34, G36, G39 | NVIDIA / AMD / Intel / distro archives | See `gpu-stacks.md` Sources (S4, S9, S12, S24–S30, S32, S34, S36, S39) | see gpu-stacks.md | Vendor docs / distro archives | see gpu-stacks.md | 2026-12-15 |
