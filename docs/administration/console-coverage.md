# Configuration coverage of the admin console

Audit of every configurable parameter of the stack (as of 2026-12-15): where it lives,
whether the web console exposes it, its validation, whether applying it restarts a
service, and how it is set from the CLI and from IaC (Ansible).

**Single source of truth.** Every parameter is typed, validated YAML under
`/etc/local-ai`. Nothing is console-only state:

| File | Content | Written by | Applied |
|---|---|---|---|
| `config.yaml` | all `settings/*.py` sections (runtimes, models, web, api_front, firewall, chat...) | installer, console, `local-ai config`, Ansible `config` role | restart of the affected units |
| `ai-policy.yaml` | model presets, routing switches, limits/quotas (`apifront/ai_policy.py`) | console, `local-ai config`, Ansible | hot-reloaded by the API front (2 s) |
| `api-front.yaml` | API front overrides (same keys as `api_front:`) | console, `local-ai config`, Ansible | restart of `local-ai-api` |
| `iac.yaml` | `managed_by` + `manage` patterns (keys owned by IaC) | Ansible `config` role | read by the console (warnings) |

Every change from any source lands in the same history
(`/var/lib/local-ai/config-history/v*.json`: who, when, source, reason, diff, status);
`local-ai config set|apply|rollback` and the console use the same safe-apply workflow
(diff, transaction, restart, health + `/v1/models` probe, automatic rollback). A
file-based deployment that templates the files itself records them with
`local-ai config record --source ansible --actor ... --reason ...`.

Legend: **Console** = editable in a console page (read-only pages are not counted);
**CLI** = `local-ai config set <key> <value>` works for every key of the three files
(validated against the whole configuration), so every row below is CLI- and IaC-settable.

## Runtime engine parameters

Typed catalog: `runtimes/params.py` (also `GET /admin/api/ai/runtimes/<rt>/params` and
`local-ai config params <rt> --json`). Values compile into `runtimes.<rt>.extra_args`
(llama.cpp, vLLM), `runtimes.ollama.env` (Ollama `OLLAMA_*` variables) or a dedicated
setting. Console: **Inference > Runtime parameters**; every parameter shows unit, range,
default, help, documentation link and a restart badge. Remaining allow-listed flags can
be passed as raw arguments (validated against `ALLOWED_EXTRA_FLAGS`; a flag owned by a
typed field is refused there).

Versions and sources (fetched 2026-12-15): llama.cpp `b12977` server README and
`common/arg.cpp`; vLLM `v0.35.0` engine arguments
(<https://docs.vllm.ai/en/v0.35.0/configuration/engine_args/> and
<https://docs.vllm.ai/en/v0.35.0/cli/serve.html>); Ollama `v0.40.22`
`envconfig/config.go` and `docs/faq.mdx`. "Verified" means the flag name, choices and
default were checked in those sources; **unverified** values are documented upstream
only indirectly and are marked in the UI.

### llama.cpp (50 typed parameters)

Reference: <https://github.com/ggml-org/llama.cpp/blob/b12977/tools/server/README.md>

| Key | Flag / variable | Stored in | Range / choices | Default | Restart | Verified |
|---|---|---|---|---|---|---|
| `ctx_size` | `--ctx-size` | `extra_args` | 0 .. 4194304 | 0 (from the model) | restart | yes |
| `load_mode` | `--load-mode` | `extra_args` | auto, none, mmap, mlock, mmap+mlock, dio | auto | restart | yes |
| `cache_ram` | `--cache-ram` | `extra_args` | -1 .. 1048576 | 8192 | restart | yes |
| `models_max` | `-` | `models_max` | 1 .. 64 | 4 | restart | yes |
| `models_memory_margin` | `--models-memory-margin` | `extra_args` | 0 .. 1048576 | 0 (off) | restart | yes |
| `numa` | `--numa` | `extra_args` | distribute, isolate, numactl | off | restart | yes |
| `parallel` | `--parallel` | `extra_args` | -1 .. 256 | -1 (auto) | restart | yes |
| `cont_batching` | `--cont-batching` | `extra_args` | on/off | on | restart | yes |
| `batch_size` | `--batch-size` | `extra_args` | 1 .. 131072 | 2048 | restart | yes |
| `ubatch_size` | `--ubatch-size` | `extra_args` | 1 .. 131072 | 512 | restart | yes |
| `threads` | `--threads` | `extra_args` | -1 .. 1024 | -1 (auto) | restart | yes |
| `threads_batch` | `--threads-batch` | `extra_args` | -1 .. 1024 | = threads | restart | yes |
| `threads_http` | `--threads-http` | `extra_args` | -1 .. 1024 | -1 (auto) | restart | yes |
| `n_gpu_layers` | `--n-gpu-layers` | `extra_args` | pattern | auto | restart | yes |
| `split_mode` | `--split-mode` | `extra_args` | none, layer, row, tensor | layer | restart | yes |
| `tensor_split` | `--tensor-split` | `extra_args` | pattern | by free memory | restart | yes |
| `main_gpu` | `--main-gpu` | `extra_args` | 0 .. 63 | 0 | restart | yes |
| `cache_type_k` | `--cache-type-k` | `extra_args` | f32, f16, bf16, f8_e4m3, q8_0, q4_0, q4_1, iq4_nl, q5_0, q5_1 | f16 | restart | yes |
| `cache_type_v` | `--cache-type-v` | `extra_args` | f32, f16, bf16, f8_e4m3, q8_0, q4_0, q4_1, iq4_nl, q5_0, q5_1 | f16 | restart | yes |
| `kv_unified` | `--kv-unified` | `extra_args` | on/off | on when slots = auto | restart | yes |
| `cache_reuse` | `--cache-reuse` | `extra_args` | 0 .. 1048576 | 0 (off) | restart | yes |
| `swa_full` | `--swa-full` | `extra_args` | flag | off | restart | yes |
| `context_shift` | `--context-shift` | `extra_args` | on/off | off | restart | yes |
| `slot_prompt_similarity` | `--slot-prompt-similarity` | `extra_args` | 0.0 .. 1.0 | 0.10 | restart | yes |
| `flash_attn` | `--flash-attn` | `extra_args` | on, off, auto | auto | restart | yes |
| `fit` | `--fit` | `extra_args` | on, off | on | restart | yes |
| `fit_target` | `--fit-target` | `extra_args` | 0 .. 1048576 | 1024 | restart | yes |
| `timeout` | `--timeout` | `extra_args` | 1 .. 86400 | 3600 | restart | yes |
| `n_predict` | `--n-predict` | `extra_args` | -1 .. 1048576 | -1 (unlimited) | restart | yes |
| `rope_scaling` | `--rope-scaling` | `extra_args` | none, linear, yarn | from the model | restart | yes |
| `rope_scale` | `--rope-scale` | `extra_args` | 0.0 .. 64.0 | from the model | restart | yes |
| `rope_freq_base` | `--rope-freq-base` | `extra_args` | 0.0 .. 1000000000.0 | from the model | restart | yes |
| `rope_freq_scale` | `--rope-freq-scale` | `extra_args` | 0.0 .. 1.0 | from the model | restart | yes |
| `yarn_orig_ctx` | `--yarn-orig-ctx` | `extra_args` | 0 .. 4194304 | 0 (from the model) | restart | yes |
| `jinja` | `--jinja` | `extra_args` | on/off | on | restart | yes |
| `chat_template` | `--chat-template` | `extra_args` | pattern | from the model | restart | yes |
| `reasoning_format` | `--reasoning-format` | `extra_args` | none, deepseek, deepseek-legacy | auto | restart | yes |
| `reasoning_budget` | `--reasoning-budget` | `extra_args` | -1 .. 1048576 | -1 (unlimited) | restart | yes |
| `reasoning` | `--reasoning` | `extra_args` | on, off, auto | auto | restart | yes |
| `reasoning_effort` | `--reasoning-effort` | `extra_args` | default, minimal, low, medium, high, xhigh, max | default | restart | yes |
| `model_draft` | `--model-draft` | `extra_args` | pattern | none | restart | yes |
| `spec_type` | `--spec-type` | `extra_args` | pattern | none | restart | yes |
| `draft_max` | `--spec-draft-n-max` | `extra_args` | 0 .. 128 | 3 | restart | yes |
| `draft_min` | `--spec-draft-n-min` | `extra_args` | 0 .. 128 | 0 | restart | yes |
| `draft_p_min` | `--spec-draft-p-min` | `extra_args` | 0.0 .. 1.0 | 0.00 | restart | yes |
| `n_gpu_layers_draft` | `--n-gpu-layers-draft` | `extra_args` | pattern | auto | restart | yes |
| `no_slots` | `--no-slots` | `extra_args` | flag | off | restart | yes |
| `embeddings` | `--embeddings` | `extra_args` | flag | off | restart | yes |
| `rerank` | `--rerank` | `extra_args` | flag | off | restart | yes |
| `pooling` | `--pooling` | `extra_args` | none, mean, cls, last, rank | from the model | restart | yes |

### vllm (27 typed parameters)

Reference: <https://docs.vllm.ai/en/v0.35.0/configuration/engine_args/>

| Key | Flag / variable | Stored in | Range / choices | Default | Restart | Verified |
|---|---|---|---|---|---|---|
| `gpu_memory_utilization` | `-` | `gpu_memory_utilization` | 0.11 .. 1.0 | 0.90 (local-ai) | restart | yes |
| `max_model_len` | `--max-model-len` | `extra_args` | 256 .. 10485760 | from the model | restart | yes |
| `cpu_offload_gb` | `--cpu-offload-gb` | `extra_args` | 0.0 .. 4096.0 | 0 | restart | yes |
| `kv_offloading_size` | `--kv-offloading-size` | `extra_args` | 0.0 .. 4096.0 | off | restart | yes |
| `max_num_seqs` | `--max-num-seqs` | `extra_args` | 1 .. 8192 | engine default | restart | yes |
| `max_num_batched_tokens` | `--max-num-batched-tokens` | `extra_args` | 64 .. 10485760 | engine default | restart | yes |
| `enable_chunked_prefill` | `--enable-chunked-prefill` | `extra_args` | on/off | model support | restart | yes |
| `long_prefill_token_threshold` | `--long-prefill-token-threshold` | `extra_args` | 0 .. 10485760 | 0 (no cap) | restart | yes |
| `async_scheduling` | `--async-scheduling` | `extra_args` | on/off | auto | restart | yes |
| `tensor_parallel_size` | `--tensor-parallel-size` | `extra_args` | 1 .. 64 | 1 | restart | yes |
| `pipeline_parallel_size` | `--pipeline-parallel-size` | `extra_args` | 1 .. 64 | 1 | restart | yes |
| `data_parallel_size` | `--data-parallel-size` | `extra_args` | 1 .. 64 | 1 | restart | yes |
| `enable_expert_parallel` | `--enable-expert-parallel` | `extra_args` | flag | off | restart | yes |
| `kv_cache_dtype` | `--kv-cache-dtype` | `extra_args` | auto, bfloat16, float16, fp8, fp8_e4m3, fp8_e5m2 | auto | restart | yes |
| `enable_prefix_caching` | `--enable-prefix-caching` | `extra_args` | on/off | model support | restart | yes |
| `block_size` | `--block-size` | `extra_args` | 8, 16, 32, 64, 128 | platform | restart | yes |
| `dtype` | `--dtype` | `extra_args` | auto, half, float16, bfloat16, float, float32 | auto | restart | yes |
| `quantization` | `--quantization` | `extra_args` | awq, gptq, fp8, compressed-tensors, modelopt, modelopt_fp4, mxfp4, awq_marlin, gptq_marlin, torchao, quark, fbgemm_fp8, experts_int8, moe_wna16 | from the checkpoint | restart | yes |
| `enforce_eager` | `--enforce-eager` | `extra_args` | flag | off | restart | yes |
| `seed` | `--seed` | `extra_args` | 0 .. 4294967295 | 0 | restart | yes |
| `optimization_level` | `--optimization-level` | `extra_args` | 0, 1, 2, 3 | 2 | restart | yes |
| `enable_auto_tool_choice` | `--enable-auto-tool-choice` | `extra_args` | flag | off | restart | yes |
| `tool_call_parser` | `--tool-call-parser` | `extra_args` | pattern | none | restart | yes |
| `reasoning_parser` | `--reasoning-parser` | `extra_args` | pattern | none | restart | yes |
| `max_logprobs` | `--max-logprobs` | `extra_args` | -1 .. 1024 | 20 | restart | yes |
| `spec_method` | `--speculative-config.method` | `extra_args` | ngram, suffix, mtp | off | restart | **unverified** |
| `spec_tokens` | `--speculative-config.num_speculative_tokens` | `extra_args` | 1 .. 64 | method default | restart | **unverified** |

### ollama (11 typed parameters)

Reference: <https://github.com/ollama/ollama/blob/v0.40.22/envconfig/config.go>

| Key | Flag / variable | Stored in | Range / choices | Default | Restart | Verified |
|---|---|---|---|---|---|---|
| `keep_alive` | `-` | `keep_alive` | pattern | 5m | restart | yes |
| `max_loaded_models` | `-` | `max_loaded_models` | 1 .. 32 | 3 x GPUs (local-ai: 2) | restart | yes |
| `num_parallel` | `OLLAMA_NUM_PARALLEL` | `env` | 0 .. 64 | 0 (backend: 1) | restart | yes |
| `max_queue` | `OLLAMA_MAX_QUEUE` | `env` | 1 .. 100000 | 512 | restart | yes |
| `context_length` | `OLLAMA_CONTEXT_LENGTH` | `env` | 256 .. 4194304 | 0 (4k/32k/256k by VRAM) | restart | yes |
| `flash_attention` | `OLLAMA_FLASH_ATTENTION` | `env` | 1, 0 | auto | restart | yes |
| `kv_cache_type` | `OLLAMA_KV_CACHE_TYPE` | `env` | f16, q8_0, q4_0 | f16 | restart | yes |
| `sched_spread` | `OLLAMA_SCHED_SPREAD` | `env` | 1, 0 | 0 | restart | yes |
| `gpu_overhead` | `OLLAMA_GPU_OVERHEAD` | `env` | 0 .. 1099511627776 | 0 | restart | yes |
| `load_timeout` | `OLLAMA_LOAD_TIMEOUT` | `env` | pattern | 5m | restart | yes |
| `noprune` | `OLLAMA_NOPRUNE` | `env` | 1, 0 | 0 | restart | yes |

Not exposed as typed fields (and why): `--host`/`--port`/`--api-key*`/`--models-dir`/
`--model`, vLLM `--served-model-name`/`--download-dir`/`--trust-remote-code` and every
flag in `FORBIDDEN_FLAGS` (owned by the installer or security policy: changing them would
break routing, authentication or the supply-chain policy); `OLLAMA_HOST`,
`OLLAMA_ORIGINS`, `OLLAMA_MODELS`, `OLLAMA_NO_CLOUD` (managed by the installer).
`--tensor-split` style per-GPU lists are reachable through raw arguments only (free-form,
validated by the allow-list).

## Model presets (`ai-policy.yaml: presets`)

| Key | Range | Mapping (OpenAI dialect) | Console | Restart |
|---|---|---|---|---|
| `temperature` | 0 .. 2 | `temperature` | yes | no (hot reload) |
| `top_p` / `min_p` / `typical_p` | 0 .. 1 | `top_p`; `min_p` (llama.cpp, vLLM); `typical_p` (llama.cpp) | yes | no |
| `top_k` | 0 .. 1000 | `top_k` (llama.cpp, vLLM; Anthropic `top_k`) | yes | no |
| `repeat_penalty` | 0 .. 2 | `repeat_penalty` (llama.cpp), `repetition_penalty` (vLLM) | yes | no |
| `presence_penalty` / `frequency_penalty` | -2 .. 2 | same names | yes | no |
| `max_tokens` | 1 .. 1 048 576 | `max_tokens` (default when the client sends none) | yes | no |
| `stop` | up to 8 strings | `stop` / `stop_sequences` | yes | no |
| `seed` | integer | `seed` | yes | no |
| `system_prompt` | 8000 characters | prepended system message (enforced = always first) | yes | no |
| `reasoning_effort` | none .. max | `reasoning_effort` | yes | no |
| `reasoning_budget` | tokens | `thinking_token_budget` (vLLM) | yes | no |
| `tools_enabled` | bool | `false` removes `tools`/`tool_choice` | yes | no |
| `context_length` | 256 .. 4 194 304 | prompt larger than this (estimated) is refused with 400 | yes | no |
| `enforce` | list of the keys above | enforced keys override client values | yes | no |

Ollama's OpenAI endpoint ignores sampling keys outside the common set: they are not sent.

## Routing and limits

| Key | File | Validation | Console | Restart |
|---|---|---|---|---|
| `api_front.model_map` (aliases) | `config.yaml` or `api-front.yaml` (where already set) | names ≤ 200 chars, fnmatch allowed | Routing & limits | `local-ai-api` |
| `clients.default_model` | `config.yaml` | string | Routing & limits | none (client configs) |
| `routing.disabled_models` | `ai-policy.yaml` | list | Routing & limits | no (hot reload) |
| `limits.per_token` / `per_user` (`requests_per_minute`, `tokens_per_minute`, `max_concurrent`) | `ai-policy.yaml` | ≥ 0 | yes | no |
| `limits.groups` / `users` / `tokens` (same rule) | `ai-policy.yaml` | ≥ 0 | yes | no |
| `limits.max_input_tokens` / `max_output_tokens` | `ai-policy.yaml` | 0 .. 10 M | yes | no |
| `limits.models.<m>` (`max_concurrent`, `queue_length`, `queue_timeout_seconds`) | `ai-policy.yaml` | ≥ 0, timeout ≤ 3600 s | yes | no |
| `api_front.rate_per_minute` / `rate_burst` / `max_concurrent_streams` | `config.yaml` / `api-front.yaml` | see `apifront/config.py` | yes | `local-ai-api` |
| `api_front.max_body_bytes` | idem | 64 KiB .. 1 GiB | yes (MiB) | `local-ai-api` |
| `api_front.connect_timeout` / `read_timeout` / `write_timeout` | idem | > 0, ≤ 120 / 86400 / 3600 s | yes | `local-ai-api` |
| `api_front.allowed_hosts`, `token_scopes`, `upstreams`, `refresh_seconds`, `access_log*`, `bind`, `internal_port`, `accept_bootstrap_token` | idem | idem | no (CLI/IaC) | `local-ai-api` |

Limits are in-memory per API front process (single process today); a restart resets the
counters. Requests over a quota get `429` with `Retry-After`.

## Other settings (`config.yaml`)

| Section | Keys | Console | Notes |
|---|---|---|---|
| `runtimes.*` | `enabled`, `version`, `host`, `port`, `install_method`, `backend`, `default` | no (CLI/IaC; installer re-renders units) | ports and versions change unit files and firewall rules: `local-ai install` |
| `runtimes.*` | `models_max`, `gpu_memory_utilization`, `max_loaded_models`, `keep_alive`, `extra_args`, `env` | Runtime parameters (+ the older Runtimes > configuration page) | restart |
| `models` | `selected` | Models page (install, switch) | |
| `models` | `hf_endpoint`, `min_free_disk_gib`, `vram_safety_margin` | no (CLI/IaC) | margin used by the memory planner |
| `server` | all | no | installer: service account, ports, TLS |
| `monitoring` | all | no | installer: `local-ai monitoring` |
| `security` | all | no | security policy: deliberately not one click away |
| `clients` | `default_model` | Routing & limits | `base_url`, `max_context_tokens`: CLI/IaC |
| `web` | all | Settings page shows them; certificates page for TLS checks | console's own settings need a restart of the console itself |
| `firewall` | all | no | `local-ai firewall apply` (timed confirmation, cannot be done safely from a web session) |
| `chat` | all | Chat users pages (users/groups); settings: CLI/IaC | owned by the chat service |

## Host tuning

Proposals of `tuning/` (`local-ai tune plan`) are listed in **Hardware > GPU live &
tuning** with risk, plan and state; apply/revert run as jobs in a journaled transaction.
Tuning choices are not stored in `config.yaml`: the IaC path is
`local-ai tune apply --profile <safe|balanced|max> --include/--exclude <ids>` (idempotent:
already applied items are skipped) and `local-ai tune status` for drift.

## Unverified facts

- vLLM `--speculative-config.method` / `.num_speculative_tokens` dotted form: the JSON form
  is documented; the dotted form follows the generic `--<dict>.<key>` CLI rule of
  v0.35.0 but was not tested against a running server.
- Default of `OLLAMA_CONTEXT_LENGTH` (4k/32k/256k depending on VRAM) comes from the FAQ, not
  from code.
- GPU memory estimates (planner, impact preview) are estimates: KV per token and runtime
  overhead are modeled, not measured.
