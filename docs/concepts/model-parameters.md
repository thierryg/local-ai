# Model parameters and their effects

| | |
|---|---|
| Scope | Every generation and serving parameter a user or operator can change, in detail: what it does, the effect of low and high values, recommended values per use case, interactions, and **where to set it in this project**; plus the phenomena these parameters influence (hallucination, repetition, truncation, non-determinism, ...) and a troubleshooting table |
| Audience | End users tuning a client, operators writing presets and runtime profiles, developers |
| Checked | 2026-12-16 against llama.cpp `tools/server/README.md` (master), the project's typed catalog `src/local_ai_infra/runtimes/params.py`, `src/local_ai_infra/apifront/presets.py`, [console-coverage.md](../administration/console-coverage.md) and vendor model cards. Recommended ranges are **rules of thumb** unless a source is given |
| Related | [llm-anatomy.md §7](llm-anatomy.md#7-output-head-logits-and-sampling) (how sampling works) · [training-and-fine-tuning.md](training-and-fine-tuning.md) · [ai-console.md](../administration/ai-console.md) · [api-front.md](../administration/api-front.md) · [glossary.md](glossary.md) |

## 1. Two kinds of parameters, four places to set them

| Kind | When it applies | Changing it | Examples |
|---|---|---|---|
| **Request-time** (sampling and output) | Per request; the runtime reads it from the request body | No restart. Takes effect on the next request | temperature, top-p, max tokens, stop, JSON schema, reasoning effort |
| **Load-time** (server / engine) | When the runtime process starts and loads the model | **Restart** of the runtime unit (the console shows a restart badge; the safe-apply workflow restarts, health-checks and rolls back on failure) | context size, KV cache type, parallel slots, GPU layers, `gpu_memory_utilization` |

| Where | What it controls | How |
|---|---|---|
| **1. The client's request** | Request-time parameters for that request | Fields of the OpenAI (`/v1/chat/completions`) or Anthropic (`/v1/messages`) body, set by the client application (chat UI settings, CLI client configuration, SDK call) |
| **2. Model presets** (`/etc/local-ai/ai-policy.yaml`, `presets:`) | Request-time **defaults** per model or `fnmatch` pattern, applied by the API front; keys listed in `enforce` override the client | Console **Inference > Model presets**, `local-ai config set ai-policy.yaml:<key> <value>`, or the Ansible `config` role. Hot-reloaded within 2 s, no restart ([api-front.md](../administration/api-front.md), [console-coverage.md](../administration/console-coverage.md#model-presets-ai-policyyaml-presets)) |
| **3. Runtime parameters** (`config.yaml`, `runtimes.<rt>.extra_args` / `env` / dedicated keys) | Load-time engine parameters, typed and validated (50 for llama.cpp, 27 for vLLM, 11 for Ollama) | Console **Inference > Runtime parameters**, `local-ai config params <rt>`, `local-ai config set`, IaC. Restart ([console-coverage.md](../administration/console-coverage.md#runtime-engine-parameters)) |
| **4. Limits** (`ai-policy.yaml`, `limits:`) | Hard caps: `max_output_tokens`, `max_input_tokens`, quotas, per-model concurrency | Console **Inference > Routing & limits**. Applied after presets; always win |

Precedence for a request-time parameter, from [api-front.md](../administration/api-front.md):

```mermaid
flowchart LR
    C["Client value"] -->|"wins unless the key is enforced"| P["Preset default<br/>(ai-policy.yaml)"]
    P -->|"if neither is set"| R["Runtime default<br/>(llama.cpp / vLLM / Ollama)"]
    P --> L["Limits cap<br/>(max_output_tokens)"]
    E["Preset enforce: [key]"] -.->|"preset replaces client"| C
```

Runtime defaults differ: llama.cpp's server uses `temperature 0.8`, `top_k 40`, `top_p 0.95`,
`min_p 0.05`, `repeat_penalty 1.1` over the last 64 tokens when nothing is sent (llama.cpp
server README); vLLM and Hugging Face tooling apply the model's `generation_config.json`
where present (**vLLM behavior not re-verified for v0.35.0**). Because defaults differ per
runtime, **setting a preset per model is the reliable way to get the vendor's recommended
values** whatever the runtime.

## 2. Sampling parameters (request-time)

### 2.1 The sampling chain

At every step the model produces **logits** z₁…z_V, one per vocabulary entry. Samplers
transform this distribution, then one token is drawn:

```text
p_i = exp(z_i / T) / Σ_j exp(z_j / T)          softmax with temperature T
```

```mermaid
flowchart LR
    Z["Logits"] --> PEN["Penalties<br/>(repetition, presence,<br/>frequency, DRY, logit bias)"]
    PEN --> TR["Truncation<br/>(top-k, typical-p,<br/>top-p, min-p, XTC)"]
    TR --> T["Temperature"]
    T --> D["Draw one token<br/>(seeded RNG)"]
```

The **order matters** and differs per runtime. llama.cpp's default sampler order is
`dry → top_k → typ_p → top_p → min_p → xtc → temperature` (request field `samplers`): the
truncation filters see the *untempered* distribution and temperature only reshapes what
survives. In Hugging Face Transformers, temperature is applied first. So the same
(temperature, top-p) pair can behave slightly differently on two runtimes.

Worked example (illustrative logits for four candidate tokens):

| Token | Logit | p at T = 0.5 | p at T = 1.0 | p at T = 2.0 |
|---|---|---|---|---|
| "blue" | 2.0 | 0.842 | 0.609 | 0.434 |
| "green" | 1.0 | 0.114 | 0.224 | 0.263 |
| "red" | 0.5 | 0.042 | 0.136 | 0.205 |
| "purple" | −1.0 | 0.002 | 0.030 | 0.097 |

### 2.2 Parameter reference

Names per runtime: **llama.cpp** request fields (server README), **vLLM** OpenAI-server
fields, **Ollama** via its OpenAI `/v1` endpoint (only the common OpenAI keys are accepted
there, per `apifront/presets.py`). "Preset" = key in `ai-policy.yaml` presets.

#### Temperature

- **What**: divides the logits before softmax. T < 1 sharpens the distribution (the top
  token gains), T > 1 flattens it. T = 0 is treated as **greedy decoding** (always the top
  token).
- **Low (0–0.3)**: repeatable, conservative, terse; risk of loops with some models (Qwen3
  card: "DO NOT use greedy decoding" in thinking mode).
- **High (> 1.0)**: diverse, surprising word choice; beyond about 1.3 without min-p,
  incoherence and invented details grow (example, prompt "Name a color": T = 0 always "Blue";
  T = 1.5 may answer "Cerulean, like the sky over…" and drift).
- **Where**: request `temperature`; preset `temperature` (0–2); all runtimes.
- **Interactions**: with top-p or min-p, see §2.3.

#### Top-k

- **What**: keep only the k most probable tokens. `0` (llama.cpp) or `-1` (vLLM) disables.
- **Low (1–10)**: very constrained; k = 1 is greedy. **High (100+)**: almost no effect.
- **Typical**: 20–64 (Qwen3: 20; Gemma 4: 64, from their `generation_config.json`).
- **Where**: request `top_k`; preset `top_k` (0–1000), sent to llama.cpp and vLLM (and
  Anthropic `top_k`); **not sent to Ollama's `/v1`**.

#### Top-p (nucleus sampling)

- **What**: keep the smallest set of tokens whose cumulative probability ≥ p (Holtzman et al.,
  2019). In the table above at T = 1, p = 0.9 keeps blue + green + red (0.969).
- **Low (0.1–0.5)**: near-greedy. **High (0.95–1.0)**: little or no truncation.
- **Where**: request `top_p`; preset `top_p` (0–1); all runtimes.

#### Min-p

- **What**: keep tokens with probability ≥ min_p × p(top token) (Nguyen et al., 2024). In the
  example, min_p = 0.1 sets the cut at 0.061 and drops "purple" (0.030). It adapts: when the
  model is confident the cut is high, when it is unsure many options survive.
- **Typical**: 0.05–0.1; 0 disables (Qwen3 recommends 0). llama.cpp default 0.05.
- **Where**: request `min_p`; preset `min_p`, sent to llama.cpp and vLLM.

#### Typical-p (locally typical sampling)

- **What**: keeps tokens whose surprise (−log p) is close to the distribution's entropy
  (Meister et al., 2022). `1.0` disables. Rarely tuned.
- **Where**: request `typical_p`; preset `typical_p`, sent to **llama.cpp only**.

#### Repetition, presence and frequency penalties

| Parameter | Formula (c_j = times token j already appeared) | Default | Where |
|---|---|---|---|
| **Repetition penalty** (CTRL, Keskar et al. 2019) | if z_j > 0: z_j ← z_j / r, else z_j ← z_j × r, for tokens in the last `repeat_last_n` (llama.cpp default 64) | llama.cpp 1.1; vLLM 1.0 (off) | llama.cpp `repeat_penalty`, vLLM `repetition_penalty`; preset `repeat_penalty` (0–2) mapped to both; **not sent to Ollama `/v1`** |
| **Presence penalty** | z_j ← z_j − α_presence × [c_j > 0] | 0 | `presence_penalty` (−2 to 2), all runtimes and presets |
| **Frequency penalty** | z_j ← z_j − α_frequency × c_j | 0 | `frequency_penalty` (−2 to 2), all runtimes and presets |

- **Effect**: discourage loops and verbatim repetition. **Too high** (repetition > 1.2,
  presence > 1): the model avoids words it legitimately needs (variable names in code, the
  subject of the text, JSON keys), switches language or synonyms oddly. Qwen3's card allows
  presence 0–2 against "endless repetitions" but warns of "language mixing" at high values.
- **Code and JSON**: keep repetition at 1.0 and presence/frequency at 0.

#### DRY ("Don't Repeat Yourself")

- **What**: penalizes a token that would **extend a sequence already present** in the
  context, with a penalty `multiplier × base^(n − allowed_length)` growing exponentially with
  the repeated length n. Targets multi-token loops without penalizing single common words.
- **Fields (llama.cpp only)**: `dry_multiplier` (0 = off; 0.8 is a common starting value),
  `dry_base` (1.75), `dry_allowed_length` (2), `dry_penalty_last_n`, `dry_sequence_breakers`.
- **Use**: creative writing and long chat. Avoid for code (repeated boilerplate is normal).
- **Where**: request fields or a per-model preset (console AI → Presets, "Repetition control";
  keys `dry_*`, also in the "creative" profile). llama.cpp only: not in vLLM or Ollama `/v1`.
  The API front forwards these fields unchanged (tested).

#### XTC ("Exclude Top Choices")

- **What**: with probability `xtc_probability`, removes **all** tokens above
  `xtc_threshold` except the least likely of them, forcing less predictable choices.
- **Fields (llama.cpp only)**: `xtc_probability` (0 = off), `xtc_threshold` (0.1; > 0.5
  disables).
- **Use**: creative writing only. It lowers accuracy by design: never for factual Q&A,
  code or extraction.
- **Where**: request fields or a per-model preset (keys `xtc_probability`, `xtc_threshold`).

#### Mirostat

- **What**: adaptive sampler that adjusts truncation at every step to keep the text's
  **surprise** (perplexity) near a target τ (Basu et al., 2020).
- **Fields (llama.cpp)**: `mirostat` (0 off, 1, 2), `mirostat_tau` (5.0), `mirostat_eta`
  (0.1). When enabled, llama.cpp ignores the other truncation samplers (**per its CLI
  documentation; not re-checked on 2026-12-16**). Largely superseded by min-p in practice.
- **Where**: request fields or a per-model preset (keys `mirostat`, `mirostat_tau`, `mirostat_eta`).

#### Logit bias

- **What**: adds a fixed value to chosen tokens' logits; `-100` (OpenAI) or `false`
  (llama.cpp) bans a token. Token ids are tokenizer-specific, so a bias written for one
  model is wrong for another; llama.cpp also accepts strings.
- **Use**: ban a word or marker, force a yes/no vocabulary for classifiers.
- **Where**: request `logit_bias` (llama.cpp, vLLM; Ollama `/v1` support **unverified**) or a
  per-model preset (at most 64 entries, values -100..100).

#### Seed and determinism

- **What**: initializes the random generator, so the same request can produce the same
  tokens. llama.cpp default `-1` (random); preset `seed`; vLLM also has a server-level
  `--seed` (runtime parameter `seed`).
- **Limits**: a seed gives reproducibility only with the same model file, runtime version,
  hardware, parameters **and batch size**. GPU kernels are usually deterministic run to run
  but not *batch-invariant*: their numerical result depends on the batch size, and server
  load changes the batch size, so concurrent traffic changes results even at temperature 0
  (He / Thinking Machines Lab, 2025-09-10); llama.cpp warns that `cache_prompt` (prefix reuse, on by default)
  "can cause nondeterministic results" for the same reason. For audits, log the output, do not
  rely on regenerating it.

#### Stop sequences

- **What**: strings that end generation; not included in the output (llama.cpp README).
- **Use**: end-of-record markers in extraction, few-shot formats. The chat template's own end
  token already stops normal chat; a wrong stop string truncates valid answers.
- **Where**: request `stop` (OpenAI) / `stop_sequences` (Anthropic); preset `stop` (up to 8).

#### Max tokens

- **What**: maximum **generated** tokens (OpenAI `max_tokens` / `max_completion_tokens`,
  llama.cpp `n_predict`, Anthropic `max_tokens`). It does not reduce the prompt.
- **Too low**: answers cut mid-sentence (`finish_reason: "length"`); reasoning models may
  spend the whole budget thinking and return **no answer**. **Too high**: only a risk of long
  runaway outputs and quota use.
- **Where**: request; preset `max_tokens` (default when the client sends none); limit
  `limits.max_output_tokens` (hard cap, always wins); llama.cpp runtime parameter `n_predict`
  (server-wide cap).

### 2.3 Interactions

| Combination | Effect | Advice |
|---|---|---|
| **Temperature × top-p** | Both reduce randomness; stacking low values makes output near-greedy. OpenAI's API guidance is to change one or the other, not both | Pick a temperature, keep top-p at the vendor value (0.8–0.95) |
| **Temperature × min-p** | In llama.cpp, min-p truncates before temperature, so a high temperature only reshapes the plausible tokens: this is what makes T = 1.0–1.5 usable for creative text | For creative work: min-p 0.05–0.1 with T 1.0–1.2 |
| **Top-k × min-p** | Top-k is a fixed cap, min-p an adaptive cut; with both, the stricter wins per step | Use min-p alone, or the vendor's top-k with min-p 0 |
| **Repetition × presence × frequency** | Penalties add up; three moderate penalties act like one strong one | Use one: repetition (llama.cpp style) **or** presence (OpenAI style) |
| **DRY × repetition penalty** | Overlapping goals | With DRY on, set repetition to 1.0 |
| **XTC × low temperature** | Contradictory | XTC only with creative settings |
| **Structured output × sampling** | The grammar masks invalid tokens; sampling still chooses among valid ones | Temperature 0–0.3 for extraction even with a schema |
| **Reasoning model × low temperature** | Greedy decoding can loop inside the reasoning trace | Use the vendor values (around T 0.6, top-p 0.95) |

### 2.4 Recommended starting points per use case

Rules of thumb **(estimates; vendor values in §2.5 take precedence for their models)**:

| Use case | temperature | top-p | min-p | Penalties | Other |
|---|---|---|---|---|---|
| **Code** (completion, edits, agents) | 0.0–0.3 (non-reasoning) | 0.9–1.0 | 0–0.05 | none (1.0 / 0) | Large `max_tokens` for agents; tool calling on |
| **Factual Q&A, RAG** | 0.0–0.3 | 0.9 | 0.05 | none | Citations requested in the system prompt; low max tokens |
| **Extraction, classification, JSON** | 0 | 1.0 | 0 | none | JSON schema / grammar (§3.1); stop sequences |
| **General chat** | 0.6–0.8 | 0.9–0.95 | 0.05 | presence 0–0.5 if repetitive | |
| **Creative writing, brainstorming** | 0.9–1.2 | 0.95–1.0 | 0.05–0.1 | DRY 0.8 (llama.cpp) | XTC optional |
| **Reasoning models** (thinking on) | Vendor value, typically 0.6 | 0.95 | 0 | presence 0–1.5 against loops (Qwen) | `max_tokens` ≥ 8k–32k; never greedy |
| **Translation** | 0.1–0.3 | 0.9 | 0.05 | none | |

### 2.5 Vendor recommendations (sourced)

| Model | Recommended sampling | Source (checked 2026-12-16) |
|---|---|---|
| **Qwen3** (thinking mode) | temperature 0.6, top-p 0.95, top-k 20, min-p 0; "DO NOT use greedy decoding"; presence penalty 0–2 against endless repetitions | Qwen3-8B model card and `generation_config.json` |
| **Qwen3** (non-thinking) | temperature 0.7, top-p 0.8, top-k 20, min-p 0 | Qwen3-8B model card |
| **DeepSeek-R1** | temperature 0.5–0.7 (0.6 recommended), top-p 0.95; **no system prompt**: put all instructions in the user prompt | DeepSeek-R1 model card and `generation_config.json` |
| **Mistral Small 3.2** | temperature 0.15 | `generation_config.json` of Mistral-Small-3.2-24B-Instruct-2506 |
| **Gemma 4** (31B-it) | temperature 1.0, top-k 64, top-p 0.95 | `generation_config.json` of google/gemma-4-31B-it |
| **gpt-oss** | No sampling values in `generation_config.json`; reasoning level (low/medium/high) set in the system prompt, for example "Reasoning: high" | gpt-oss-20b model card |
| **Llama 3.1 Instruct** | Commonly cited temperature 0.6, top-p 0.9 | **Unverified**: the repo is gated and its `generation_config.json` could not be read |

Newer families (Qwen3.5 and later, DeepSeek V4, ...) publish their own values: read the
model card before writing a preset. A preset per model pattern (for example `"qwen3-*"`)
carries these values to every client.

## 3. Output control (request-time, with load-time prerequisites)

### 3.1 Structured output (JSON, schemas, grammars)

- **What**: constrained decoding masks every token that would violate a grammar, so the
  output is guaranteed to parse ([llm-anatomy.md §13](llm-anatomy.md#13-tool-calling-and-structured-output)).
  It guarantees **syntax, not truth**: values can still be wrong or invented.
- **llama.cpp**: `response_format` `{"type":"json_object"}` or `{"type":"json_schema", ...}`
  (the OpenAI wrapper form is accepted), or native `json_schema` / `grammar` (GBNF) fields.
- **vLLM**: `response_format` with a JSON schema; vLLM also has engine-specific structured
  output options whose names changed across releases (**check the v0.35.0 documentation;
  unverified here**).
- **Ollama**: `format` in its native API; `response_format` on `/v1` (**unverified for
  v0.40.22**).
- **Where in the project**: request only (no preset key). Combine with temperature 0.
- **Pitfalls**: very complex schemas slow generation; a model not trained on the schema's
  language may fill fields poorly; describe each field in the prompt as well.

### 3.2 Tool calling

- **What**: the client sends `tools` and optionally `tool_choice` (`auto`, `none`,
  `required`, or a named function); the model answers with `tool_calls`.
- **Load-time prerequisites**: llama.cpp `--jinja` (runtime parameter `jinja`, on by default)
  and a chat template that supports tools (`chat_template` parameter to override); vLLM
  `--enable-auto-tool-choice` plus a family-specific `--tool-call-parser`
  (runtime parameters `enable_auto_tool_choice`, `tool_call_parser`).
- **Preset**: `tools_enabled: false` strips `tools`/`tool_choice` for a model that handles
  them badly.
- **Sampling**: temperature 0–0.3 for reliable arguments.

### 3.3 Reasoning effort and thinking budget

| Control | Effect | Where |
|---|---|---|
| `reasoning_effort` (none … max) | Asks the model for shorter or longer reasoning (gpt-oss, Mistral Small 4, models whose template supports it) | Request; preset `reasoning_effort`; llama.cpp server default `--reasoning-effort` (runtime parameter `reasoning_effort`) |
| Thinking budget | Hard cap on reasoning tokens | Preset `reasoning_budget` → vLLM `thinking_token_budget`; llama.cpp `--reasoning-budget` (runtime parameter; `-1` unlimited) |
| Thinking on/off | Enables or disables the trace for hybrid models | llama.cpp `--reasoning` (on/off/auto); per request `chat_template_kwargs: {"enable_thinking": false}` (llama.cpp, Qwen-style templates) |
| Trace format | Returns the trace in `reasoning_content` or inline | llama.cpp `--reasoning-format`; vLLM `--reasoning-parser` (runtime parameter `reasoning_parser`) |

More effort usually means better answers on hard problems, at the cost of latency and output
tokens (quota). For simple chat, low effort or thinking off is faster and often as good.

## 4. Context and memory (load-time)

All of these need a runtime restart. Memory effects can be previewed with
`local-ai models inspect ID --context N --parallel B` and the console's Memory planner
([catalog.md §4](../models/catalog.md#4-memory-estimator-d-10),
[llm-anatomy.md §8](llm-anatomy.md#8-context-window-and-kv-cache)).

| Concept | What it does; effect of low/high | llama.cpp | vLLM | Ollama |
|---|---|---|---|---|
| **Context length** | Max tokens per sequence. Higher = longer documents and conversations, **more KV memory** (linear), slower prefill on long prompts. Too low = context overflow (§6.4) | `ctx_size` (`--ctx-size`; 0 = model's trained context). **Shared by the slots**: each of N slots gets ctx-size / N | `max_model_len` | `context_length` (`OLLAMA_CONTEXT_LENGTH`; default depends on VRAM per Ollama FAQ, unverified in code) |
| Admission check | Refuses prompts larger than a value before they reach the runtime (400) | Preset `context_length` | same | same |
| **RoPE scaling** | Extends context beyond the trained length (YaRN, linear). Only for models documented to support it; otherwise quality collapses past the trained length | `rope_scaling`, `rope_scale`, `rope_freq_base`, `rope_freq_scale`, `yarn_orig_ctx` | from the model config | from the model |
| **KV cache type** | f16 baseline; q8_0 / fp8 halves KV memory with a small quality cost; q4_0 quarters it with a noticeable cost on long contexts **(estimate)** | `cache_type_k`, `cache_type_v` (f32 … q5_1) | `kv_cache_dtype` (auto, fp8, fp8_e4m3, fp8_e5m2, ...) | `kv_cache_type` (`OLLAMA_KV_CACHE_TYPE`: f16, q8_0, q4_0; needs flash attention) |
| **Parallel slots / concurrency** | Sequences served at once. Higher = more throughput and less queueing, more KV memory, slower per-user decode | `parallel` (`--parallel`, -1 auto), `kv_unified`, `cont_batching` | `max_num_seqs` | `num_parallel` (`OLLAMA_NUM_PARALLEL`), `max_queue` |
| **Batch / ubatch** | Tokens processed per step during prefill. Larger = faster long prompts, bigger compute buffers | `batch_size` (2048), `ubatch_size` (512) | `max_num_batched_tokens`, `enable_chunked_prefill`, `long_prefill_token_threshold` | — |
| **Flash attention** | Exact, memory-efficient attention kernel. On = less memory, faster long contexts; required by quantized KV in llama.cpp and Ollama | `flash_attn` (on/off/auto) | built in | `flash_attention` (`OLLAMA_FLASH_ATTENTION`) |
| **GPU layers / offload** | How many layers run on the GPU. All = fastest; partial = model larger than VRAM runs, much slower (CPU memory bandwidth) | `n_gpu_layers` (number, all, auto), `fit`, `fit_target` (MiB margin, default 1024) | `cpu_offload_gb`, `kv_offloading_size` | automatic; `gpu_overhead` |
| **Multi-GPU split** | Spreads one model over several GPUs | `split_mode` (none, layer, row, tensor), `tensor_split`, `main_gpu` | `tensor_parallel_size`, `pipeline_parallel_size`, `data_parallel_size`, `enable_expert_parallel` | `sched_spread` |
| **GPU memory budget** | vLLM pre-allocates this fraction of VRAM for weights + KV blocks. Higher = more concurrent context; too high = out-of-memory with other GPU users | — | `gpu_memory_utilization` (0.90 in local-ai) | — |
| **Prefix caching** | Reuses KV of identical prompt prefixes (system prompt, documents). Faster TTFT for repeated prefixes; slight non-determinism | `cache_reuse`, `cache_ram`, `slot_prompt_similarity`; per request `cache_prompt` (default true) | `enable_prefix_caching` | automatic |
| **Context shift** | When a conversation exceeds the context, discard old tokens instead of failing. Silent loss of early instructions | `context_shift` (off by default) | — (request fails) | runtime-managed |
| **mmap / mlock** | mmap maps the file (fast start, OS may page out); mlock pins it in RAM (no paging, needs memory limits) | `load_mode` (auto, none, mmap, mlock, mmap+mlock, dio) | — | — |
| **Threads** | CPU threads for generation and prompt processing; matter for CPU or partial offload. Above the number of physical cores, usually slower | `threads`, `threads_batch`, `threads_http`, `numa` | — | — |
| **Speculative decoding** | Draft tokens verified by the main model; faster decode on predictable text, same output distribution | `model_draft`, `spec_type`, `draft_max`, `draft_min`, `draft_p_min`, `n_gpu_layers_draft` | `spec_method`, `spec_tokens` (dotted flags, **unverified**) | — |
| **Models in memory** | How many models stay loaded | `models_max` (router LRU, default 4) | one model per unit | `max_loaded_models`, `keep_alive` |

Typed names above are the keys of `runtimes/params.py`; flags and defaults are listed with
their sources in [console-coverage.md](../administration/console-coverage.md#runtime-engine-parameters).
The installer's tuning profile proposes values from the hardware inventory
([performance-tuning.md](../administration/performance-tuning.md#runtime-parameters-local-ai-tune-runtime-profile)).

## 5. Model choice factors

| Factor | Effect | Guidance |
|---|---|---|
| **Parameter count** | More parameters: more knowledge and better reasoning, more memory, slower decode | Pick the largest model that fits with the context and concurrency you need |
| **Quantization level** | Fewer bits: less memory and faster decode, some quality loss | See the measured table below |
| **MoE: total vs active** | Memory follows total parameters; speed follows active parameters | An MoE "35B-A3B" needs 35B-class memory but decodes like a 3B model; good when VRAM is ample and speed matters |
| **Context window** | Larger windows cost KV memory per token and per slot; effective use degrades well before the advertised limit | Size the context to real needs (8–32k for chat, larger for code agents and long documents) |
| **Specialization** | Code, vision, embedding and reasoning models beat general models on their task | Use the catalog categories ([taxonomy](model-taxonomy.md)) |
| **License** | Some licenses restrict use | [licenses.md](../research/licenses.md) |

Measured quantization impact for Llama-3-8B, from the help table of llama.cpp's
`llama-quantize` (`tools/quantize/quantize.cpp`, master, read 2026-12-16; perplexity increase
on the maintainers' test text, lower is better; file sizes as printed):

| Quantization | File size | Perplexity increase vs F16 |
|---|---|---|
| Q8_0 | 7.96 GB | +0.0026 |
| Q6_K | 6.14 GB | +0.0217 |
| Q5_K_M | 5.33 GB | +0.0569 |
| Q4_K_M | 4.58 GB | +0.1754 |
| Q4_K_S | 4.37 GB | +0.2689 |
| Q4_0 | 4.34 GB | +0.4685 |
| Q3_K_M | 3.74 GB | +0.6569 |
| Q2_K | 2.96 GB | +3.5199 |

Perplexity is a proxy: small perplexity changes can hide larger drops on reasoning, math,
code and non-English text. Measure on your own tasks.

## 6. Phenomena and what influences them

### 6.1 Hallucination

**What**: fluent, confident output that is false or not supported by the sources: invented
facts, citations, API functions, package names, numbers.

**Causes**:

- The model is trained to produce *plausible continuations*, not to check facts; rare facts
  are stored weakly.
- Training and evaluation reward guessing over abstaining: a benchmark that scores "I don't
  know" as wrong teaches models to guess (Kalai et al., 2025).
- Missing or wrong context (no retrieval, retrieval of the wrong passage, truncated context).
- Pressure from the prompt (a leading question, a demand for a citation that does not exist).
- Quantization or a wrong chat template degrading the model.

**Why temperature is not the whole story**: lowering temperature makes the model choose its
most probable continuation, but if the model "believes" something false, greedy decoding
states it consistently. Temperature reduces *random* errors, not *systematic* ones.

**Mitigations**, roughly in order of effect:

| Mitigation | How | Where in the project |
|---|---|---|
| Give the facts (RAG) and require citations | Retrieve passages; instruct "answer only from the sources, cite them, say if the answer is not there" | RAG in the front ends; system prompt in a preset |
| Lower temperature for factual tasks | 0–0.3 | Preset `temperature` per model |
| Constrain the output | JSON schema with an explicit `"unknown"` option; enumerations | Request `response_format` |
| Allow and reward abstention | "If unsure, say so" in the system prompt; evaluate abstention as acceptable | Preset `system_prompt` (enforced if needed) |
| Verify | Check generated code by running tests, check citations against sources, cross-check with a second model or tool | Client side, agents |
| Choose a better or larger model, less aggressive quantization | | Catalog, `models switch` |
| Evaluate | Track a hallucination rate on a test set after each model or preset change | [training-and-fine-tuning.md §8.2](training-and-fine-tuning.md#82-evaluation) |
| Refusal/abstention training | Fine-tune with examples where the right answer is "I don't know" | [training-and-fine-tuning.md §5](training-and-fine-tuning.md#5-data-preparation) |

### 6.2 Repetition loops

**Symptom**: the same sentence or token pattern repeats until `max_tokens`. **Causes**: greedy
or very low temperature (especially reasoning models), a wrong chat template, a small or
heavily quantized model, a context filled by its own output. **Fixes**: vendor sampling values
(§2.5), presence penalty 0.5–1.5 or DRY, check the template, a higher-bit quant.

### 6.3 Truncation

**Symptom**: the answer stops mid-sentence; `finish_reason` is `length`. **Cause**:
`max_tokens` (request, preset or `limits.max_output_tokens`) or llama.cpp `n_predict`; for
reasoning models, the trace consumed the budget. **Fix**: raise `max_tokens`, lower
reasoning effort, or set a thinking budget smaller than `max_tokens`.

### 6.4 Context overflow and "lost in the middle"

- **Overflow**: prompt + output exceed the context. Depending on configuration the request
  fails (400 from the API front's `context_length` check or from the runtime) or old tokens
  are silently dropped (llama.cpp `context_shift`, client-side history trimming), which loses
  the system prompt or early instructions. Remember that each llama.cpp slot gets
  ctx-size / N.
- **Lost in the middle**: even within the window, models use information at the beginning
  and end of a long context better than in the middle (Liu et al., 2023). Put key
  instructions at the start and the question at the end; retrieve fewer, better passages.

### 6.5 Prompt injection

Untrusted text (a web page, a document, a tool result) contains instructions that the model
follows. **No sampling parameter prevents it.** Mitigations are architectural: least-privilege
tools, confirmation for side effects, separating untrusted content, output validation
([ai-landscape.md §5](ai-landscape.md#5-safety-security-and-alignment)). An enforced preset
`system_prompt` helps consistency but is not a security boundary.

### 6.6 Sycophancy

**What**: the model agrees with the user, changes a correct answer when challenged, or
flatters, because preference training rewards answers people like (Sharma et al., 2023;
OpenAI rolled back a GPT-4o update for this in April 2025). **Mitigations**: neutral
questions ("is X correct?" rather than "X is correct, right?"), a system prompt asking for
critical assessment, temperature does not help much, evaluate with adversarial follow-ups.

### 6.7 Non-determinism

Same request, different output, even at temperature 0: the batch size varies with server
load and kernels are not batch-invariant, prefix-cache reuse changes the computation path
(§2.2 "Seed and determinism"). For reproducibility in
tests: one request at a time, fixed seed, `cache_prompt: false` (llama.cpp), same runtime
build.

### 6.8 Quantization degradation

**Symptoms**: more factual slips, broken code or math, language mixing, loops, especially below
4 bits or on small models. **Fix**: a higher quant (Q5_K_M, Q6_K, Q8_0), an imatrix-based quant,
or a smaller model at a higher quant; KV cache back to f16 if q4_0 is used (§5 table).

### 6.9 Chat-template mismatch

**Symptoms**: the model ignores the system prompt, talks to itself, prints role markers like
`assistant`, never stops, tool calls arrive as plain text. **Causes**: a GGUF with a wrong or
missing template, `--jinja` off, a fine-tune trained with a different template, a client
using the legacy `/v1/completions` endpoint with its own formatting. **Fix**: keep `jinja` on,
override with `chat_template` if needed, re-convert with the correct tokenizer files
([training-and-fine-tuning.md §9](training-and-fine-tuning.md#9-pitfalls)).

## 7. Prompting vs RAG vs fine-tuning, and what each does to the parameters

| Need | Prompting / presets | RAG | Fine-tuning |
|---|---|---|---|
| Output format, tone, language | **First choice**: system prompt + examples; enforce via preset | — | If prompting is not consistent enough at scale |
| Private or changing knowledge | Paste it in (small amounts) | **First choice** | Not recommended (slow to learn facts, can increase hallucination) |
| A new skill, domain jargon, a niche format | Few-shot may suffice | Partial | **First choice** |
| Smaller, cheaper model with big-model quality on one task | — | — | Distillation |
| Effect on parameters | Sampling defaults stay the vendor's | Lower temperature (0–0.3); larger context; more prefill per request (TTFT); prefix caching helps | A fine-tuned model **may need new sampling defaults** (narrower distribution: lower temperatures can loop; re-tune on the eval set); same chat template as training; quantize and re-evaluate |
| Cost | None | Embedding model, index, longer prompts | Training hardware and data work ([training-and-fine-tuning.md §6](training-and-fine-tuning.md#6-hardware-estimates)) |

## 8. Troubleshooting: symptom → probable parameter → fix

| Symptom | Probable parameter or cause | Fix |
|---|---|---|
| Same answer every time, robotic, sometimes loops | temperature 0 / very low; greedy on a reasoning model | Vendor values (T ≈ 0.6–0.7, top-p 0.8–0.95) in a preset |
| Rambling, incoherent, invented details | temperature too high; top-p 1.0 with no min-p; XTC on | T 0.6–0.8, min-p 0.05, XTC off |
| Repeats a phrase until the limit | Greedy decoding, missing penalties, wrong template, low-bit quant | Presence 0.5–1.5 or DRY; check template; higher quant |
| Odd synonyms, language switches, broken code identifiers | Repetition / presence / frequency penalties too high | Repetition 1.0–1.05, presence 0 for code |
| Answer cut mid-sentence (`finish_reason: length`) | `max_tokens`, `limits.max_output_tokens`, `n_predict` | Raise the right one; check the limit cap |
| Reasoning model returns only thinking, no answer | `max_tokens` exhausted by the trace | Raise `max_tokens`; `reasoning_effort` low; `reasoning_budget` |
| 400 "too large" before the model runs | Preset `context_length` or `limits.max_input_tokens` | Raise them, or shorten the prompt / retrieve fewer passages |
| Model forgets early instructions in long chats | Context overflow with `context_shift` or client trimming; lost in the middle | Larger `ctx_size` per slot (or fewer slots); summarize history; repeat key rules |
| Out of memory at load, or runtime fails health check after a change | `ctx_size`/`max_model_len` × slots too large; `gpu_memory_utilization` too high; `n_gpu_layers` all on a too-small GPU | `local-ai models inspect --context --parallel`; KV q8_0; fewer slots; lower quant; the switch rolls back automatically |
| Slow first token on long prompts | Prefill: small `ubatch_size`/`batch_size`; flash attention off; partial CPU offload | Raise batch sizes; `flash_attn` on; more layers on GPU; prefix caching for repeated prefixes |
| Slow generation (tokens/s) | Memory bandwidth: model partly on CPU, too large, too many concurrent slots | All layers on GPU, lower quant or MoE model, fewer slots |
| Different answers for the same request at T = 0 | Batching, prefix cache, no seed | Seed + single request + `cache_prompt: false` for tests; accept in production |
| Invalid JSON | No constrained decoding | `response_format` with a JSON schema; T 0 |
| Tool calls printed as text | Template without tools; vLLM tool parser missing; `tools_enabled: false` in the preset | `jinja` on / correct `chat_template`; `enable_auto_tool_choice` + `tool_call_parser`; check preset |
| Ignores the system prompt; prints role tags | Chat-template mismatch; DeepSeek-R1 (advises no system prompt) | Fix template; move instructions into the user message for R1 |
| Agrees with whatever the user says | Sycophancy | Neutral prompts; critical-review system prompt; evaluate |
| Confident false facts | Hallucination | RAG with citations; low T; abstention allowed; verify (§6.1) |
| A sampling key has no effect on Ollama | Ollama `/v1` ignores `top_k`, `repeat_penalty` (not sent by the API front) | Use a llama.cpp-served model, or Ollama's native options (outside the API front) |
| DRY / XTC / Mirostat defaults wanted for every client | Not set in the model's preset | Set them in the preset (console AI → Presets) or apply the "creative" profile (llama.cpp only) |

## Sources

All checked 2026-12-16 unless noted.

- llama.cpp server README (request fields and defaults: `temperature` 0.8, `top_k` 40, `top_p` 0.95, `min_p` 0.05, `repeat_penalty` 1.1, `repeat_last_n` 64, DRY, XTC, Mirostat, `logit_bias`, `json_schema`, `grammar`, `response_format`, `cache_prompt` non-determinism note, `samplers` order, `chat_template_kwargs`), master. https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md
- llama.cpp `tools/quantize/quantize.cpp` (perplexity increase per quantization, Llama-3-8B), master. https://github.com/ggml-org/llama.cpp/blob/master/tools/quantize/quantize.cpp
- Project: `src/local_ai_infra/runtimes/params.py`, `src/local_ai_infra/apifront/presets.py`, [console-coverage.md](../administration/console-coverage.md) (flags verified 2026-12-15 against llama.cpp b12977, vLLM v0.35.0, Ollama v0.40.22), [api-front.md](../administration/api-front.md), [ai-console.md](../administration/ai-console.md).
- Qwen, Qwen3-8B model card ("Best Practices") and `generation_config.json`. https://huggingface.co/Qwen/Qwen3-8B
- DeepSeek-AI, DeepSeek-R1 model card ("Usage Recommendations") and `generation_config.json`. https://huggingface.co/deepseek-ai/DeepSeek-R1
- Mistral AI, Mistral-Small-3.2-24B-Instruct-2506 `generation_config.json`. https://huggingface.co/mistralai/Mistral-Small-3.2-24B-Instruct-2506
- Google, gemma-4-31B-it `generation_config.json`. https://huggingface.co/google/gemma-4-31B-it
- OpenAI, gpt-oss-20b model card (reasoning levels). https://huggingface.co/openai/gpt-oss-20b
- OpenAI API reference, chat completions (`temperature`, `top_p` "generally recommend altering this or temperature but not both", `presence_penalty`, `frequency_penalty`, `logit_bias`, `seed`). https://platform.openai.com/docs/api-reference/chat (**not re-read on 2026-12-16**)
- Holtzman et al., "The Curious Case of Neural Text Degeneration", 2019. https://arxiv.org/abs/1904.09751
- Nguyen et al., "Turning Up the Heat: Min-p Sampling for Creative and Coherent LLM Outputs", 2024. https://arxiv.org/abs/2407.01082
- Meister et al., "Locally Typical Sampling", 2022. https://arxiv.org/abs/2202.00666
- Keskar et al., "CTRL" (repetition penalty), 2019. https://arxiv.org/abs/1909.05858
- Basu et al., "Mirostat: A Neural Text Decoding Algorithm that Directly Controls Perplexity", 2020. https://arxiv.org/abs/2007.14966
- DRY and XTC samplers: introduced by p-e-w in text-generation-webui (2024), documented in the llama.cpp server README above. https://github.com/oobabooga/text-generation-webui/pull/5677 (DRY), https://github.com/oobabooga/text-generation-webui/pull/6335 (XTC) (**PR pages not re-read on 2026-12-16**)
- Kalai, Nachum, Vempala, Zhang, "Why Language Models Hallucinate", 2025. https://arxiv.org/abs/2509.04664
- Liu et al., "Lost in the Middle", 2023. https://arxiv.org/abs/2307.03172
- Sharma et al., "Towards Understanding Sycophancy in Language Models", 2023. https://arxiv.org/abs/2310.13548 ; OpenAI, "Sycophancy in GPT-4o", 2025-04-29. https://openai.com/index/sycophancy-in-gpt-4o/
- He and Thinking Machines Lab, "Defeating Nondeterminism in LLM Inference", 2025-09. https://thinkingmachines.ai/blog/defeating-nondeterminism-in-llm-inference/
- Greshake et al., "Indirect Prompt Injection", 2023. https://arxiv.org/abs/2302.12173
