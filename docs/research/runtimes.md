# AI Inference Runtimes: Research and Audit

**Project:** local-ai-infra (install, run, monitor and secure a local AI inference server on GNU/Linux)
**Phase:** 1 (research and audit of existing tools)
**Status as of:** 2026-12-15
**Audience:** senior engineers (platform, SRE, security)

> **Method.** Every evolving fact (version, date, license, endpoint, metric name, maintenance status) was
> checked on **2026-12-15** against a primary source: the project's GitHub repository (README, LICENSE,
> source files on the default branch or on the release tag), the GitHub release page or releases Atom feed,
> or official documentation. API endpoints were verified by reading the route-registration code, not just
> marketing text, whenever possible. Confidence tags: **[H]** high (read directly in source code, LICENSE,
> release page or official docs); **[M]** medium (official source read partially or indirectly, or
> inferred from release notes or from the default branch without checking the release tag); **[L]** low
> (secondary/community source, or from general knowledge not re-verified today). Anything not checked is
> marked **unverified**. Numbered references `[n]` point to the "Sources" section. Unless stated otherwise,
> "accessed" for every source is 2026-12-15.
>
> **No benchmarks are reproduced in this document.** Where a project's own README makes performance claims,
> they are mentioned only as vendor claims, never as measurements.
>
> **Tooling note.** The `gh` CLI was not installed on the research host; repository metadata
> (`license.spdx_id`, `archived`, `pushed_at`) came from the unauthenticated GitHub REST API until its rate
> limit was hit, then from `releases.atom` / `commits/<branch>.atom` feeds, `git ls-remote --tags`, and raw
> LICENSE files. The method is recorded per fact.

---

## Table of contents

1. [Executive summary](#1-executive-summary)
2. [Evaluation criteria and what matters for local-ai-infra](#2-evaluation-criteria)
3. [Ollama](#3-ollama)
4. [llama.cpp (llama-server)](#4-llamacpp-llama-server)
5. [vLLM](#5-vllm)
6. [SGLang](#6-sglang)
7. [Hugging Face TGI](#7-hugging-face-text-generation-inference-tgi)
8. [TensorRT-LLM (trtllm-serve)](#8-tensorrt-llm-trtllm-serve)
9. [LocalAI](#9-localai)
10. [MLX / mlx-lm](#10-mlx--mlx-lm)
11. [ExLlamaV2, ExLlamaV3 and TabbyAPI](#11-exllamav2-exllamav3-and-tabbyapi)
12. [MLC-LLM](#12-mlc-llm)
13. [OpenVINO and OpenVINO Model Server (OVMS)](#13-openvino-and-openvino-model-server-ovms)
14. [Other runtimes and orchestration layers (short)](#14-other-runtimes-and-orchestration-layers)
15. [Comparison table](#15-comparison-table)
16. [Anthropic Messages API support: verified matrix](#16-anthropic-messages-api-support-verified-matrix)
17. [Metrics endpoints: verified matrix](#17-metrics-endpoints-verified-matrix)
18. [Recommendations](#18-recommendations)
19. [Open questions](#19-open-questions)
20. [Sources](#20-sources)

---

## 1. Executive summary

- **Anthropic Messages API (`POST /v1/messages`) is now common.** It is implemented in the route code of
  **Ollama** (since v0.14.0), **llama.cpp llama-server**, **vLLM**, **SGLang**, **TensorRT-LLM trtllm-serve**,
  **LMDeploy** and **LocalAI** [H]. `POST /v1/messages/count_tokens` exists in llama.cpp, vLLM, SGLang,
  TensorRT-LLM and LMDeploy, but **not in Ollama** (documented as unsupported) [H]. TensorRT-LLM on `main` also
  registers the Message **Batches** API (`/v1/messages/batches*`) [H]. **No Anthropic endpoint** was found in
  TabbyAPI (ExLlamaV3), mlx-lm server, MLC-LLM, or OpenVINO Model Server [H for the code checked; see §16].
- **Maintenance-status surprises.** **Hugging Face TGI is archived on GitHub** (`archived: true`, last push
  2026-03-21, last release v3.3.7 on 2025-12-19) after being put in maintenance mode; HF itself recommends
  vLLM, SGLang, llama.cpp or MLX [H]. **ExLlamaV2 is archived "for now"** per its README (the GitHub flag is not
  set) and superseded by **ExLlamaV3** + **TabbyAPI** [H]. **llama.cpp shipped v1.0.0** (2026-11-13) and now
  has semver releases (v1.1.1 on 2026-12-04) next to its rolling `bNNNNN` builds [H]. **SGLang reached v1.0.0**
  (2026-12-04) [H]. **MLC-LLM** is still committed to but releases are sparse (last tagged release v0.20.0,
  2026-07-07) [M].
- **Metrics.** Native Prometheus `/metrics` with TTFT / inter-token latency / KV-cache usage / queue depth exists
  in **vLLM** (`vllm:*`), **SGLang** (`sglang:*`, needs `--enable-metrics`), **OVMS** (`ovms_llm_*`, needs
  `--metrics_enable` + `--rest_port`) and **llama-server** (`llamacpp:*`, needs `--metrics`; throughput and
  queue counters, no TTFT histogram) [H]. **Ollama exposes no `/metrics` endpoint** (verified in its router) [H];
  per-request timings only come back in API responses. TensorRT-LLM serves JSON iteration stats on `/metrics`
  and Prometheus on `/prometheus/metrics` [H]. TabbyAPI has an opt-in Prometheus `/metrics` [H].
- **First integration targets for local-ai-infra:** **llama.cpp llama-server** (portable baseline: CPU, CUDA,
  ROCm, Vulkan, SYCL, Metal; router mode; Prometheus; Anthropic + OpenAI APIs; MIT), then **vLLM** (NVIDIA/AMD
  production throughput, richest metrics, Apache-2.0), with **Ollama** as a supported-but-unmonitored
  compatibility target because of its install base. See §18.

---

## 2. Evaluation criteria

What local-ai-infra needs from a runtime, in priority order:

1. **Runs headless on GNU/Linux as a service** (systemd or container), binds to a configurable address, can be
   put behind a reverse proxy with authentication.
2. **Hardware coverage** across the hardware our users actually have: x86-64 CPU (AVX2 baseline, AVX-512/AMX
   when present), NVIDIA (CUDA), AMD (ROCm/HIP or Vulkan), Intel (SYCL/oneAPI, OpenVINO, Vulkan), and ARM64.
3. **Stable, documented HTTP APIs**: OpenAI Chat Completions at minimum; Anthropic Messages is a strong plus
   because agent tools (Claude Code and others) can then point at the local server directly.
4. **Observability**: Prometheus-format `/metrics` with request latency (TTFT, inter-token latency), queue
   depth and KV-cache utilization, plus a health/readiness endpoint.
5. **Model lifecycle control**: load/unload, multi-model, memory limits, eviction policy.
6. **License** compatible with redistribution in an open-source tool (we orchestrate; we do not vendor).
7. **Project health**: release cadence, recent commits, governance.

---

## 3. Ollama

| Field | Value | Conf. |
|---|---|---|
| Repository | `ollama/ollama` [1] | H |
| License (SPDX) | MIT (GitHub API `license.spdx_id`) [1] | H |
| Latest stable release | **v0.40.22**, 2026-12-05 (pre-release v0.40.23-rc0 on 2026-12-14) [2] | H |
| Last commit activity | 2026-12-15 (`pushed_at`) [1] | H |
| Status | Active | H |
| Main language | Go (GitHub API) [1] | H |

**Purpose.** Developer-friendly local LLM server with a model registry (`ollama pull`), Modelfiles, a CLI and a
desktop app. Optimized for single-user/single-host use with automatic model scheduling.

**Architecture.** A Go HTTP server (gin router) that schedules models onto devices and runs inference in runner
processes [M]. The Go code embeds ggml-based inference (Ollama's own engine plus llama.cpp-derived code) [L];
on Apple Silicon there is also an MLX path (the FAQ refers to "MLX on Metal" defaults and the
`OLLAMA_KV_CACHE_*` MLX disk-cache variables) [H, 4]. The scheduler uses VRAM reported by the GPU libraries
to place models and spread them across GPUs (`OLLAMA_SCHED_SPREAD`) [H, 5].

**Batching and KV cache.** Parallelism is per-model via `OLLAMA_NUM_PARALLEL` (0 means backend default: 1 on
most backends, a memory-based default on MLX/Metal) [H, 4]. KV cache quantization is set with
`OLLAMA_KV_CACHE_TYPE` (default `f16`) [H, 4]. Flash Attention is automatic when supported, forced by
`OLLAMA_FLASH_ATTENTION` [H, 4]. On the MLX path, conversation KV state can be paged to disk
(`OLLAMA_KV_CACHE_DISK_SIZE`, default 10% of the filesystem; `OLLAMA_KV_CACHE_DISK_TTL`, default 24h;
`OLLAMA_KV_CACHE_POLICY` = `balanced|lean|warm`) [H, 4][H, 5].

**Load/unload.** `keep_alive` per request on `/api/generate` and `/api/chat` (duration, `-1` = forever,
`0` = unload now) overrides `OLLAMA_KEEP_ALIVE` (default `5m`) [H, 4]. `OLLAMA_MAX_LOADED_MODELS` (default
3 × number of GPUs, or 3 on CPU) and `OLLAMA_MAX_QUEUE` (default 512; excess returns HTTP 503)
[H, 4]. `OLLAMA_LOAD_TIMEOUT` default `5m` [H, 5]. `GET /api/ps` lists loaded models [H, 3].

**Hardware.** NVIDIA compute capability 5.0+ with driver 550+ (5.0–6.2 needs 570+); AMD via ROCm v7 on Linux
(Radeon RX 6800 and newer, Radeon PRO, Ryzen AI Max/HX iGPUs, Instinct MI100–MI350X); Vulkan for additional
AMD/Intel GPUs (enabled by default when the backend is installed); Metal on Apple [H, 6]. CPU instruction-set
variants: unverified today (historically AVX/AVX2/AVX-512 runner variants) [L].

**Quantization formats.** GGUF (all ggml quant types incl. k-quants) and import of safetensors; Ollama does
**not** quantize GGUF on import ("prepare and quantize them first with ... `llama-quantize`") [H, 7]. Support for
other formats on the MLX path: unverified.

**APIs (verified in `server/routes.go`) [H, 3]:**
- Native: `/api/generate`, `/api/chat`, `/api/embed`, `/api/embeddings`, `/api/tags`, `/api/show`,
  `/api/pull`, `/api/push`, `/api/create`, `/api/copy`, `/api/delete`, `/api/ps`, `/api/version`,
  `/api/status`, plus cloud-account and experimental web-search routes.
- OpenAI-compatible: `/v1/chat/completions`, `/v1/completions`, `/v1/embeddings`, `/v1/models`,
  `/v1/models/:model`, `/v1/responses`, `/v1/responses/compact`, `/v1/audio/transcriptions`,
  `/v1/audio/translations`, `/v1/audio/speech`.
- **Anthropic: `POST /v1/messages`** — present in v0.14.0's `routes.go` and absent in v0.13.5 [H, 3]; Ollama's
  blog announces v0.14.0 as the first compatible release [H, 8]. Docs: only `/v1/messages`;
  **`/v1/messages/count_tokens` and Batches not supported**; supports streaming, system prompts, tools,
  thinking (`budget_tokens` accepted but not enforced), base64 images; **not** `tool_choice`, `metadata`,
  `cache_control`, citations, PDF `document` blocks, or streamed `error` events [H, 9].

**Metrics.** **No Prometheus `/metrics` route exists** in `server/routes.go` [H, 3]. Timing fields
(`total_duration`, `eval_count`, etc.) are returned per response [M]. Monitoring requires an external exporter
or a proxy.

**Security-relevant defaults.** Binds `127.0.0.1:11434` by default (`OLLAMA_HOST`); CORS allow-list via
`OLLAMA_ORIGINS`; `OLLAMA_NO_CLOUD=1` disables cloud features (remote inference, web search) [H, 4][H, 5].
There is an `OLLAMA_AUTH` boolean in `envconfig` [H, 5]; its semantics were not verified — **unverified**. Treat
the API as unauthenticated and put it behind a proxy.

**Known limits.** Single-host design; no Prometheus metrics; default `OLLAMA_NUM_PARALLEL=1` on non-MLX
backends limits concurrency; growing set of cloud features enabled by default. A community issue reports
Claude Code hanging against Ollama 0.21's `/v1/messages` [L, 10].

**Relevance.** Very high install base; must be supported as a target (detect, configure, proxy, monitor via
exporter). Not ideal as the reference runtime for monitoring.

---

## 4. llama.cpp (llama-server)

| Field | Value | Conf. |
|---|---|---|
| Repository | `ggml-org/llama.cpp` [11] | H |
| License (SPDX) | MIT [11] | H |
| Latest stable (semver) release | **v1.1.1**, 2026-12-04 (marked "Latest"); v1.1.0 2026-11-26; v1.0.0 2026-11-13 [12][13] | H |
| Rolling builds | `bNNNNN` pre-release tags several times per day; latest seen **b13327**, 2026-12-15 [2] | H |
| Last commit activity | 2026-12-15 [11] | H |
| Status | Very active | H |
| Languages | C/C++ (ggml), CUDA/HIP/Metal/Vulkan/SYCL shaders and kernels [11] | H |

**Purpose.** Reference GGUF inference engine; `llama-server` (also invoked as `llama serve`) is a C/C++ HTTP
server based on cpp-httplib and nlohmann::json [H, 14].

**Architecture.** Slot-based server: `-np` parallel slots (default `-1` = auto), **continuous batching enabled
by default**, unified KV cache option `--kv-unified`, prompt cache in host RAM (`--cache-ram`, default 8192
MiB), KV-shift reuse (`--cache-reuse`), per-slot checkpoints, slot save/restore to disk [H, 14]. Speculative
decoding supported [H, 14]. Note: llama.cpp's KV cache is not a vLLM-style paged block allocator; it is a
ring/cell-based cache per context (detail: [M]).

**Router / multi-model mode.** Start `llama-server` **without a model** to get a router that spawns one child
`llama-server` per model and forwards requests based on the `"model"` field (POST) or `?model=` (GET) [H, 14].
Flags: `--models-dir`, `--models-preset` (INI), `--models-max N` (default 4, LRU), `--models-memory-margin N`
(MiB to keep free per device; LRU unload until the new model fits; a busy model is never unloaded),
`--models-autoload` / `--no-models-autoload`, per-request `?autoload=` [H, 14]. Endpoints: `GET /models`,
`POST /models/load`, `POST /models/unload`, `GET /models/sse` (events), `POST /models` (download),
`DELETE /models` [H, 14]. The router itself never touches the GPU [H, 14].

**Hardware / backends** (from `docs/build.md` section list) [H, 15]: CPU (x86 with AVX/AVX2/AVX-512/AMX
variants, ARM NEON, KleidiAI, IBM Z, RISC-V — ISA detail [M]), BLAS (OpenBLAS, BLIS, oneMKL, AOCL), Metal,
SYCL (Intel), CUDA, MUSA (Moore Threads), HIP (AMD ROCm), Vulkan, CANN (Ascend), ZenDNN, OpenCL (Adreno),
WebGPU, WASI, **OpenVINO**, Hexagon.

**Quantization.** GGUF only: legacy `Q4_0/Q8_0`, k-quants (`Q2_K`…`Q6_K`), i-quants (`IQ1`…`IQ4`), F16/BF16,
MXFP4 [M]. KV cache types via `-ctk/-ctv` [M].

**APIs (README, verified) [H, 14]:**
- Native: `/completion`, `/tokenize`, `/detokenize`, `/apply-template`, `/embedding`, `/reranking`, `/infill`,
  `/props` (GET; POST only with `--props`), `/slots` (disable with `--no-slots`), `/lora-adapters`, `/health`
  (also `/v1/health`; 503 while loading).
- OpenAI-compatible: `/v1/models`, `/v1/completions`, `/v1/chat/completions`, `/v1/responses`,
  `/v1/embeddings`, `/v1/audio/speech`, WebSocket `/v1/realtime` (transcription), token counting
  `/v1/responses/input_tokens` and `/v1/chat/completions/input_tokens`.
- **Anthropic: `POST /v1/messages`** (SSE streaming; tool use requires `--jinja`; `extra_params` for
  llama.cpp-specific sampling) and **`POST /v1/messages/count_tokens`** [H, 14]. The README explicitly says "no
  strong claims of compatibility with the Anthropic API spec are made". Announced by ggml-org on 2026-01-19 with
  streaming, tools, vision (base64 or URL), extended thinking [H, 16].

**Metrics.** `GET /metrics` only with `--metrics`; in router mode `?model=` is required (400 otherwise) [H, 14].
Metrics: `llamacpp:prompt_tokens_total`, `llamacpp:prompt_seconds_total`, `llamacpp:prompt_tokens_seconds`,
`llamacpp:tokens_predicted_total`, `llamacpp:tokens_predicted_seconds_total`,
`llamacpp:predicted_tokens_seconds`, `llamacpp:requests_processing`, `llamacpp:requests_deferred` (queue),
`llamacpp:n_tokens_max`, `llamacpp:n_decode_total`, `llamacpp:n_busy_slots_per_decode`, and
`llamacpp:spec_decode_*` [H, 14]. **No TTFT/ITL histograms and no KV-usage gauge**; slot state is in `/slots`
(JSON).

**Security.** API key via `--api-key` [M]; `/health` is public by design [H, 14]; `/props` writes and `/slots`
can be disabled. The `/tools` route is internal to the bundled chat UI and "subject to change" [H, 14].

**Known limits.** Throughput under high concurrency below vLLM/SGLang (vendor-neutral statement; no benchmark
cited); GGUF-only; router mode is recent and evolving.

**Relevance.** Best single portable runtime for our baseline: one binary, every GPU vendor, CPU fallback, MIT.

---

## 5. vLLM

| Field | Value | Conf. |
|---|---|---|
| Repository | `vllm-project/vllm` [17] | H |
| License (SPDX) | Apache-2.0 [17] | H |
| Latest release | **v0.35.0**, 2026-12-08 (v0.34.0, 2026-11-16) [2] | H |
| Last commit activity | 2026-12-15 [17] | H |
| Status | Very active (PyTorch Foundation project [L]) | H / L |
| Languages | Python, C++/CUDA, Triton kernels [17] | H |

**Purpose.** High-throughput, multi-user serving engine for datacenter and workstation GPUs.

**Architecture.** **PagedAttention** KV-cache management, **continuous batching**, **chunked prefill**,
**prefix caching**, CUDA/HIP graphs, torch.compile, speculative decoding (n-gram, suffix, EAGLE, DFlash),
disaggregated prefill/decode/encode; tensor, pipeline, data, expert and context parallelism; multi-LoRA [H, 18].
KV offload connectors to CPU/disk (`SimpleCPUOffloadConnector`), NIXL, HiSparse [H, 19].

**Hardware.** NVIDIA GPUs, AMD GPUs, Intel GPUs, x86/ARM/PowerPC CPUs; plugins for Google TPU, Intel Gaudi, IBM
Spyre, Huawei Ascend, Apple Silicon and others [H, 18]. x86 CPU: `avx512f` recommended, `avx2` "limited
features"; prebuilt AVX512/AVX2 CPU wheels since 0.17.0 [H, 20].

**Quantization.** FP8, MXFP8/MXFP4, NVFP4, INT8, INT4, GPTQ/AWQ, GGUF, compressed-tensors, ModelOpt, TorchAO and
more [H, 18]. bitsandbytes: listed in the quantization docs historically [M].

**Load/unload.** One base model per `vllm serve` process (plus LoRA adapters) [M]. Multi-model requires
multiple processes and a router. Model hot-swap: not a supported first-class feature [M].

**APIs.** OpenAI-compatible server (`/v1/chat/completions`, `/v1/completions`, `/v1/embeddings`,
`/v1/models`, `/v1/responses`, …) [M], **"plus Anthropic Messages API and gRPC support"** [H, 18].
Route code: `vllm/entrypoints/anthropic/api_router.py` registers **`/v1/messages`** and
**`/v1/messages/count_tokens`**, present at tag v0.35.0 [H, 21]. Docs show the Anthropic serving module since at
least v0.11.1 [M, 22].

**Metrics.** Prometheus `/metrics` on the API server [H, 19]. Relevant names: `vllm:time_to_first_token_seconds`,
`vllm:inter_token_latency_seconds`, `vllm:request_time_per_output_token_seconds`,
`vllm:e2e_request_latency_seconds`, `vllm:request_queue_time_seconds`, `vllm:request_prefill_time_seconds`,
`vllm:request_decode_time_seconds`, `vllm:iteration_tokens_total`, `vllm:kv_cache_usage_perc`,
`vllm:num_requests_running`, `vllm:prefix_cache_hits`/`_queries`, `vllm:request_num_preemptions`, KV block
residency histograms with `--kv-cache-metrics` [H, 19][M, 23 for `kv_cache_usage_perc`/`num_requests_running`
from the design doc]. `vllm:num_requests_waiting` (queue depth): long-standing but **not re-verified today** [M].
Deprecation policy: metrics hidden in X.Y+1, removed in X.Y+2 (`--show-hidden-metrics-for-version`) [H, 19].

**Known limits.** Heavy Python/PyTorch dependency stack, large container images, GPU memory pre-allocation
(`--gpu-memory-utilization`) makes co-tenancy with other GPU processes awkward [M]; single-model-per-process.

**Relevance.** Reference "production" runtime for NVIDIA/AMD hosts and multi-user loads; best metrics.

---

## 6. SGLang

| Field | Value | Conf. |
|---|---|---|
| Repository | `sgl-project/sglang` [24] | H |
| License (SPDX) | Apache-2.0 [24] | H |
| Latest release | **v1.0.0**, 2026-12-04 (v0.5.23, 2026-11-02) [2] | H |
| Last commit activity | 2026-12-15 [24] | H |
| Status | Very active | H |
| Languages | Python, CUDA/C++ (`sgl-kernel`), Rust (router) [M] |

**Purpose.** High-performance serving for LLMs, VLMs and diffusion models, "optimized for agentic workloads,
large-scale serving, and RL rollouts" [H, 25].

**Architecture.** **RadixAttention** (radix-tree prefix cache, configurable eviction policy — `RADIX_EVICTION_
POLICY_CHOICES` in server args) [H, 26], continuous batching, overlap scheduler [M], hierarchical KV cache
("HiCache" with storage backends, exposed via `/hicache/*` routes) [H, 26], disaggregated prefill/decode
(`/pd_role_switch`) [H, 26].

**Hardware.** NVIDIA (B200…RTX 30/40/50, DGX Spark, Jetson Orin), AMD Instinct MI300X/MI325X/MI350X/MI355X,
Google TPU, Intel Arc GPUs and Xeon CPUs, Apple Silicon via Metal/MLX, Huawei Ascend, Moore Threads [H, 25].
Note: AMD support is listed for **Instinct only**, not consumer Radeon [H, 25].

**Quantization.** Offline: `awq`, `awq_marlin`, `gptq`, `gptq_marlin`, `gguf`, `compressed-tensors`, `quark`,
`auto-round`, `w8a8_int8`, `w8a8_fp8`, `modelopt_fp8`, `modelopt_fp4`, `mxfp4`, `mxfp8`, `bitsandbytes`, etc.;
online: `fp8`, `mxfp8`, `nvfp4_online`, … [H, 27]. GGUF works on NVIDIA and Ascend, **not on AMD** [H, 27].

**APIs (verified in `http_server.py`) [H, 26]:** OpenAI `/v1/completions`, `/v1/chat/completions`,
`/v1/embeddings`, `/v1/models`, `/v1/responses` (+ get/cancel), `/v1/audio/transcriptions`, `/v1/score`,
`/v1/classify`, `/v1/tokenize`; **Ollama-compatible** `/api/chat`, `/api/generate`, `/api/tags`; **Anthropic
`POST /v1/messages` and `POST /v1/messages/count_tokens`** with Anthropic-style error envelopes, present at tag
v1.0.0 [H, 26]. Native: `/generate`, `/health`, `/health_generate`, `/ready`, `/server_info`, `/flush_cache`,
LoRA load/unload, weight update routes.

**Metrics.** Prometheus `/metrics` with **`--enable-metrics`** [H, 28]. Names (from
`metrics_collector.py`): `sglang:time_to_first_token_seconds`, `sglang:inter_token_latency_seconds`,
`sglang:e2e_request_latency_seconds`, `sglang:queue_time_seconds`, `sglang:num_running_reqs`,
`sglang:num_queue_reqs`, `sglang:token_usage` (KV pool usage), `sglang:cache_hit_rate`,
`sglang:gen_throughput`, `sglang:generation_tokens_total`, … [H, 29].

**Known limits.** Linux/NVIDIA-first; many control endpoints (weights update, memory release) are powerful and
must not be exposed publicly; single model per server process [M].

**Relevance.** Alternative to vLLM on NVIDIA/AMD Instinct; strong for agentic, prefix-heavy workloads. Second-tier
integration target.

---

## 7. Hugging Face Text Generation Inference (TGI)

| Field | Value | Conf. |
|---|---|---|
| Repository | `huggingface/text-generation-inference` [30] | H |
| License (SPDX) | Apache-2.0 [30] | H |
| Latest release | **v3.3.7**, 2025-12-19 [2] | H |
| Last commit activity | 2026-03-21 (`pushed_at`) [30] | H |
| Status | **Archived on GitHub** (`archived: true`); README banner: "now in maintenance mode" [30][31] | H |
| Languages | Rust (router/launcher), Python (model server), gRPC [31] | H |

**Notes.** README: "Going forward, we will accept pull requests for minor bug fixes, documentation improvements
and lightweight maintenance tasks", and recommends **vLLM, SGLang, llama.cpp or MLX** [H, 31]. The GitHub
repository is now read-only (archived), so even that minor-fix path appears closed [H, 30]. Historic features:
continuous batching, Flash/Paged Attention, Prometheus metrics, OpenTelemetry, OpenAI-compatible "Messages API"
(this is an OpenAI-style Chat Completions endpoint despite the name, **not** Anthropic Messages), quantization
via bitsandbytes, GPTQ, EETQ, AWQ, Marlin, FP8 [H, 31]. Anthropic `/v1/messages`: **no** (not found; repository
frozen) [M].

**Relevance.** **Do not integrate.** Document as deprecated; provide migration notes to vLLM/SGLang.

---

## 8. TensorRT-LLM (trtllm-serve)

| Field | Value | Conf. |
|---|---|---|
| Repository | `NVIDIA/TensorRT-LLM` [32] | H |
| License | **Apache-2.0, except listed directories under the NVIDIA Software License Agreement** (prebuilt cubins / internal CUTLASS kernels). GitHub reports `NOASSERTION`. [33] | H |
| Latest stable release | **v1.3.0**, 2026-11-20; latest pre-release v1.4.0rc7, 2026-12-15 [34] | H |
| Last commit activity | 2026-12-15 [32] | H |
| Status | Very active | H |
| Languages | Python (PyTorch backend), C++/CUDA [32] | H |

**Architecture.** In-flight (continuous) batching, paged KV cache, KV cache reuse, a redesigned
`KVCacheManagerV2` (NVIDIA tech blog, 2026-11), NVFP4 KV cache, speculative decoding [H for blog titles, 35;
M for internals]. PyTorch-based backend is the default path in 1.x [M].

**Hardware.** NVIDIA only (Blackwell, Hopper, Ada, Ampere per support matrix) [M]. No CPU inference.

**Quantization (support matrix) [H, 36].** NVFP4, MXFP4, FP8 (per-tensor, block, rowwise), FP8 KV cache, NVFP4
KV cache, W4A8 AWQ, W4A16 AWQ, W4A8 GPTQ, W4A16 GPTQ (per-model availability varies).

**APIs (verified in `tensorrt_llm/serve/openai_server.py`) [H, 37].** `/v1/completions`,
`/v1/chat/completions`, `/v1/responses`, `/v1/models`, `/health`, `/health_generate`; **Anthropic
`/v1/messages`, `/v1/messages/count_tokens` and `/v1/messages/batches` (create/list/get/delete/cancel/
results)** on `main`. Code comment: "Anthropic Messages API adapter (e.g. Claude Code as a client). Not supported
together with the harmony chat path (gpt-oss)". `/v1/messages` is present at tag **v1.3.0** [H, 37]; presence of
the Batches routes at v1.3.0 was not checked — [M].

**Metrics.** `GET /metrics` returns **iteration stats as JSON** (code TODO: "only reports iteration stats");
**Prometheus is mounted at `/prometheus/metrics`** (present at v1.3.0) [H, 37]. Metric names: unverified.

**Known limits.** NVIDIA-only; partially proprietary kernels; heavy container (NGC) based deployment; model
compilation/engine build historically required (PyTorch path reduces this) [M].

**Relevance.** Optional backend for NVIDIA-only, throughput-critical hosts. Not a first integration.

---

## 9. LocalAI

| Field | Value | Conf. |
|---|---|---|
| Repository | `mudler/LocalAI` [38] | H |
| License (SPDX) | MIT [38] | H |
| Latest release | **v5.2.0**, 2026-12-05 (v5.1.1, 2026-11-30) [2] | H |
| Last commit activity | 2026-12-15 [38] | H |
| Status | Very active | H |
| Languages | Go (core), with C/C++ and Python backends [38][39] | H |

**Purpose.** "Batteries-included" API gateway + model gallery + UI, running more than 80 pluggable backends
(llama.cpp, vLLM, transformers, MLX, whisper.cpp, its own `vllm.cpp` C++ port, etc.), each as its own image
pulled on demand [H, 39]. Includes API keys, quotas/roles, distributed mode (PostgreSQL + NATS), P2P [H, 39].

**Hardware.** NVIDIA (CUDA 12 and 13), AMD (ROCm), Intel (oneAPI/SYCL), Apple Silicon (Metal), Vulkan, NVIDIA
Jetson (L4T), CPU-only [H, 39].

**Quantization.** Whatever the selected backend supports (GGUF via llama.cpp, AWQ/GPTQ/FP8 via vLLM, MLX
formats…) [M].

**APIs.** OpenAI-compatible (chat, completions, embeddings, images, audio, …) and **Anthropic `POST
/v1/messages`** (also `/messages` without prefix), verified in `core/http/routes/anthropic.go` at tag v5.2.0
[H, 40]. `count_tokens`: not registered in that file [H, 40]. Also ElevenLabs-compatible TTS [H, 39].

**Metrics.** `GET /metrics` (Prometheus) registered behind admin middleware in `core/http/routes/localai.go`
[H, 41]. Metric names: **unverified**.

**Known limits.** Large surface area (UI, agents, code execution, file storage) = large attack surface; behavior
depends on backend; per-backend metrics are not uniformly exposed [M].

**Relevance.** Competitor/overlap rather than a backend: LocalAI already does part of what local-ai-infra
targets. Worth supporting as a target, and studying for its backend-gallery and admission-control design.

---

## 10. MLX / mlx-lm

| Field | Value | Conf. |
|---|---|---|
| Repositories | `ml-explore/mlx` (framework), `ml-explore/mlx-lm` (LLM package + server) [42][43] | H |
| License (SPDX) | MIT (mlx-lm, GitHub API) [43]; mlx: MIT [M] | H / M |
| Latest release | mlx-lm **v0.32.2**, 2026-10-16; mlx **v0.32.5**, 2026-11-25 [2][44] | H |
| Last commit activity | mlx-lm 2026-12-14 [43] | H |
| Status | Active | H |
| Languages | C++/Metal/CUDA (mlx), Python (mlx-lm) [42] | M |

**Relevance on Linux.** MLX is Apple's array framework for Apple Silicon, but it now ships a **CUDA backend on
Linux (`pip install mlx[cuda]`)** and a **CPU-only Linux package (`mlx[cpu]`)** [H, 42]. mlx-lm on Linux/CUDA:
plausible via `mlx[cuda]` but **not verified as a supported configuration** today.

**Server.** `mlx_lm.server`: OpenAI-like `/v1/completions`, `/v1/chat/completions`, `/v1/models`, `/health`
[H, 45]. Batched generation (`BatchGenerator`) when the model's caches support merging, LRU prompt cache [H, 45].
**No Anthropic endpoint, no `/metrics`** [H, 45]. Docs: "not recommended for production as it only implements
basic security checks" [H, 46].

**Quantization.** MLX native affine quantization (2–8 bit) and MXFP4/NVFP4-style formats [L — not re-verified].

**Relevance.** Low for a GNU/Linux server tool. Document for completeness; Ollama and SGLang already use MLX on
Apple hardware.

---

## 11. ExLlamaV2, ExLlamaV3 and TabbyAPI

| Field | ExLlamaV2 | ExLlamaV3 | TabbyAPI |
|---|---|---|---|
| Repository | `turboderp-org/exllamav2` [47] | `turboderp-org/exllamav3` [48] | `theroyallab/tabbyAPI` [49] |
| License (SPDX) | MIT [H] | MIT [H] | **AGPL-3.0** [H] |
| Latest release | v0.3.2, 2025-07-13 [H, 2] | **v1.7.4**, 2026-12-13 [H, 2] | **No GitHub releases or tags** (rolling `main`) [H] |
| Last commit | 2026-03-04 [H] | 2026-12-15 [H] | 2026-12-13 [H] |
| Status | **"Archived for now"** per README (GitHub `archived` flag false) [H, 50] | Active [H] | Active [H] |

**ExLlamaV3** [H, 51]: Python + CUDA/HIP kernels, NVIDIA Turing (`sm_75`)+ and **AMD RDNA (`gfx10`)+ via ROCm
(Linux)**; CDNA/Instinct not supported (wave32 kernels). **EXL3** quantization (QTIP-based) plus 2–8 bit KV
cache quantization; tensor- and expert-parallel on consumer setups; CPU offload for MoE with AVX2/AVX-512;
continuous/dynamic batching, speculative decoding, multimodal. EXL2 models are served by TabbyAPI through the
ExLlamaV2 backend [H, 52].

**TabbyAPI** [H, 52][H, 53]: FastAPI server, official backend for ExLlamaV3. Routers: OpenAI (`/v1/completions`,
`/v1/chat/completions`, `/v1/embeddings`, `/v1/models`) and KoboldAI; admin routes `/v1/model/load`,
`/v1/model/unload` [M], `/v1/model/load_config`; **no Anthropic `/v1/messages`** in the routers checked [H, 53].
**`/metrics` (Prometheus text format) when `network.enable_metrics: true`**, behind the API key [H, 53].

**Relevance.** Niche but valued by single-GPU enthusiasts for EXL3 quality/size trade-off. AGPL-3.0 matters only
if we redistribute or modify TabbyAPI. Optional later integration.

---

## 12. MLC-LLM

| Field | Value | Conf. |
|---|---|---|
| Repository | `mlc-ai/mlc-llm` [54] | H |
| License (SPDX) | Apache-2.0 [54] | H |
| Latest release | v0.20.0, 2026-07-07 (from releases Atom feed; the HTML release page rendered only an old pre-release) [55] | M |
| Last commit activity | 2026-12-12 [54] | H |
| Status | Maintained, low release cadence | M |
| Languages | Python, C++, Apache TVM compiler stack [M] |

**Architecture.** Ahead-of-time compiled models via TVM ("MLCEngine"), paged KV cache and continuous batching in
the serving engine [M]. **Backends: Vulkan, CUDA, ROCm, Metal, OpenCL (Adreno/Mali), WebGPU/WASM** [H, 56].
Quantization: MLC's own group quantization (`q4f16_1`, `q4f32_1`, …), plus FP8 for some models [L].

**APIs (verified in `serve/entrypoints/`)** [H, 57]: `/v1/completions`, `/v1/chat/completions`,
`/v1/embeddings`, `/v1/models`, debug routes, "microserving" routes, and **`GET /metrics`** (plain text). No
Anthropic endpoint found [H, 57]. Metric names: unverified.

**Relevance.** Low for a server tool (compilation step, weaker model coverage); its strength is mobile/web.

---

## 13. OpenVINO and OpenVINO Model Server (OVMS)

| Field | Value | Conf. |
|---|---|---|
| Repositories | `openvinotoolkit/openvino`, `openvinotoolkit/openvino.genai`, `openvinotoolkit/model_server` [58] | H |
| License (SPDX) | Apache-2.0 (all three LICENSE files: openvino, model_server checked) [58] | H |
| Latest release | OpenVINO **2026.5.1** (2026-12-09), OpenVINO GenAI **2026.5.1.0** (2026-12-10), OVMS **2026.5.1** (2026-12-09) [59] | H |
| Last commit activity | 2026-12-15 (openvino, model_server) [58] | H |
| Status | Very active (Intel) | H |
| Languages | C++ (core, OVMS), Python bindings [M] |

**Architecture.** OVMS serves OpenVINO IR models through MediaPipe graphs; the LLM path uses OpenVINO GenAI's
continuous-batching pipeline with paged attention and prefix caching [M]. 2026.5.0 adds MTP, DFlash/DSpark with
prefix caching and concurrency, Ubuntu 26.04 images, VLM video/audio input [H, 60].

**Hardware.** Intel CPUs (x86-64; ISA-specific kernels for AVX2/AVX-512/AMX [M]), Intel GPUs (integrated and
Arc), **Intel NPU**; ARM CPU support in OpenVINO [M]. Docker image: "CPU, GPU and NPU device support" [H, 60].

**Quantization.** OpenVINO IR with INT8/INT4 weight compression (NNCF / optimum-intel), FP16 [M].

**APIs.** OpenAI-compatible chat/completions, completions, **responses**, embeddings, images
(`/v1/images/generations`), audio; Cohere-compatible rerank [H, 61]. Paths are served under both `/v3/…` and
`/v1/…` (regex in `http_rest_api_handler.cpp`) [H, 62]. **No Anthropic Messages endpoint documented or found**
[M, 62][63]. Also KServe v2 / TF Serving APIs for classic models [M].

**Metrics.** Prometheus `/metrics` on the REST port, enabled with **`--metrics_enable`** (requires
`--rest_port`) [H, 64]. LLM metrics: `ovms_llm_ttft_milliseconds`, `ovms_llm_tpot_milliseconds`,
`ovms_llm_prompt_tokens_total`, `ovms_llm_generated_tokens_total`, `ovms_llm_scheduled_requests`,
`ovms_kv_cache_utilization_percent`, `ovms_kv_cache_size_bytes`; plus generic `ovms_requests_success`,
`ovms_requests_fail`, `ovms_request_time_us`, `ovms_infer_req_queue_size`, `ovms_current_requests`, … [H, 64].

**Relevance.** The best-instrumented option for **Intel CPU/iGPU/NPU** hosts. Requires model conversion to IR
(or use pre-converted OpenVINO models on Hugging Face). Secondary target. Note that llama.cpp now also has an
OpenVINO backend [H, 15].

---

## 14. Other runtimes and orchestration layers

| Project | What it is | License | Latest release | Anthropic API | Metrics | Conf. |
|---|---|---|---|---|---|---|
| **LMDeploy** (`InternLM/lmdeploy`) | TurboMind (C++/CUDA) + PyTorch engines; persistent batching, blocked KV cache, KV int8/int4, AWQ, FP8, MXFP4; NVIDIA, Ascend | Apache-2.0 [65] | **v0.18.0**, 2026-09-28 [66] | **Yes**: Anthropic router with `messages` + `messages_count_tokens`, present at v0.18.0 [67] | `/metrics` mentioned in server code [67]; names unverified | H (API), M (features) |
| **KTransformers** (`kvcache-ai/ktransformers`) | CPU-GPU heterogeneous MoE inference (`kt-kernel`: AMX, AVX-512, AVX2 backends) integrated with **SGLang** as the serving layer; also fine-tuning | Apache-2.0 [68] | **v0.7.2**, 2026-10-15 [66] | Via SGLang (inherits) [M] | Via SGLang [M] | M |
| **Triton Inference Server** (`triton-inference-server/server`) | NVIDIA general-purpose model server (C++), backends incl. TensorRT-LLM, vLLM, Python, ONNX | BSD-3-Clause (LICENSE text) [69] | **2.75.0** (NGC 26.11), 2026-11-17 [66] | Unverified | Prometheus `/metrics` (default port 8002, `nv_inference_*`) [L] | H (license, release), L (metrics) |
| **NVIDIA Dynamo** (`ai-dynamo/dynamo`) | Datacenter orchestration over SGLang / TensorRT-LLM / vLLM: disaggregated serving, KV-aware routing, multi-tier KV; Rust + Python | Apache-2.0 (some test data MIT) [70] | **v1.7.1**, 2026-12-04 (plus model-specific dev pre-releases) [66] | Unverified | Unverified | H (license, release) |
| **llm-d** (`llm-d/llm-d`) | Kubernetes-native distributed inference over vLLM/SGLang; CNCF Sandbox | Apache-2.0 [71] | **v1.1.0**, 2026-12-07 [66] | Inherits backend | Inherits backend | H |
| **RamaLama** (`containers/ramalama`) | CLI that runs models in OCI containers (Podman/Docker) with GPU-specific images (CUDA, ROCm, Intel GPU, CANN, MUSA); `--runtime` = `llama.cpp` (default) or `vllm` | MIT [72] | **v0.26.0**, 2026-11-04 [66] | Inherits runtime | Inherits runtime | H |

Dynamo, llm-d and Triton are out of scope for a single-host tool but relevant as an upgrade path. RamaLama is the
closest **prior art** to local-ai-infra (containerized, hardware-detecting launcher) and should be studied in
the "existing installers" audit.

---

## 15. Comparison table

Legend: Y = supported (verified), P = partial/limited, N = not supported, ? = unverified. "Anthropic API" =
`POST /v1/messages` found in route code. "Metrics" = native Prometheus endpoint.

| Runtime | Languages | CPU | NVIDIA | AMD | Intel | Apple | Quant formats | OpenAI API | Anthropic API | Metrics | License | Latest release (date) | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Ollama | Go (+ ggml C/C++, MLX) | Y | Y CUDA (CC 5.0+) | Y ROCm v7, Vulkan | P Vulkan | Y Metal/MLX | GGUF (k-quants, etc.), safetensors import | Y chat, completions, embeddings, responses, models, audio | **Y** (`/v1/messages`; no count_tokens) | **N** | MIT | v0.40.22 (2026-12-05) | Active |
| llama.cpp llama-server | C/C++ | Y (x86, ARM, RISC-V, s390x) | Y CUDA | Y HIP, Vulkan | Y SYCL, Vulkan, OpenVINO | Y Metal | GGUF (legacy, k-quants, i-quants, MXFP4) | Y chat, completions, responses, embeddings, models, speech | **Y** (+ count_tokens) | Y `--metrics` (`llamacpp:*`) | MIT | v1.1.1 (2026-12-04); b13327 (2026-12-15) | Very active |
| vLLM | Python, C++/CUDA | Y (AVX-512 rec., AVX2 limited; ARM, PPC, s390x) | Y | Y ROCm | Y XPU (+ Gaudi plugin) | P (plugin) | FP8, MXFP8/MXFP4, NVFP4, INT8/INT4, GPTQ, AWQ, GGUF, compressed-tensors, ModelOpt, TorchAO | Y | **Y** (+ count_tokens) | Y (`vllm:*`, TTFT/ITL/KV) | Apache-2.0 | v0.35.0 (2026-12-08) | Very active |
| SGLang | Python, CUDA/C++, Rust | Y Xeon | Y | P Instinct only | Y Arc, Xeon | Y Metal/MLX | AWQ, GPTQ, GGUF (not AMD), FP8, NVFP4 (modelopt_fp4), MXFP4/8, W8A8, bitsandbytes, … | Y (+ Ollama-compatible routes) | **Y** (+ count_tokens) | Y `--enable-metrics` (`sglang:*`) | Apache-2.0 | v1.0.0 (2026-12-04) | Very active |
| HF TGI | Rust, Python | P | Y | Y (historical) | P (historical) | N | bitsandbytes, GPTQ, AWQ, EETQ, Marlin, FP8 | Y (chat) | N | Y (historical) | Apache-2.0 | v3.3.7 (2025-12-19) | **Archived** |
| TensorRT-LLM | Python, C++/CUDA | N | Y | N | N | N | NVFP4, MXFP4, FP8 variants, FP8/NVFP4 KV, W4A8/W4A16 AWQ & GPTQ | Y | **Y** (+ count_tokens, Batches on main) | Y `/prometheus/metrics` (JSON on `/metrics`) | Apache-2.0 + NVIDIA SLA parts | v1.3.0 (2026-11-20); v1.4.0rc7 (2026-12-15) | Very active |
| LocalAI | Go (+ backends) | Y | Y CUDA 12/13 | Y ROCm, Vulkan | Y SYCL, Vulkan | Y Metal | Per backend (GGUF, AWQ, GPTQ, FP8, MLX…) | Y | **Y** (no count_tokens) | Y `/metrics` (names ?) | MIT | v5.2.0 (2026-12-05) | Very active |
| mlx-lm | Python (MLX: C++/Metal/CUDA) | P (`mlx[cpu]` Linux) | P (`mlx[cuda]` Linux, ?) | N | N | Y | MLX quant (?) | P (chat, completions, models) | N | N | MIT | v0.32.2 (2026-10-16) | Active |
| ExLlamaV3 + TabbyAPI | Python, CUDA/HIP | P (MoE offload AVX2/512) | Y Turing+ | Y RDNA gfx10+ (no CDNA) | N | N | EXL3 (+ EXL2 via ExLlamaV2 backend), 2–8-bit KV | Y (+ KoboldAI) | N | Y opt-in `/metrics` | MIT (engine) / AGPL-3.0 (TabbyAPI) | ExLlamaV3 v1.7.4 (2026-12-13); TabbyAPI no releases | Active (ExLlamaV2 archived) |
| MLC-LLM | Python, C++, TVM | ? | Y CUDA, Vulkan | Y ROCm, Vulkan | Y Vulkan | Y Metal | MLC group quant (q4f16_1 …) (?) | Y | N | Y `/metrics` (names ?) | Apache-2.0 | v0.20.0 (2026-07-07) (M) | Maintained, slow |
| OpenVINO / OVMS | C++, Python | Y (Intel-optimized) | N | N | Y iGPU, Arc, NPU | N | OpenVINO IR INT8/INT4/FP16 | Y (chat, completions, responses, embeddings, images, audio) | N | Y `--metrics_enable` (`ovms_*`, TTFT/TPOT/KV) | Apache-2.0 | OVMS 2026.5.1 (2026-12-09) | Very active |
| LMDeploy | Python, C++/CUDA | N | Y | ? | ? | N | AWQ, FP8, MXFP4, KV int8/int4 | Y | **Y** (+ count_tokens) | Y (?) | Apache-2.0 | v0.18.0 (2026-09-28) | Active |

---

## 16. Anthropic Messages API support: verified matrix

| Runtime | `POST /v1/messages` | `count_tokens` | Batches | Evidence | Conf. |
|---|---|---|---|---|---|
| Ollama | Yes (since v0.14.0) | **No** (doc) | No | `server/routes.go` at v0.14.0 and v0.40.22; v0.13.5 lacks it; docs page [3][8][9] | H |
| llama.cpp llama-server | Yes | Yes | No | README "Anthropic-compatible API Endpoints"; ggml-org blog 2026-01-19 [14][16] | H |
| vLLM | Yes | Yes | No | `entrypoints/anthropic/api_router.py` at v0.35.0; README [18][21] | H |
| SGLang | Yes | Yes | No | `http_server.py` at v1.0.0 [26] | H |
| TensorRT-LLM | Yes (not with harmony/gpt-oss path) | Yes | Yes (main) | `serve/openai_server.py` on main; `/v1/messages` at v1.3.0 [37] | H (main), M (Batches in v1.3.0) |
| LMDeploy | Yes | Yes | No | `serve/anthropic/router.py` at v0.18.0 [67] | H |
| LocalAI | Yes (also `/messages`) | Not in `anthropic.go` | No | `core/http/routes/anthropic.go` at v5.2.0 [40] | H |
| TabbyAPI | No | No | No | OAI/Kobold/core routers [53] | H |
| mlx-lm server | No | No | No | `server.py` route table [45] | H |
| MLC-LLM | No | No | No | `serve/entrypoints/*` [57] | H |
| OVMS | Not documented | — | — | Release notes, REST handler, docs search [60][62][63] | M |
| TGI | No | — | — | Archived [30] | M |

All implementations are **translation layers** onto the runtime's chat pipeline: tool calling depends on the
model's chat template (llama.cpp requires `--jinja`), and features such as `cache_control`, citations or PDF
blocks are typically absent (explicitly so for Ollama) [H, 9][H, 14]. local-ai-infra should ship a conformance
smoke test (streaming events, `tool_use`/`tool_result`, `thinking`, error envelopes) rather than trust labels.

---

## 17. Metrics endpoints: verified matrix

| Runtime | Endpoint & enablement | TTFT | ITL / TPOT | Queue | KV-cache usage | Conf. |
|---|---|---|---|---|---|---|
| vLLM | `/metrics`, on by default | `vllm:time_to_first_token_seconds` | `vllm:inter_token_latency_seconds`, `vllm:request_time_per_output_token_seconds` | `vllm:request_queue_time_seconds`; `vllm:num_requests_waiting` (M) | `vllm:kv_cache_usage_perc` | H/M |
| SGLang | `/metrics`, `--enable-metrics` | `sglang:time_to_first_token_seconds` | `sglang:inter_token_latency_seconds` | `sglang:num_queue_reqs`, `sglang:queue_time_seconds` | `sglang:token_usage` | H |
| OVMS | `/metrics` on `--rest_port`, `--metrics_enable` | `ovms_llm_ttft_milliseconds` | `ovms_llm_tpot_milliseconds` | `ovms_llm_scheduled_requests`, `ovms_infer_req_queue_size` | `ovms_kv_cache_utilization_percent` | H |
| llama-server | `/metrics`, `--metrics` (router: `?model=`) | — (derive from `prompt_seconds_total`) | `llamacpp:predicted_tokens_seconds` (avg throughput) | `llamacpp:requests_deferred` | — (JSON `/slots`) | H |
| TensorRT-LLM | `/prometheus/metrics`; JSON at `/metrics` | ? | ? | ? | ? | H (paths) |
| TabbyAPI | `/metrics`, `network.enable_metrics: true` | ? | ? | ? | ? | H (path) |
| LocalAI | `/metrics` (admin) | ? | ? | ? | ? | H (path) |
| MLC-LLM | `/metrics` | ? | ? | ? | ? | H (path) |
| Ollama | **none** | — | — | — | — | H |
| mlx-lm | **none** | — | — | — | — | H |

Implication: local-ai-infra needs (a) a **metric-name normalization layer** (recording rules mapping
`vllm:*`, `sglang:*`, `ovms_*`, `llamacpp:*` onto a common `local_ai_*` schema), and (b) for Ollama/mlx-lm, a
**proxy-side exporter** that measures TTFT/ITL on the streamed response.

---

## 18. Recommendations

### 18.1 Which runtime for which hardware / use case

| Hardware / use case | Recommended | Alternatives | Rationale |
|---|---|---|---|
| CPU-only x86-64 / ARM64 server | **llama.cpp** | OVMS (Intel CPUs), Ollama | GGUF k-quants are the most memory-efficient CPU path; one binary; MIT. |
| Single consumer NVIDIA GPU, 1–few users | **llama.cpp** (router mode) | Ollama, ExLlamaV3+TabbyAPI | Multi-model with LRU + memory margin; partial offload; Anthropic + OpenAI APIs. |
| NVIDIA workstation/server, many concurrent users | **vLLM** | SGLang, TensorRT-LLM | PagedAttention + continuous batching; FP8/NVFP4/AWQ/GPTQ; best metrics. |
| Prefix-heavy agentic workloads on NVIDIA | **SGLang** | vLLM (prefix caching) | RadixAttention, HiCache; native Anthropic endpoints. |
| AMD Radeon (consumer, RDNA) | **llama.cpp** (HIP or Vulkan) | Ollama (ROCm v7), ExLlamaV3 | SGLang lists Instinct only; vLLM ROCm targets mostly Instinct [M]. |
| AMD Instinct | **vLLM** | SGLang | Both list MI300-class support. |
| Intel CPU / iGPU / Arc / NPU | **OVMS** | llama.cpp (SYCL, Vulkan, OpenVINO backend) | Only option with NPU and full TTFT/TPOT/KV metrics on Intel. |
| Max throughput, NVIDIA-only, license-tolerant | TensorRT-LLM | vLLM | Partially proprietary kernels; heavier ops. |
| Apple Silicon (not our primary target) | Ollama / mlx-lm | llama.cpp (Metal) | Out of scope for a GNU/Linux tool. |
| Deprecated — do not deploy | TGI, ExLlamaV2 | — | Archived / superseded. |

### 18.2 Integration order for local-ai-infra

1. **llama.cpp `llama-server` (first).** Covers every hardware class we target with a single, auditable C/C++
   binary; MIT; Prometheus metrics; health endpoint with load-state semantics (503 while loading); router mode
   gives us model lifecycle (load/unload/LRU/memory margin) without writing our own scheduler; both OpenAI and
   Anthropic APIs, so agent tools work out of the box. Now on semver (v1.x), which makes pinning feasible. Gaps
   to fill on our side: TTFT/ITL histograms (proxy-side), KV usage (scrape `/slots`).
2. **vLLM (second).** The production path for NVIDIA/AMD Instinct with the richest metric set and a strict
   metric-deprecation policy (helpful for dashboards). Gaps: one model per process (our tool manages several
   units + routing), heavy Python dependencies (prefer the official container).
3. **Ollama (compatibility target, in parallel with 1).** Not as the reference engine, but detect/configure/
   harden existing installs (bind address, `OLLAMA_NO_CLOUD`, `OLLAMA_ORIGINS`, keep-alive/max-loaded tuning),
   front it with our authenticating proxy, and supply the missing metrics via the proxy exporter.
4. **Then:** SGLang (shares most of vLLM's operational model), OVMS (Intel hosts), and optionally TabbyAPI
   (EXL3). Keep TensorRT-LLM, LMDeploy, LocalAI and MLC-LLM as "documented, not managed". Track RamaLama as prior
   art; track Dynamo/llm-d as the scale-out path.

### 18.3 Cross-cutting design implications

- **Never expose runtimes directly.** Several runtimes have no or optional auth and expose powerful admin routes
  (SGLang weight updates, llama.cpp `/props` POST and model downloads, TabbyAPI model load). Bind to loopback or a
  private network namespace and put an authenticating reverse proxy in front.
- **Pin versions per runtime** and re-run an API/metrics conformance check on upgrade: endpoint sets changed
  significantly during 2026 (Anthropic endpoints, router mode, metric renames).
- **Normalize metrics** (§17) and **normalize health** (`/health` semantics differ: llama.cpp 503-while-loading;
  SGLang `/health` vs `/health_generate` vs `/ready`; TRT-LLM `/health_generate`).

---

## 19. Open questions

- Ollama `OLLAMA_AUTH`: exact semantics (local bearer auth vs cloud sign-in) — unverified.
- Exact vLLM metric names for queue depth on v0.35.0 (`vllm:num_requests_waiting`) — to verify by scraping a
  running instance.
- TensorRT-LLM and LocalAI Prometheus metric names — to verify by scraping.
- Whether OVMS will add Anthropic Messages (no evidence today).
- mlx-lm support status on Linux/CUDA — unverified.
- Licensing review for TensorRT-LLM's NVIDIA-SLA-covered binaries if we ever ship its containers.

---

## 20. Sources

All accessed 2026-12-15. Type: **repo** = GitHub repository/source file (official), **rel** = GitHub release page
or Atom feed (official), **doc** = official documentation, **blog** = official project blog, **community** =
third-party.

| # | Org | Title | URL | Type | Published |
|---|---|---|---|---|---|
| 1 | Ollama | ollama/ollama repository metadata (GitHub REST API) | https://api.github.com/repos/ollama/ollama | repo | n/a |
| 2 | GitHub | Releases API for ollama, llama.cpp, vllm, sglang, TGI, TensorRT-LLM, LocalAI, mlx-lm, exllamav2/v3 | https://api.github.com/repos/{owner}/{repo}/releases | rel | n/a |
| 3 | Ollama | `server/routes.go` (main, v0.40.22, v0.14.0, v0.13.5) | https://github.com/ollama/ollama/blob/main/server/routes.go | repo | n/a |
| 4 | Ollama | FAQ | https://github.com/ollama/ollama/blob/main/docs/faq.mdx | doc | n/a |
| 5 | Ollama | `envconfig/config.go` | https://github.com/ollama/ollama/blob/main/envconfig/config.go | repo | n/a |
| 6 | Ollama | Hardware support | https://github.com/ollama/ollama/blob/main/docs/gpu.mdx | doc | n/a |
| 7 | Ollama | Importing a model | https://github.com/ollama/ollama/blob/main/docs/import.mdx | doc | n/a |
| 8 | Ollama | Claude Code with Anthropic API compatibility | https://ollama.com/blog/claude | blog | 2026-01-16 (per secondary source; L) |
| 9 | Ollama | Anthropic compatibility | https://docs.ollama.com/api/anthropic-compatibility | doc | n/a |
| 10 | Anthropic (Claude Code issue tracker) | Issue #51239 (Claude Code hangs with Ollama 0.21) | https://github.com/anthropics/claude-code/issues/51239 | community | unknown |
| 11 | ggml-org | llama.cpp repository and README | https://github.com/ggml-org/llama.cpp | repo | n/a |
| 12 | ggml-org | llama.cpp v1.x releases | https://github.com/ggml-org/llama.cpp/releases?q=tag%3Av1 | rel | 2026-11-13 / 11-26 / 12-04 |
| 13 | ggml-org / Hugging Face | llama.cpp v1.0.0 | https://huggingface.co/blog/ggml-org/llama-cpp-v1 | blog | 2026-11-13 |
| 14 | ggml-org | llama-server README | https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md | doc | n/a |
| 15 | ggml-org | Build llama.cpp locally | https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md | doc | n/a |
| 16 | ggml-org / Hugging Face | New in llama.cpp: Anthropic Messages API | https://huggingface.co/blog/ggml-org/anthropic-messages-api-in-llamacpp | blog | 2026-01-19 |
| 17 | vLLM project | vllm-project/vllm repository metadata | https://github.com/vllm-project/vllm | repo | n/a |
| 18 | vLLM project | README | https://github.com/vllm-project/vllm/blob/main/README.md | doc | n/a |
| 19 | vLLM project | Production Metrics | https://github.com/vllm-project/vllm/blob/main/docs/usage/metrics.md | doc | n/a |
| 20 | vLLM project | CPU installation (x86) | https://github.com/vllm-project/vllm/blob/main/docs/getting_started/installation/cpu.x86.inc.md | doc | n/a |
| 21 | vLLM project | `vllm/entrypoints/anthropic/api_router.py` (main, v0.35.0) | https://github.com/vllm-project/vllm/blob/v0.35.0/vllm/entrypoints/anthropic/api_router.py | repo | n/a |
| 22 | vLLM project | API docs: anthropic serving_messages (v0.11.1) | https://docs.vllm.ai/en/v0.11.1/api/vllm/entrypoints/anthropic/serving_messages/ | doc | n/a |
| 23 | vLLM project | Metrics design doc | https://github.com/vllm-project/vllm/blob/main/docs/design/metrics.md | doc | n/a |
| 24 | SGLang | sgl-project/sglang repository metadata | https://github.com/sgl-project/sglang | repo | n/a |
| 25 | SGLang | README | https://github.com/sgl-project/sglang/blob/main/README.md | doc | n/a |
| 26 | SGLang | `python/sglang/srt/entrypoints/http_server.py` (main, v1.0.0) | https://github.com/sgl-project/sglang/blob/v1.0.0/python/sglang/srt/entrypoints/http_server.py | repo | n/a |
| 27 | SGLang | Quantization | https://docs.sglang.io/docs/advanced_features/quantization | doc | n/a |
| 28 | SGLang | Production metrics | https://docs.sglang.io/docs/references/production_metrics | doc | n/a |
| 29 | SGLang | `observability/metrics_collector.py` | https://github.com/sgl-project/sglang/blob/main/python/sglang/srt/observability/metrics_collector.py | repo | n/a |
| 30 | Hugging Face | TGI repository metadata (archived) | https://github.com/huggingface/text-generation-inference | repo | n/a |
| 31 | Hugging Face | TGI README (maintenance-mode notice) | https://github.com/huggingface/text-generation-inference/blob/main/README.md | doc | n/a |
| 32 | NVIDIA | TensorRT-LLM repository | https://github.com/NVIDIA/TensorRT-LLM | repo | n/a |
| 33 | NVIDIA | TensorRT-LLM LICENSE | https://github.com/NVIDIA/TensorRT-LLM/blob/main/LICENSE | repo | n/a |
| 34 | NVIDIA | TensorRT-LLM releases (Atom) | https://github.com/NVIDIA/TensorRT-LLM/releases.atom | rel | n/a |
| 35 | NVIDIA | TensorRT-LLM README (tech blog index) | https://github.com/NVIDIA/TensorRT-LLM/blob/main/README.md | doc | n/a |
| 36 | NVIDIA | Quantization support matrix | https://github.com/NVIDIA/TensorRT-LLM/blob/main/docs/source/features/quantization.md | doc | n/a |
| 37 | NVIDIA | `tensorrt_llm/serve/openai_server.py` (main, v1.3.0) | https://github.com/NVIDIA/TensorRT-LLM/blob/main/tensorrt_llm/serve/openai_server.py | repo | n/a |
| 38 | LocalAI | mudler/LocalAI repository metadata | https://github.com/mudler/LocalAI | repo | n/a |
| 39 | LocalAI | README | https://github.com/mudler/LocalAI/blob/master/README.md | doc | n/a |
| 40 | LocalAI | `core/http/routes/anthropic.go` (master, v5.2.0) | https://github.com/mudler/LocalAI/blob/v5.2.0/core/http/routes/anthropic.go | repo | n/a |
| 41 | LocalAI | `core/http/routes/localai.go` | https://github.com/mudler/LocalAI/blob/master/core/http/routes/localai.go | repo | n/a |
| 42 | Apple ml-explore | MLX README | https://github.com/ml-explore/mlx/blob/main/README.md | doc | n/a |
| 43 | Apple ml-explore | mlx-lm repository metadata | https://github.com/ml-explore/mlx-lm | repo | n/a |
| 44 | Apple ml-explore | MLX releases (Atom) | https://github.com/ml-explore/mlx/releases.atom | rel | n/a |
| 45 | Apple ml-explore | `mlx_lm/server.py` | https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/server.py | repo | n/a |
| 46 | Apple ml-explore | HTTP Model Server (SERVER.md) | https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/SERVER.md | doc | n/a |
| 47 | turboderp | exllamav2 repository | https://github.com/turboderp-org/exllamav2 | repo | n/a |
| 48 | turboderp | exllamav3 repository | https://github.com/turboderp-org/exllamav3 | repo | n/a |
| 49 | theroyallab | tabbyAPI repository | https://github.com/theroyallab/tabbyAPI | repo | n/a |
| 50 | turboderp | ExLlamaV2 README ("archived for now") | https://github.com/turboderp-org/exllamav2/blob/master/README.md | doc | n/a |
| 51 | turboderp | ExLlamaV3 README | https://github.com/turboderp-org/exllamav3/blob/master/README.md | doc | n/a |
| 52 | theroyallab | TabbyAPI README | https://github.com/theroyallab/tabbyAPI/blob/main/README.md | doc | n/a |
| 53 | theroyallab | TabbyAPI `main.py`, `endpoints/OAI/router.py`, `endpoints/core/router.py` | https://github.com/theroyallab/tabbyAPI/tree/main/endpoints | repo | n/a |
| 54 | MLC AI | mlc-llm repository, LICENSE, commits feed | https://github.com/mlc-ai/mlc-llm | repo | n/a |
| 55 | MLC AI | mlc-llm releases (Atom) | https://github.com/mlc-ai/mlc-llm/releases.atom | rel | n/a |
| 56 | MLC AI | README (platform matrix) | https://github.com/mlc-ai/mlc-llm/blob/main/README.md | doc | n/a |
| 57 | MLC AI | `python/mlc_llm/serve/entrypoints/` | https://github.com/mlc-ai/mlc-llm/tree/main/python/mlc_llm/serve/entrypoints | repo | n/a |
| 58 | Intel | openvino and model_server repositories, LICENSE files, commits feeds | https://github.com/openvinotoolkit/model_server | repo | n/a |
| 59 | Intel | Releases (Atom): openvino, openvino.genai, model_server | https://github.com/openvinotoolkit/model_server/releases | rel | 2026-12-09 / 12-10 |
| 60 | Intel | OVMS release 2026.5.0 notes | https://github.com/openvinotoolkit/model_server/releases/tag/v2026.5.0 | rel | 2026-11-30 |
| 61 | Intel | OVMS README | https://github.com/openvinotoolkit/model_server/blob/main/README.md | doc | n/a |
| 62 | Intel | `src/http_rest_api_handler.cpp` | https://github.com/openvinotoolkit/model_server/blob/main/src/http_rest_api_handler.cpp | repo | n/a |
| 63 | Intel | OVMS chat/completions and responses API docs | https://docs.openvino.ai/2026/model-server/ovms_docs_rest_api_chat.html | doc | n/a |
| 64 | Intel | OVMS metrics | https://github.com/openvinotoolkit/model_server/blob/main/docs/metrics.md | doc | n/a |
| 65 | InternLM | LMDeploy README, LICENSE | https://github.com/InternLM/lmdeploy | repo | n/a |
| 66 | GitHub | Releases Atom feeds: lmdeploy, ktransformers, triton server, dynamo, llm-d, ramalama | https://github.com/{owner}/{repo}/releases.atom | rel | n/a |
| 67 | InternLM | `lmdeploy/serve/openai/api_server.py`, `lmdeploy/serve/anthropic/router.py` (main, v0.18.0) | https://github.com/InternLM/lmdeploy/blob/v0.18.0/lmdeploy/serve/anthropic/router.py | repo | n/a |
| 68 | kvcache-ai | KTransformers README and kt-kernel README | https://github.com/kvcache-ai/ktransformers/blob/main/kt-kernel/README.md | doc | n/a |
| 69 | NVIDIA | Triton Inference Server LICENSE | https://github.com/triton-inference-server/server/blob/main/LICENSE | repo | n/a |
| 70 | NVIDIA | Dynamo README and LICENSE | https://github.com/ai-dynamo/dynamo | repo | n/a |
| 71 | llm-d | llm-d README and LICENSE | https://github.com/llm-d/llm-d | repo | n/a |
| 72 | Containers | RamaLama README, `ramalama(1)` man page, LICENSE | https://github.com/containers/ramalama | repo | n/a |
