# Hardware inventory and readiness check

`local-ai system` inspects the host **read-only**, without root. It reports what it can
and does not fail when a source is missing: a missing value is shown as unknown, with the
reason, in the section's `unknown` map (`--json`) or with `-v`.

| Command | Purpose | Exit code |
|---|---|---|
| `local-ai system detect` | Distribution, support tier and a one-screen hardware summary | 0 |
| `local-ai system inventory [--section S]` | Full machine sheet, or one of `platform`, `os`, `cpu`, `memory`, `accelerators`, `storage`, `network`, `software`, `config` | 0 |
| `local-ai system check` | Readiness checks, recommendations and an overall verdict | 0 / 14 / 4 |

Every command accepts the global `--json` flag. The JSON document goes to stdout, and the
human-readable lines go to stderr. Colors follow `NO_COLOR`/`--no-color`. Status markers
(`[ OK ]`, `[WARN]`, `[FAIL]`, `[INFO]`) are always printed, so the output still reads
correctly without color.

The installer calls the same code through the public API:

```python
from local_ai_infra.hardware import collect_inventory, evaluate_readiness, Inventory, ReadinessReport
from local_ai_infra.hardware import run_system_check   # collect + evaluate + render + console.result()
```

## 1. Sources read

All `/proc`, `/sys` and `/dev` paths are resolved under `LOCAL_AI_ROOT`. Tests use this to
run the real probes against fake trees. Python bindings (NVML, AMD SMI) and `psutil`
describe the running host, so they are only used when the root is `/`.

| Section | Sources | Without them |
|---|---|---|
| CPU | `/proc/cpuinfo`, `/proc/sys/kernel/arch`, `/sys/devices/system/cpu/{online,cpuN/topology,cpu0/cpufreq,cpu0/cache}`, `/sys/devices/system/node/node*` | Each missing fact is listed under `unknown` with its reason |
| Virtualization | `systemd-detect-virt --vm/--container` (if installed), `/sys/hypervisor/type`, cpuid `hypervisor` flag, `/.dockerenv`, `/run/.containerenv`, `/run/systemd/container` | Reported as "none detected" |
| Platform | `/proc/sys/kernel/hostname`, `/etc/machine-id` (**only a truncated SHA-256 is reported**), `/sys/class/dmi/id/*` (vendor, product, board, BIOS, `chassis_type`), `/sys/firmware/efi` (UEFI vs BIOS), Secure Boot, `/sys/class/tpm/tpm*/tpm_version_major`, `/proc/uptime`, `btime` in `/proc/stat` | Serials and the product UUID are usually root-only (mode 0400): reported as `requires root`. When readable they are masked except the last 4 characters (`****1234`). OEM placeholders such as "To Be Filled By O.E.M." are dropped |
| OS | `/etc/os-release` (NAME, VERSION, ID, ID_LIKE, VERSION_ID, PRETTY_NAME) and the support tier (`distributions.detect`), `/proc/sys/kernel/{osrelease,version}`, `/proc/cmdline` (**credential-like values redacted**: `*pass*=`, `*secret*=`, `*token*=`, `*key*=`, `*cred*=`), `/proc/1/comm`, `systemctl --version` / `get-default`, `python3[.N] --version`, the first package manager on `PATH`, `/etc/localtime`, `LANG` from `/etc/locale.conf` or `/etc/default/locale`, `timedatectl show`, AppArmor profile count (`/sys/kernel/security/apparmor/profiles`, root only), active firewall (`systemctl is-active firewalld/ufw/nftables/iptables/netfilter-persistent`, `/etc/ufw/ufw.conf`), AI kernel modules and versions (`/sys/module/*/version`), sysctls `vm.swappiness`, `vm.overcommit_memory`, `vm.max_map_count`, THP mode, cgroup version, `memlock`/`nofile` from `/proc/self/limits` | Each command runs only if installed. Nothing is changed |
| Memory | `/proc/meminfo`, `/proc/pressure/{cpu,memory,io}` (PSI avg60), `/sys/fs/cgroup` (version), `memory.max` along `/proc/self/cgroup` (most restrictive), EDAC (`/sys/devices/system/edac/mc/mc*`: `dimm*/dimm_edac_mode`, `ce_count`, `ue_count`), DIMMs through `dmidecode -t memory` (size, type, speed, configured speed, manufacturer, part number; **serial numbers are dropped**) | PSI is unknown on kernels < 4.20. `memory.max` is read on cgroup v2 only. DIMMs: `requires root`, or `unavailable: install dmidecode` |
| PCI | `/sys/bus/pci/devices/*/{vendor,device,class,driver,numa_node}`, plus `{current,max}_link_{speed,width}` for every reported accelerator (`pcie` field; omitted for integrated devices that report `Unknown` or width 0/255). Names come from the host `pci.ids` (`/usr/share/misc`, `/usr/share/hwdata`) | Without `pci.ids`, names are printed as `<vendor> device vvvv:dddd` |
| NVIDIA | `/sys/module/nvidia/version`, `/dev/nvidia{ctl,N,-uvm}`, NVML (`nvidia-ml-py`, optional extra `[nvidia]`), else `nvidia-smi --query-gpu=pci.bus_id,name,memory.total,driver_version,compute_cap --format=csv,noheader,nounits` | VRAM and compute capability are unknown. The note says why |
| AMD | `/sys/bus/pci/devices/X/mem_info_vram_total`, `/sys/class/kfd/kfd/topology/nodes/*/properties` (`gfx_target_version`, `location_id`), `/dev/kfd`, `/dev/dri/renderD*`, optional `amdsmi` Python module | The gfx target is reported as "unknown (unverified)" |
| Intel GPU | PCI class 0x03 with driver `i915`/`xe`, DRM nodes under the PCI device | Discrete VRAM size is not exposed by sysfs, so it is reported as unknown |
| NPU / accel | `/sys/class/accel/accel*/device{,/driver}`, `/dev/accel/accel*` | — |
| Coral TPU | PCI `1ac1:089a`, driver `apex` (`gasket-dkms`), `/dev/apex_*`, USB `/sys/bus/usb/devices/*/id{Vendor,Product}` | — |
| Storage | `/proc/self/mounts`, `statvfs()` of the model store (or its nearest existing parent), `/sys/block/*/{size,queue/rotational,queue/nr_requests,queue/scheduler,device/model}`, device-mapper `dm/name` and `slaves/` (LVM/LUKS/RAID) | — |
| SMART | `smartctl --json -H -A /dev/X`, else `nvme smart-log -o json /dev/nvmeN`, **only when root** | `health: "requires root"` or `"unavailable: install smartmontools"` |
| Network | `/sys/class/net/*/{operstate,mtu,speed,device/driver}`, `/proc/net/route`, `/proc/net/ipv6_route`, `psutil.net_if_addrs()` | Addresses are not collected for a relocated root |
| Config (local-ai) | the effective settings (`ctx.settings.model_dump()`; credential-like keys keep path values only, other strings become `***REDACTED***`), the config file path with its sha256 and mtime, the number of entries in `models.lock`, the catalog age (`/var/lib/local-ai/catalog/catalog.json`), the journal entry count and the last operation (`/var/lib/local-ai/journal/<op-id>.json`), the number of entries in `managed-files.json`, `/opt/local-ai/*/current` symlink targets, `local-ai*.service` units in `/etc/systemd/system` with `systemctl is-enabled` | Every missing item is reported as "not installed" in `unknown` |
| Software | `platform.python_version()`, `/proc/sys/kernel/osrelease`, `ld-musl-*` vs `ld-linux*` / `CS_GNU_LIBC_VERSION`, `/run/systemd/system`, `docker`/`podman` on `PATH`, `/sys/fs/selinux/enforce`, `/sys/module/apparmor/parameters/enabled`, `mokutil --sb-state`, else the `SecureBoot-8be4df61-…` EFI variable, `/sys/module/<driver>` | — |

No command needs root. External programs run only through `ctx.cmd.run()` with argument
vectors, `mutating=False`, and a 20-second timeout. A missing program is skipped and is
never an error.

## 2. Processor families

Each accelerator is an `Accelerator(kind, vendor, model, pci_address, pci_id, driver,
driver_version, memory_bytes, compute_api, usable_for_inference, notes, ...)`. Probes are
**Strategy** classes (`hardware/gpu.py`, `hardware/accel.py`) held in a registry and run
by priority. The first strategy that claims a PCI function owns it.

| Kind | Detected by | Used for inference | Notes |
|---|---|---|---|
| **CPU** | always listed | yes | ISA flags: AVX/AVX2/AVX-512 (`avx512f`, `avx512_vnni`, `avx512_bf16`), AMX (`amx_tile`, `amx_bf16`, `amx_int8`), ARM (`asimd`, `sve`, `sve2`, `i8mm`, `bf16`) |
| **GPU** | NVIDIA `0x10de`, AMD `0x1002`, Intel `0x8086` with PCI class 0x03 | when the vendor driver is bound and device nodes exist | NVIDIA without PCI but with `/dev/nvidia*` is reported as "device nodes only" (container) |
| **NPU** | driver `intel_vpu`/`amdxdna`, Intel PCI class 0x12, AMD `1022:1502`/`1022:17f0`, non-PCI `/sys/class/accel` devices | Intel NPU through OpenVINO only | Small INT4 models, short contexts. AMD XDNA is reported but no managed runtime targets it |
| **TPU** | Coral Edge TPU PCIe `1ac1:089a`, `/dev/apex_*`, USB ids (unverified) | no | The Edge TPU runs compiled TFLite models only (about 8 MB SRAM). **Cloud TPUs are a Google Cloud service, not local hardware** |
| **LPU** | Groq vendor `0x1de0` | no | Groq LPUs are mainly consumed as a cloud service. No open local runtime is integrated |
| **DPU** | NVIDIA BlueField (`15b3:a2d0-a2df, a2e2, c2d1-c2d7`), AMD Pensando (`0x1dd8`), Intel IPU (`8086:11df, 1452, 145c`) | no | Network offload, not used for inference. One record per PCI slot |
| **OTHER** | Habana `0x1da3`, Tenstorrent `0x1e52`, Hailo `0x1e60`, any other PCI class 0x12 | no | "unknown accelerator" when the vendor is not known |

### Id verification (2026-12-15)

Every hard-coded id was checked against the pci-ids database
(<https://pci-ids.ucw.cz/v2.2/pci.ids>, version 2026.12.14):

- `1de0 Groq` / `0000 TSP [GroqChip]`.
- `1ac1 Global Unichip Corp.` / `089a Coral Edge TPU`.
- `1dd8 AMD Pensando Systems`.
- `15b3` BlueField entries.
- `8086` "Infrastructure Data Path Function".
- `1022:1502` and `1022:17f0` "Neural Processing Unit".

The Coral PCIe id also appears in the official guide (<https://coral.ai/docs/m2/get-started/>).
The Coral **USB** ids `1a6e:089a` and `18d1:9302` are not in `usb.ids` 2026.11.25, and we
could not find them on an official Coral page. Detections based on them carry an
"unverified id" note.

## 3. Readiness checks

Verdict:

| Verdict | When | Exit code |
|---|---|---|
| `NOT_READY` | any check is FAIL | `PRECHECK` (4) |
| `READY_WITH_WARNINGS` | any check is WARN | `DEGRADED` (14) |
| `READY` | all checks are PASS or INFO | `OK` (0) |

| Id | PASS | WARN | FAIL | Rationale |
|---|---|---|---|---|
| `distro.tier` | Tier 1 | Tier 2 (best effort) | Tier 3, unsupported, no os-release | Support policy D-07 (`distributions/detect.py`) |
| `cpu.arch` | x86_64, aarch64 | — | anything else | The only targets with runtime builds |
| `cpu.isa` | x86 AVX2 (AVX-512/AMX listed as bonus); ARM NEON | AVX only, no AVX, unknown flags | — | AVX2 is the practical minimum for fast llama.cpp CPU kernels. In a VM, missing flags usually mean the CPU model is not set to `host` |
| `memory.total` | ≥ 16 GiB | 8–16 GiB | < 8 GiB | An 8B Q4_K_M model (~5 GiB) plus KV cache plus the OS. Uses the cgroup `memory.max` when it is lower than RAM |
| `memory.available` | — | < 4 GiB | — | Models must be loaded into free memory |
| `memory.pressure` | — | PSI memory `some avg60` ≥ 10 % | — | The host is already memory-starved |
| `memory.swap` | swap present | — (INFO if none) | — | Optional: helps the kernel evict cold pages before the OOM killer acts |
| `cgroup.version` | v2 | v1 / hybrid / unknown | — | `MemoryMax=` and other unit resource limits need v2 |
| `storage.free` | ≥ 2 × `models.min_free_disk_gib` | between 1× and 2× | < `models.min_free_disk_gib` (default 20) | Measured on the model store's file system. A 70B Q4 model alone is about 40 GiB |
| `storage.media` | solid state | HDD (rotational, also through LVM/LUKS) or network FS | — | Model load time |
| `storage.health` | — | — | SMART reports failure | Root only |
| `memory.ecc` | — | uncorrected EDAC errors since boot | — | Faulty DIMM |
| `gpu.present` | GPU(s) found | — (INFO if none: CPU-only) | — | |
| `gpu.driver.*` | vendor driver bound | none, `nouveau`, `vfio-pci` | — | Remediation names the real flag: `local-ai install --gpu-driver auto` (then reboot and install again). An unsupported GPU (compute capability < 5.0, e.g. Kepler) says why and that inference stays on CPU; its legacy driver (`--gpu-driver nvidia-driver-470-server`) is for monitoring/Vulkan only |
| `gpu.nodes.*` | nodes present and RW for the user | missing, or not accessible | — | The service account must be in the `render`/`video` groups |
| `pcie.*` | link at max width and speed | current width < max width (e.g. x4 of x16) | — (INFO when only the speed is lower) | Width limits model loading and multi-GPU traffic. Laptops often wire the dGPU at x4/x8 by design. **Speed** below the maximum is normal at idle because of PCIe power management, so it is only INFO: re-check under load |
| `nvidia.cc.*` | ≥ 7.5 (Turing) | < 7.5, unknown, or inferred from the PCI id without a driver (shown as `3.0 (Kepler, inferred from the PCI id, no driver)`) | — | CUDA 13 dropped pre-Turing (gpu-stacks.md §1.2); below 5.0 no current CUDA runtime runs (gpu-stacks.md §7) |
| `nvidia.driver.*` | branch ≥ 580 | 525–579 (CUDA 12 only) | < 525 | gpu-stacks.md §6 |
| `amd.gfx.*` | target in the ROCm 10.2 matrix | not in the matrix, or unknown (unverified) | — | gpu-stacks.md §2.2. Otherwise Vulkan |
| `npu.*`, `tpu.*`, `lpu.*`, `dpu.*`, `other.*` | usable NPU | — (INFO) | — | Reported so the operator knows what is (not) used |
| `secureboot` | enabled and the out-of-tree modules already load | enabled while `nvidia` / `apex` are not loaded | — (INFO if disabled) | Unsigned DKMS modules are refused. Enroll a MOK key, or use signed or precompiled packages |
| `python` | ≥ 3.11 | — | older | |
| `systemd` | PID 1 is systemd | — | otherwise | Services are systemd units |
| `container.engine` | docker or podman | none, and vLLM is enabled or default | — (INFO otherwise) | The vLLM container install method needs an engine |
| `libc` | glibc | musl | — | CUDA, ROCm and vLLM are glibc-only |
| `mac` | — | — | — (INFO) | SELinux/AppArmor status |
| `virtualization` | — | — | — (INFO) | GPUs need passthrough or device injection |
| `port.N` | free on 127.0.0.1 | already in use | — (INFO if privileged) | `server.api_port`, the monitoring agent, and every enabled runtime port. Read-only bind test with `SO_REUSEADDR` |

## 4. Recommendations

The **runtime** is chosen with the table in `docs/research/runtimes.md` §18.1:

| Hardware | Recommended | Alternatives | llama.cpp backend |
|---|---|---|---|
| CPU only | llama.cpp | OVMS (Intel CPUs), Ollama | `cpu` |
| Single NVIDIA GPU, or < 40 GiB total VRAM | llama.cpp | vLLM (many users), Ollama | `cuda` (`vulkan` if compute capability < 7.5) |
| ≥ 2 NVIDIA GPUs or ≥ 40 GiB VRAM, with a container engine | vLLM | llama.cpp, SGLang | `cuda` |
| AMD Radeon / APU | llama.cpp | Ollama (ROCm) | `rocm` when the target is supported and `/dev/kfd` exists, else `vulkan` |
| AMD Instinct (gfx908/90a/942/950) | vLLM | SGLang, llama.cpp | `rocm` |
| Intel Arc / iGPU / NPU | OpenVINO Model Server | llama.cpp SYCL/Vulkan | `sycl` (discrete) / `vulkan` |
| musl (Alpine) | llama.cpp | — | `cpu` / `vulkan` |

OVMS is not managed by local-ai yet. On Intel hosts the managed path is llama.cpp
(SYCL/Vulkan), and the report says so.

The **model-size class** uses the approximate method of `docs/research/models.md` §5:

```
weights      = P × bpw / 8                       bpw: Q4_K_M ≈ 4.85, Q8_0 = 8.5
layers(P)    = max(16, round(12 × P_billion^0.45))    (1B→16, 8B→31, 70B→81)
kv_per_token = layers(P) × 2 × 8 × 128 × 2 bytes      (GQA, 8 KV heads, head_dim 128, FP16)
need(P)      = weights + kv_per_token × context(8192) × parallel(1)
GPU budget   = Σ VRAM(usable GPUs of the chosen vendor) × (1 − vram_safety_margin) − 1 GiB per GPU
CPU budget   = (RAM − max(2 GiB, 15 % RAM)) × (1 − vram_safety_margin) − 0.5 GiB
class        = largest P with need(P) ≤ budget        (bisection)
```

`vram_safety_margin` comes from `models.vram_safety_margin` (default 0.10). The 1 GiB per
GPU matches llama.cpp's default `--fit-target` margin. RAM is capped by the cgroup
`memory.max`.

The report also gives:

- **Partial offload class**: the same formula applied to the GPU budget plus the CPU
  budget. It is shown only when it is more than 20 % larger than the GPU-only class.
- **Context hint**: the largest power-of-two context (≤ 128k) for the reference model,
  min(8B, class), at Q4_K_M.
- **Concurrency hint**: the number of 8k-context KV slots that fit next to the reference
  model. It is capped at 4 on CPU (decoding is memory-bandwidth bound), 8 for llama.cpp on
  GPU, and 64 for vLLM.

### Limits (shown to the operator)

These numbers are **estimates, never guarantees**:

- The KV formula assumes a standard GQA transformer. MLA (DeepSeek, Kimi), sliding-window
  layers (gpt-oss, Gemma) and hybrid linear-attention or Mamba layers (Qwen3.5, Nemotron-H)
  need far less KV memory. Vision encoders need more.
- `Q4_K_M` is a mix of quantization types. The real GGUF file size is always the better
  number.
- vLLM pre-allocates most of the device (`gpu_memory_utilization`), so its real footprint
  differs by design.
- With CPU offload or mmap, a model that "fits" can still be too slow to use.
- Integrated GPUs, APUs and NPUs share system RAM. Their class is computed on RAM.

After the first model load, the runtime's own log (llama.cpp KV buffer sizes, vLLM "KV
cache" capacity) is the authoritative figure.

## 5. Extending

To support a new device family, add a subclass of `AcceleratorProbe` in
`hardware/accel.py` (or `gpu.py`):

1. Set `name` and `priority`.
2. Implement `claims(pci_device)` and `probe(data, devices)`. Implement `beyond_pci()` for
   devices that are not on PCI.
3. Decorate the class with `@register`.
4. Verify every id you hard-code against pci-ids, and add a comment with the source and
   the date.
5. Add a fake-tree scenario in `tests/unit/hardware/conftest.py`.
