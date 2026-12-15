# Performance tuning (`local-ai tune`)

`local-ai tune` starts from the hardware inventory (`local-ai system inventory`). It proposes
every host optimization that applies to the detected hardware, and it computes recommended
runtime parameters for the selected models. It never invents a speed-up figure. Each item
states which metric it affects and the documentation it relies on. Measure the result yourself
(see [Measuring the effect](#measuring-the-effect)).

```bash
local-ai tune plan                       # read-only report, grouped by category
local-ai -v tune plan --profile balanced # with plan lines, impact and reasons
local-ai tune plan --json                # machine-readable (proposals, skipped, excluded, profiles)
sudo local-ai tune apply                 # profile "safe" (default): low-risk items only
sudo local-ai tune apply --profile balanced --exclude cpu.numa-pin
sudo local-ai tune apply --include memory.memlock-llama
local-ai tune status                     # applied / not applied / drifted (exit 14 if drifted)
sudo local-ai tune revert                # remove local-ai tuning files, restore previous values
local-ai tune runtime-profile --runtime llama.cpp --model <catalog-id>
local-ai tune warmup                     # read model files once (page cache), read-only
```

`--inventory FILE` (the JSON output of `local-ai --json system inventory`) evaluates a saved
inventory instead of probing the host.

## How it works

1. **Facts.** `HostFacts.from_inventory_dict()` reads the inventory dictionary and accepts
   documents with missing keys. A read-only probe then adds live values: current sysctl values,
   cpufreq governors, the THP mode, the tuned profile, the `nvidia-persistenced` state, the
   PCIe link of each discrete GPU, NUMA CPU lists and the presence of a battery. A fact that
   cannot be read stays *unknown*, and the optimizations that need it are listed under
   "Not proposed on this host" with the reason.
2. **Evaluation (chain).** Every registered optimization is asked `applies_when(facts)`.
   Applicable ones become proposals that carry a plan and their current state. The current
   state shows whether the optimization is already applied, which keeps runs idempotent.
3. **Selection.** Each profile includes everything at or below one risk level:

   | Profile | Risk levels included |
   |---|---|
   | `safe` (default) | low |
   | `balanced` | low and medium |
   | `max` | low, medium and high |

   Adjust the selection with `--include` and `--exclude`. In an interactive terminal,
   `apply` shows a numbered checklist:

   | Input | Effect |
   |---|---|
   | numbers | toggle those items |
   | `a` | profile defaults |
   | `n` | select none |
   | Enter | apply the current selection |
   | `q` | abort |

   Advice items are never applied.
4. **Apply.** All changes run in one transaction (`ctx.transaction("tune")`), with an operation
   log in `/var/log/local-ai/tune-*.log`. If any step fails, or on SIGINT, the transaction rolls
   back. Each command is registered with its exact undo argv, and each file write keeps a
   backup. Items that are applied are recorded in `/var/lib/local-ai/tuning/applied.json`,
   together with the previous live values that `revert` restores.
5. **Verify.** After `apply`, each change is re-read from the live system. If a check fails,
   `apply` exits with code 8 (VERIFY).

### Persistence: only local-ai-owned files

Each optimization owns a delimited block (`# >>> local-ai tune: <id>` ... `# <<<`). Several
optimizations can share one file, and each can be reverted independently.

| File | Used by |
|---|---|
| `/etc/sysctl.d/90-local-ai.conf` | sysctl values (also applied live with `sysctl -w`; undo `sysctl -w key=<previous>`) |
| `/etc/systemd/system/local-ai-llama.service.d/90-tuning.conf` | resource and scheduling directives for the llama.cpp unit |
| `/etc/systemd/system/local-ai-cpu-performance.service` | oneshot unit that runs `cpupower frequency-set -g performance` |
| `/etc/udev/rules.d/90-local-ai-io.rules` | I/O scheduler rule (applied live with `udevadm trigger`) |
| tuned | `tuned-adm profile <name>`, only when tuned is installed. tuned stores its own state; no file is edited by local-ai |

Distribution-owned files (`/etc/fstab`, `/etc/sysctl.conf`, vendor units, GRUB) are never
edited. Tuning drop-ins only *add* resource and scheduling directives (`LimitMEMLOCK`,
`CPUAffinity`, `NUMAPolicy`, `NUMAMask`). They never relax the sandboxing of
[ai-security.md section 7.5](../research/ai-security.md).

## Optimizations

"Advice" items are reported with their exact inspection commands and are never applied.
Every source listed below was read on 2026-12-15.

### Actionable optimizations

| id | Category | When proposed | Expected impact (metric) | Risk | Reversibility | Persistence | Source |
|---|---|---|---|---|---|---|---|
| `memory.swappiness` | memory | swap present, current value above 10, not in a container | fewer swap-ins of model/KV pages under pressure (TTFT p95/p99, major faults) | low | `revert` restores the previous value | sysctl.d block + `sysctl -w` | kernel `admin-guide/sysctl/vm` (0-200, default 60); tuned `throughput-performance` / `accelerator-performance` set 10 |
| `memory.memlock-llama` | memory | llama.cpp enabled, systemd, RAM of at least 16 GiB, models not expected to fit fully in GPU memory | weights never paged out on CPU or partial-offload hosts (tail latency, reload time); locked RAM unavailable to others | medium | `revert` | unit drop-in `LimitMEMLOCK=infinity` | systemd.exec(5) `LimitMEMLOCK=`; llama.cpp README `-lm/--load-mode mlock\|mmap+mlock` |
| `cpu.numa-pin` | cpu | 2 or more NUMA nodes, llama.cpp enabled | local memory accesses for CPU inference; only one node's cores and RAM (tokens/s) | medium | `revert` | unit drop-in `CPUAffinity=<node0 cpus>`, `NUMAPolicy=bind`, `NUMAMask=0` | systemd.exec(5); llama.cpp `--numa numactl` |
| `cpu.tuned-profile` | cpu | tuned installed, bare metal, active profile known | performance governor and energy bias, lower idle-exit latency on GPU hosts (tokens/s on CPU, TTFT); more power | low (medium with a battery) | `revert` (`tuned-adm profile <previous>`) | tuned active profile (`accelerator-performance` with a GPU or NPU, otherwise `throughput-performance`) | tuned `profiles/*/tuned.conf` |
| `cpu.governor-performance` | cpu | no tuned, cpufreq exposed, `performance` available, `cpupower` installed | higher sustained clocks (tokens/s on CPU, prompt processing); more power and heat | low (medium with a battery) | `revert` (disables the unit, `cpupower frequency-set -g <previous>`) | `local-ai-cpu-performance.service` | kernel `pm/cpufreq` (performance governor); `pm/intel_pstate` (with HWP, performance forces EPP 0) |
| `gpu.nvidia-persistenced` | gpu | NVIDIA GPU, `nvidia-persistenced.service` installed | no driver re-initialization between clients (model load time, first request after idle) | low | `revert` disables it only if local-ai enabled it | distribution unit enabled | NVIDIA Driver Persistence: "NVIDIA encourages customers to shift to this daemon approach"; legacy `nvidia-smi -pm 1` "will be deprecated" |
| `storage.nvme-scheduler-none` | storage | an NVMe disk whose scheduler is not `none` | less per-I/O overhead while streaming model files (cold load time) | low | `revert` (rule removed, previous scheduler written back) | udev rule `ATTR{queue/scheduler}="none"` for NVMe disks | sysfs-block ABI `queue/scheduler`; kernel blk-mq docs (`none` = no reordering); udev(7) |

### Advice items

| id | Category | When shown | Advice | Source |
|---|---|---|---|---|
| `memory.thp-mode` | memory | THP mode readable | Keep `madvise` (or the distribution default). No runtime documents a THP requirement, and `always` may allocate 2 MiB for a touched byte. | kernel `admin-guide/mm/transhuge` |
| `memory.overcommit` | memory | `vm.overcommit_memory` ≠ 0 | Review the setting: mode 2 may refuse large model mappings. Never changed. | kernel sysctl/vm |
| `memory.swap-zram` | memory | RAM below 16 GiB or no swap | Use a small swap or zram for the OS. Size models to RAM/VRAM. | operational |
| `model.low-ram` | model | RAM below 16 GiB, no discrete GPU | Use small models with 4-bit quantization (see `runtime-profile`). | models.md §5 |
| `limits.nofile` | os-kernel | llama.cpp unit managed | Keep `LimitNOFILE=8192`. It is a DoS limit, and raising it would weaken §7.5. | ai-security.md §7.5 |
| `cpu.irqbalance` | cpu | 2 or more NUMA nodes | Keep irqbalance running. | operational |
| `cpu.smt` | cpu | SMT detected | Leave SMT on. Threads are set to physical cores. | llama.cpp `-t` |
| `cpu.numa-runtime` | cpu | 2 or more NUMA nodes | The profile adds `--numa distribute`, or `numactl` when pinned. | llama.cpp `--numa` |
| `gpu.power-limit` | gpu | NVIDIA GPU | Inspect only: `nvidia-smi -q -d POWER,CLOCK` (high risk if changed). | NVIDIA |
| `gpu.ecc-mig-mps` | gpu | datacenter NVIDIA GPU | Check ECC state. Keep MIG off for single large models. | gpu-stacks.md §1.4 |
| `gpu.pcie-link` | gpu | discrete GPU link below its maximum width or speed | Re-check under load (idle downtraining is normal). Check the slot or riser. | gpu-stacks.md §5 |
| `gpu.amd-power-profile` | gpu | discrete AMD GPU | Inspect with `amd-smi`. The effect on LLM inference is unverified. | gpu-stacks.md §2.4 |
| `storage.model-store` | storage | model store on rotational or network storage, or on non-NVMe while NVMe exists | Move the store to local NVMe. | operational |
| `storage.noatime` | storage | model store mount lacks `noatime` | Optional and manual. fstab is never edited. | mount(8) |
| `storage.readahead` | storage | no tuned | Change `read_ahead_kb` only if load time measurably improves. | sysfs-block ABI |
| `storage.page-cache-warmup` | storage | RAM of at least 16 GiB | Run `local-ai tune warmup` after boot. | operational |
| `network.listen-backlog` | network | API front exposed on the LAN (`server.allow_lan`) | `somaxconn` defaults to 4096 since Linux 5.4. No change unless it was lowered. | kernel `networking/ip-sysctl` |

## Deliberately excluded optimizations

These are not in the registry at all. No profile, including `max`, can select them. A strategy
flagged `weakens_security` is refused at registration (unit-tested).

| id | What | Why excluded |
|---|---|---|
| `kernel.mitigations-off` | `mitigations=off` or disabling CPU vulnerability mitigations | Re-opens Spectre/Meltdown-class side channels. The host processes untrusted prompts and stores API tokens. |
| `security.selinux-apparmor-off` | Disable SELinux/AppArmor, or set it to permissive | Removes mandatory access control around runtimes that parse untrusted model files. |
| `systemd.relax-hardening` | Remove `ProtectSystem`, `SystemCallFilter`, `DevicePolicy` or other sandboxing | Tuning drop-ins only add resource directives (§7.5). |
| `runtime.run-as-root` | Run runtimes as root, for example to lock memory | `LimitMEMLOCK` is raised for the service account instead. |
| `kernel.iommu-off` | Disable the IOMMU | Removes DMA isolation. |
| `network.expose-runtime` | Bind runtimes on all interfaces | Decision D-02: runtimes are loopback-only behind the API front. |
| `kernel.perf-paranoid` | Lower `perf_event_paranoid` or `kptr_restrict` | Widens kernel information exposure. |

### Not implemented: unverified

| id | Reason |
|---|---|
| `memory.hugepages-explicit` | No supported runtime documents using hugetlbfs pages (`vm.nr_hugepages`). |
| `memory.max-map-count` | No supported runtime documents a requirement. The kernel default is 65530. |
| `gpu.intel-level-zero-env` | No Level Zero or SYCL variable is documented by the runtimes for performance. |
| `gpu.rocm-hsa-env` | No `HSA_*` variable is documented by the runtimes for performance. |
| `gpu.nvidia-clocks-power` | Hardware-specific and can exceed thermal or PSU margins, so it stays advice only. |
| `cpu.epp-direct` | Redundant. With intel_pstate and HWP, the performance policy forces EPP 0. |

## Runtime parameters (`local-ai tune runtime-profile`)

`recommend_runtime_profile(facts, settings, selected_models)` returns one `RuntimeProfile` per
runtime: `args`, `env`, `notes`, `per_model` (preset values per model), `settings_overrides`
and the per-model plans. The runtimes module consumes it with `Runtime.apply_profile()`, which
re-validates every flag and variable. **Every number is an estimate**
([models.md §5.7](../research/models.md) limits apply).

### Memory budget (estimate)

```
GPU budget = Σ_discrete GPUs [ VRAM × (1 − models.vram_safety_margin) − 1.5 GiB ]
RAM budget = RAM_effective × (1 − margin) − 4 GiB OS reserve (− 1 GiB compute buffers if no GPU)
need(model) = weights(quant) + KV(context × slots, kv_type)
weights     = Σ GGUF file sizes for the quant (exact)  or  P × bpw / 8
KV          = 2 × n_kv_heads × d_head × s_kv × slots × [L_full × T + L_sliding × min(T, W)]
KV (MLA)    = L × (kv_lora_rank + qk_rope_head_dim) × T × slots × s_kv
```

- `bpw` values: Q8_0 8.5, Q6_K 6.5625, Q5_K_M 5.8 and Q4_K_M 5.0 (upper end of each mix),
  plus F16/BF16 16 and FP8 8.25.
- `s_kv` values: 2 for f16, 34/32 for q8_0 and 1 for fp8.
- The GPU overhead (CUDA context and libraries, plus compute buffers) and the OS reserve are
  rules of thumb from models.md §5.6 (estimates, low confidence).

### GGUF runtimes: llama.cpp and Ollama

- **Target context per slot:** `models.selected[].context_length`, otherwise
  min(the model's maximum, `clients.max_context_tokens`).
- **Choice order:**
  1. Quantization from best quality: Q8_0 → Q6_K → Q5_K_M → Q4_K_M (only the quantizations
     present in the repository; a requested quantization wins).
  2. KV type: f16, then q8_0.
  3. Slots: 4 → 1 on GPU, 1 on CPU.
- **If nothing fits:** the context is halved, with Q4_K_M and a q8_0 KV cache, down to 4096
  tokens.
- **Partial offload:** if the model fits in VRAM+RAM, the result is `gpu+cpu`.
  `-ngl ≈ L × (VRAM budget − KV) / weights` is reported as an estimate; `--fit` adjusts the
  real value.
- **Otherwise:** `no-fit`, with alternatives: a smaller variant, a more aggressive
  quantization, a shorter context, or more memory.
- F16 is used only when requested. Token generation reads every weight for every token, so
  F16 moves twice the bytes of Q8_0.

**llama.cpp** (`tools/server/README.md`):

| Argument or preset value | Rule |
|---|---|
| `--threads N --threads-batch N` | N = physical cores, or the cores of the pinned node when `cpu.numa-pin` is applied |
| `--numa distribute` / `--numa numactl` | on multi-node hosts (`numactl` when pinned) |
| `--models-memory-margin MiB` | margin × smallest GPU memory |
| `--load-mode mmap+mlock` | when `memory.memlock-llama` is applied, the model runs on CPU or partially offloaded, and weights × 1.25 fit in the RAM budget |
| Per-model preset: `ctx-size` | context per slot × slots (llama.cpp shares the context between slots) |
| Per-model preset: `parallel` | number of slots |
| Per-model preset: `cache-type-k/v = q8_0` + `flash-attn = on` | when the f16 KV cache does not fit |
| Per-model preset: `n-gpu-layers = all` | when the model fits fully in VRAM |
| `runtimes.llama_cpp.models_max` | how many selected models fit at the same time (smallest first) |

Batch and ubatch sizes stay at the defaults (2048/512). `--no-mmap` and `--load-mode none` are
not recommended by default.

**Ollama** (`envconfig/config.go`, FAQ):

| Variable | Rule |
|---|---|
| `OLLAMA_FLASH_ATTENTION=1` + `OLLAMA_KV_CACHE_TYPE=q8_0` | when a model needs a quantized KV cache. The FAQ says KV quantization requires Flash Attention and applies to all models. |
| `OLLAMA_NUM_PARALLEL` | the smallest number of slots across the selected models |
| `OLLAMA_CONTEXT_LENGTH` | the smallest context per slot across the selected models |
| `OLLAMA_MAX_LOADED_MODELS` | how many models fit, capped by `runtimes.ollama.max_loaded_models` |
| `OLLAMA_KEEP_ALIVE` | the configured value |

### vLLM (NVIDIA or AMD discrete GPUs only)

| Argument | Rule |
|---|---|
| `--tensor-parallel-size` | the largest power of 2 that is at most the number of identical GPUs and divides `num_attention_heads`. vLLM docs: "set tensor_parallel_size=4 when using a node with 4 GPUs". |
| `--gpu-memory-utilization` | 1 − `models.vram_safety_margin`, clamped to 0.50–0.95 |
| Quantization | When BF16 weights exceed 80 % of the pool (estimate), the choice follows the vLLM hardware table (see below). NVFP4 is not recommended automatically because it is absent from the table. |
| `--max-model-len` | min(target context, KV tokens rounded down to 1024). KV tokens = (pool − weights) / KV bytes per token. Below 4096 the model is reported as `no-fit`. |
| `--kv-cache-dtype fp8_e4m3` | when the KV cache is the constraint and the GPU is compute capability 8.9 or newer, or AMD. FP8 KV is supported on CUDA 11.8+ and ROCm. Uncalibrated scales are 1.0, which can cost accuracy. |
| `--max-num-seqs` | KV tokens / min(max_model_len, 8192), clamped to 1–256 (heuristic) |
| `--enable-prefix-caching` | always |
| `CUDA_DEVICE_ORDER=PCI_BUS_ID` | NVIDIA. Device indices then follow the PCI order used by `nvidia-smi` (CUDA Programming Guide, environment variables). |

The pool is the per-GPU memory × utilization × TP, minus 1.5 GiB of overhead for each GPU.

Quantization choice from the vLLM hardware table:

| GPU | Recommendation |
|---|---|
| Compute capability 8.9 or newer, or AMD | online `--quantization fp8` (FP8 W8A8) |
| Turing and Ampere (7.5–8.x) | a pre-quantized AWQ checkpoint |
| Volta (7.0) | a pre-quantized GPTQ checkpoint |

## Measuring the effect

Benchmark before and after `apply`, using the same model, prompt and context:

1. Run `local-ai monitoring probe`, which reports TTFT and tokens/s, on the unchanged host.
2. Run `sudo local-ai tune apply`, then restart the runtimes if `apply` did not.
3. Run `local-ai monitoring probe` again. Compare TTFT p50/p95, generation tokens/s, prompt
   tokens/s and model load time.
4. Use the runtime metrics to confirm that the KV sizing holds:
   - vLLM: `vllm:time_to_first_token_seconds`, `vllm:kv_cache_usage_perc`
   - llama.cpp: `llamacpp:predicted_tokens_seconds`, `llamacpp:requests_deferred`
5. If an item does not help on your workload, run `sudo local-ai tune revert --ids <id>`.

## Limits

- Sizes are estimates (models.md §5.7). Runtimes allocate memory their own way: vLLM
  pre-allocates, llama.cpp `--fit` adjusts unset parameters. Calibrate with the runtime's
  logged KV capacity after the first load.
- Unknown model geometry (gated `config.json`, uncatalogued models) gives a `fit: unknown`
  plan: nothing is guessed.
- Inside containers and virtual machines, host-level items (sysctl, governor, I/O scheduler)
  are not proposed. They belong to the container host or the hypervisor.
- `cpu.numa-pin` binds the runtime to node 0. Models larger than that node's RAM fall back to
  remote memory or fail; use `--numa distribute` instead (the default).
- Persistence of the CPU governor and the NVMe scheduler depends on systemd and udev. On hosts
  without systemd these items are not proposed.
