# Anatomy of an LLM: the building blocks, from text in to text out

| | |
|---|---|
| Scope | Every component between the prompt a client sends and the tokens it receives: tokenizer, embeddings, positions, Transformer blocks, output head, sampling, KV cache, MoE, quantization, inference engine, tool calling, structured output, RAG, reasoning, multimodal inputs |
| Audience | Operators sizing a server, developers writing clients, anyone reading runtime parameters |
| Checked | 2026-12-16. Numbers marked **(estimate)** are computed, not measured |
| Related | [ai-fundamentals.md](ai-fundamentals.md) · [model-taxonomy.md](model-taxonomy.md) · [training-and-fine-tuning.md](training-and-fine-tuning.md) · [glossary.md](glossary.md) |

## 1. The pipeline at a glance

```mermaid
flowchart LR
    P["Prompt text<br/>(chat messages)"] --> T["Chat template +<br/>tokenizer"]
    T --> I["Token ids<br/>[128000, 9906, ...]"]
    I --> E["Embedding lookup<br/>(vector per token)"]
    E --> B["N Transformer blocks<br/>(attention + feed-forward,<br/>RoPE positions)"]
    B --> H["Output head:<br/>logits over the vocabulary"]
    H --> S["Sampling<br/>(temperature, top-p, ...)"]
    S --> O["Next token id"]
    O -->|"append, repeat until<br/>end-of-sequence or max tokens"| E
    O --> D["Detokenize<br/>→ streamed text"]
    B -.-> KV[("KV cache<br/>(per layer, per token)")]
    KV -.-> B
```

An LLM is a function that takes a sequence of tokens and returns a probability for every
possible next token. Text generation is a loop around that function. Everything else
(chat, tools, JSON output, reasoning) is built on top of the loop.

## 2. Tokenizer

A **token** is the unit the model reads and writes: a word, part of a word, a punctuation
mark or a byte. English text averages roughly 0.75 words (about 4 characters) per token;
other languages and code often need more tokens per word **(estimate; tokenizer-dependent)**.
The project's API front uses "body bytes / 4" as an admission estimate and then charges the
real count reported by the runtime ([ai-console.md](../administration/ai-console.md#presets-and-limits-data-flow)).

| Element | Explanation |
|---|---|
| **Vocabulary** | The fixed list of tokens the model knows, typically 32k–260k entries (Llama 3: 128,256; Gemma: about 262k) |
| **BPE** (Byte-Pair Encoding) | Builds the vocabulary by repeatedly merging the most frequent pair of symbols in the training corpus (Sennrich et al., 2016). **Byte-level BPE** (GPT-2) starts from the 256 bytes, so any input can be encoded |
| **SentencePiece** | A library that trains BPE or Unigram tokenizers directly on raw text, treating spaces as a symbol (`▁`); used by Llama 2, Gemma, T5 (Kudo and Richardson, 2018) |
| **Special tokens** | Reserved ids with a control meaning: beginning/end of sequence (BOS/EOS), padding, role markers (the `im_start` token of ChatML-style templates, the `start_header_id` token of Llama 3), tool-call and "thinking" delimiters, image placeholders |
| **Chat template** | A small program (Jinja2 in `tokenizer_config.json`, copied into GGUF metadata) that turns a list of `{role, content}` messages into one token sequence with the right special tokens. Each family has its own. A **wrong template** silently degrades answers and breaks tool calling; this is a classic fine-tuning pitfall ([training-and-fine-tuning.md §9](training-and-fine-tuning.md#9-pitfalls)) |
| **Detokenization** | Turning generated ids back into text; streaming must handle tokens that end in the middle of a multi-byte UTF-8 character |

Example (Llama 3 style, simplified): the messages
`[{"role":"system","content":"Be brief."},{"role":"user","content":"Hi"}]` become

```text
<|begin_of_text|><|start_header_id|>system<|end_header_id|>

Be brief.<|eot_id|><|start_header_id|>user<|end_header_id|>

Hi<|eot_id|><|start_header_id|>assistant<|end_header_id|>

```

The model then generates the assistant's text and ends with `<|eot_id|>`. The **system
prompt** is just the first message of this sequence: it has no special enforcement power,
which is why prompt injection works ([ai-landscape.md §5](ai-landscape.md#5-safety-security-and-alignment)).

## 3. Embeddings

The first layer is an **embedding table**: a matrix of shape `vocabulary × hidden_size`
(for example 128,256 × 4,096 for Llama 3.1 8B, about 0.5B parameters). Token id *i* selects
row *i*, a vector of `hidden_size` numbers. From here on the model works on vectors, one per
token position; this sequence of vectors is called the **residual stream** or **hidden states**.

Many models **tie** the input embedding and the output head (same matrix), which saves
parameters in small models.

## 4. Positional encoding (RoPE)

Attention by itself ignores word order, so position information must be injected.

- The original Transformer **added** fixed sinusoidal vectors to the embeddings.
- **RoPE** (Rotary Position Embedding, Su et al., 2021), used by almost all current LLMs,
  **rotates** the query and key vectors by an angle proportional to the position, so the
  attention score between two tokens depends on their **relative** distance.
- **Context extension**: a model trained at 8k positions can be run at 32k–128k by rescaling
  the rotation frequencies (Position Interpolation, NTK-aware scaling, **YaRN**, Peng et al.,
  2023). The runtime must be configured for it (`rope_scaling` in `config.json`, `--rope-scaling`
  in llama.cpp), and quality at the extended length depends on the model having been trained
  for it ([models.md §5.7](../research/models.md#57-limits-of-these-estimates-must-be-shown-to-users)).

## 5. The Transformer block

An LLM stacks N identical blocks (32 for Llama 3.1 8B, 80 for 70B). Each block reads the
residual stream, computes an update and **adds** it back (residual connection).

```mermaid
flowchart TB
    IN["Hidden states h (one vector per token)"] --> N1["RMSNorm"]
    N1 --> ATT["Self-attention<br/>(Q, K, V projections, RoPE,<br/>causal mask, GQA)"]
    ATT --> ADD1(("+"))
    IN --> ADD1
    ADD1 --> N2["RMSNorm"]
    N2 --> FFN["Feed-forward network<br/>(SwiGLU) or MoE layer"]
    FFN --> ADD2(("+"))
    ADD1 --> ADD2
    ADD2 --> OUT["Hidden states to the next block"]
```

### 5.1 Self-attention

For each token, three linear projections produce a **query** (Q: what am I looking for),
a **key** (K: what do I contain) and a **value** (V: what do I pass on). The attention output
for token *t* is a weighted average of the values of all tokens it may see, with weights
`softmax(q_t · k_j / √d_head)`.

- **Causal mask**: in a decoder, token *t* may only attend to tokens ≤ *t*. This is what lets
  the model be trained on next-token prediction for every position at once.
- **Multi-head attention (MHA)**: the computation is split into `num_attention_heads`
  independent heads of size `head_dim`, each free to track a different relation (syntax,
  coreference, copying).
- **Attention cost** grows with the square of the sequence length during prefill
  (every token against every token). **FlashAttention** (Dao et al., 2022) computes the same
  result in tiles that stay in fast on-chip memory, cutting memory traffic; runtimes expose it
  as `--flash-attn` (llama.cpp) or use it by default (vLLM).

| Variant | Keys/values stored | Effect | Used by |
|---|---|---|---|
| **MHA** (multi-head) | One K and V per query head | Baseline; largest KV cache | GPT-2, BERT, Llama 2 7B |
| **MQA** (multi-query, Shazeer 2019) | One K/V head shared by all query heads | Smallest KV; some quality loss | PaLM, Falcon 7B |
| **GQA** (grouped-query, Ainslie et al. 2023) | `num_key_value_heads` groups (for example 8 K/V heads for 32 query heads) | KV cache divided by the group size with little quality loss | Llama 3.x, Qwen, Mistral, most current models |
| **MLA** (multi-head latent, DeepSeek-V2 2024) | One compressed latent per token per layer | KV cache reduced by about 93% vs. DeepSeek 67B (paper) | DeepSeek V2/V3, Kimi K2 |
| **Sliding-window / local** | Only the last W tokens | KV stops growing at W for those layers | Mistral 7B, Gemma 2–4 (interleaved with global layers), gpt-oss |
| **Linear attention / SSM layers** | A fixed-size state | No growing KV for those layers | Qwen3.5 and later (Gated DeltaNet), Nemotron-H, Falcon-H1 |

These variants change the KV-cache formula; the project estimator reads them from
`config.json` ([catalog.md §4](../models/catalog.md#4-memory-estimator-d-10)).

### 5.2 Feed-forward network (FFN, MLP)

After attention, every token passes independently through a two-layer network that expands
the vector (usually 3–4× `hidden_size`, `intermediate_size` in the config), applies a
non-linearity and projects back. Most current models use **SwiGLU** (Shazeer, 2020): a gated
variant `(SiLU(x·W₁) ⊙ (x·W₃))·W₂` with three matrices. FFN layers hold about two thirds of a
dense model's parameters; they are where MoE replaces one FFN by many experts (§9).

### 5.3 Normalization and residuals

- **Residual connections** (`h = h + f(h)`, He et al., 2015) keep gradients flowing through
  dozens of layers.
- **Normalization** rescales each vector before a sub-layer. Current LLMs use **RMSNorm**
  (Zhang and Sennrich, 2019), a cheaper LayerNorm without mean subtraction, placed *before*
  each sub-layer ("pre-norm"), which trains more stably than the original post-norm.

## 6. Encoder-only, decoder-only, encoder-decoder

| Type | Attention | Trained with | Good at | Examples |
|---|---|---|---|---|
| **Encoder-only** | Bidirectional: every token sees every other token | Masked language modeling (MLM) | Understanding: classification, entity extraction, **embeddings**, **reranking** | BERT, RoBERTa, ModernBERT, bge-m3 |
| **Decoder-only** | Causal: left context only | Next-token prediction (causal LM) | **Generation**: chat, code, reasoning | GPT, Llama, Qwen, Mistral, DeepSeek, Gemma |
| **Encoder-decoder** | Encoder bidirectional; decoder causal + **cross-attention** to the encoder output | Span corruption, translation, speech-to-text | Transforming one sequence into another: translation, summarization, ASR | T5, BART, Whisper |

Decoder-only won for general-purpose LLMs because one objective scales on unlabeled text
and every task can be phrased as "continue this text". Many embedding models are now built
from decoder LLMs (Qwen3-Embedding), so the boundary is not strict.

## 7. Output head, logits and sampling

After the last block, a final norm and the **output head** (a `hidden_size × vocabulary`
matrix) turn the last token's vector into one score per vocabulary entry: the **logits**.
`softmax(logits / T)` gives a probability distribution; **sampling** picks one token from it.

| Parameter | Effect | Typical values |
|---|---|---|
| **temperature** (T) | Divides logits before softmax. T → 0 approaches **greedy decoding** (always the most likely token); T > 1 flattens the distribution (more random) | 0–0.3 for extraction, code and tool calls; 0.6–1.0 for chat and reasoning (follow the model card) |
| **top-k** | Keep only the k most likely tokens | 20–50; 0 disables |
| **top-p** (nucleus sampling, Holtzman et al. 2019) | Keep the smallest set of tokens whose cumulative probability ≥ p | 0.8–0.95 |
| **min-p** (Nguyen et al., 2024) | Keep tokens whose probability ≥ min_p × the top token's probability; adapts to the model's confidence | 0.05–0.1 |
| **typical-p** | Keep tokens whose information content is close to the expected one | Rarely changed |
| **repetition / presence / frequency penalty** | Lower the logits of tokens already generated (repetition: multiplicative, llama.cpp/vLLM; presence: flat, once seen; frequency: proportional to the count, OpenAI API) | 1.0–1.1 (repetition), 0–1 (presence/frequency). Too high harms code and lists |
| **max tokens** | Upper bound on generated tokens | Must cover the reasoning trace for thinking models |
| **stop sequences** | Strings that end generation | Template-specific |
| **seed** | Makes sampling reproducible on the same runtime, hardware and batch composition | Determinism is not guaranteed across batching changes |

In this project, generation defaults are set **per model or glob pattern** as presets in
`/etc/local-ai/ai-policy.yaml` and applied by the API front: client value wins unless the key
is listed in the preset's `enforce` ([ai-console.md, presets data flow](../administration/ai-console.md#presets-and-limits-data-flow)).
Supported keys (from `apifront/presets.py`): `temperature`, `top_p`, `top_k`, `min_p`,
`typical_p`, `repeat_penalty`/`repetition_penalty`, `presence_penalty`, `frequency_penalty`,
max tokens, stop, seed, system prompt and reasoning effort. Some runtimes ignore some keys
(Ollama's `/v1` does not accept `top_k` or `repeat_penalty`, so the front does not send them).
The typed runtime catalog (`runtimes/params.py`, console page **Runtime parameters**) has
no sampling group, and llama.cpp's server-wide sampling flags (`--temp`, `--top-k`, ...) are
not in the allowed extra arguments: presets are the place for sampling defaults. Every
parameter, its name per runtime and where to set it: [model-parameters.md](model-parameters.md).

## 8. Context window and KV cache

The **context window** is the maximum number of tokens (prompt + generated) the model can
handle in one sequence. It is limited by training (positions seen), by RoPE scaling, and on
a real server by **memory**.

During generation, each new token needs the keys and values of every previous token in
every attention layer. Recomputing them would be wasteful, so the runtime stores them in the
**KV cache**. Its size (standard attention, from [models.md §5.3](../research/models.md#53-kv-cache-standard-multi-head-gqa-or-mqa-attention)):

```text
M_kv = 2 × L_attn × n_kv_heads × d_head × T × B × s_kv   bytes

2           one K and one V tensor
L_attn      layers that keep a growing cache
n_kv_heads  num_key_value_heads (GQA/MQA) or num_attention_heads (MHA)
d_head      head_dim
T           tokens per sequence (prompt + output)
B           concurrent sequences (parallel slots, batch)
s_kv        bytes per element: 2 (f16/bf16), 1 (fp8), about 1.06 (q8_0)
```

Worked example, Llama 3.1 8B (L = 32, n_kv = 8, d_head = 128, f16), **(estimate, matches the
project's unit tests)**:

| Context per sequence | Sequences | KV cache | Weights (Q4_K_M file, about 4.9 GB) | Total before overhead |
|---|---|---|---|---|
| 8,192 | 1 | 1 GiB | ≈ 4.6 GiB | ≈ 5.6 GiB |
| 32,768 | 1 | 4 GiB | ≈ 4.6 GiB | ≈ 8.6 GiB |
| 32,768 | 4 | 16 GiB | ≈ 4.6 GiB | ≈ 20.6 GiB |
| 131,072 | 1 | 16 GiB | ≈ 4.6 GiB | ≈ 20.6 GiB |

Why it matters:

- The KV cache grows **linearly with context length and with concurrency**. At long contexts
  it can exceed the weights. This is why `local-ai models inspect ID --context N --parallel B`
  asks for both values ([catalog.md §5](../models/catalog.md#5-commands)) and why the tuning
  profile derives per-slot context from the memory budget
  ([performance-tuning.md](../administration/performance-tuning.md#runtime-parameters-local-ai-tune-runtime-profile)).
- **KV quantization** (`-ctk/-ctv q8_0` in llama.cpp, `kv_cache_dtype=fp8` in vLLM) halves it
  with a small quality cost.
- GQA, MLA, sliding windows and hybrid layers reduce it by design (§5.1).
- **Prefix caching** reuses the KV of a shared prompt prefix (system prompt, documents)
  across requests.

## 9. Mixture-of-experts routing

In an MoE layer, the single FFN is replaced by E **experts** (independent FFNs) and a small
**router** (a linear layer + softmax) that scores the experts for each token and keeps the
top k (for example 8 of 256 in DeepSeek-V3, 2 of 8 in Mixtral). The token's output is the
weighted sum of the chosen experts' outputs. Many designs add a **shared expert** that every
token uses.

```mermaid
flowchart LR
    H["Token vector"] --> R["Router: score each expert,<br/>keep top-k"]
    R -->|"weight 0.6"| E2["Expert 2 (FFN)"]
    R -->|"weight 0.4"| E7["Expert 7 (FFN)"]
    R -.->|"not selected"| EX["Experts 1, 3-6, 8..."]
    E2 --> SUM(("Σ"))
    E7 --> SUM
    SH["Shared expert (optional)"] --> SUM
    H --> SH
    SUM --> OUT["Output to residual stream"]
```

Consequences for serving:

| Quantity | Scales with | Example (gpt-oss-20b: 21B total, 3.6B active) |
|---|---|---|
| Memory for weights | **Total** parameters (all experts resident) | ≈ 13 GB of MXFP4 weights **(estimate)** |
| Compute and bytes read per generated token | **Active** parameters | About the cost of a 3.6B dense model |

So an MoE model needs the memory of a large model but decodes nearly as fast as a small one.
Routing happens independently **in every MoE layer**; experts are not topic specialists in
any human sense. llama.cpp can keep expert tensors in system RAM while attention stays on the
GPU, trading speed for capacity ([models.md §5.2](../research/models.md#52-weights)).

## 10. Quantization

**Quantization** stores weights (and sometimes activations or the KV cache) with fewer bits
than the 16 used in training. It reduces memory and, because decode is memory-bandwidth
bound (§11), increases tokens per second.

| Format | Bits per weight | Notes |
|---|---|---|
| FP32 | 32 | Training master weights; never served |
| **FP16** / **BF16** | 16 | BF16 keeps FP32's exponent range (fewer overflow issues); the usual published precision |
| **FP8** (E4M3 / E5M2) | 8 (+ scales) | Hardware-accelerated on recent NVIDIA (Hopper, Blackwell) and AMD (MI300) GPUs; vLLM serves it natively |
| **INT8** (W8A8, LLM.int8) | 8 | Near-lossless for most models |
| **INT4 / 4-bit** (GPTQ, AWQ, bitsandbytes NF4) | ≈ 4–4.5 | GPU formats for vLLM/Transformers. **GPTQ** (Frantar et al., 2022) uses second-order error correction layer by layer; **AWQ** (Lin et al., 2023) protects the weights that matter for large activations. Both need a calibration set |
| **MXFP4** | 4.25 | OCP microscaling format (blocks of 32 with a shared 8-bit scale); gpt-oss ships in it |
| **GGUF Q8_0** | 8.5 | Blocks of 32 int8 + one fp16 scale |
| **GGUF K-quants** (Q6_K, Q5_K_M, **Q4_K_M**, Q3_K, Q2_K) | 6.56, ≈ 5.7, ≈ 4.8–5.0, ... | Super-blocks of 256 with nested scales; the `_S/_M/_L` suffix is a **mix**: sensitive tensors (for example `attn_v`, `ffn_down`) get more bits. Q4_K_M is the common default |
| **GGUF I-quants** (IQ4_XS, IQ3_M, IQ2_XXS...) | 2–4.5 | Lattice codebooks; best quality at very low bits, slower on some backends; benefit most from an **importance matrix** (imatrix) |

Bits-per-weight values for GGUF come from the ggml block layouts, as recorded in
[models.md §5.2](../research/models.md#52-weights) and `models/estimator.py`.

Quality versus memory, rules of thumb **(estimates; measure on your own tasks)**:

- 8-bit is practically indistinguishable from BF16 for chat.
- Q5/Q6 K-quants lose very little; Q4_K_M is a widely used trade-off with a small,
  measurable perplexity increase.
- Below 4 bits, quality drops faster, and small models suffer more than large ones; a larger
  model at Q4 often beats a smaller model at Q8 for the same memory.
- Reasoning, math and code are more sensitive than casual chat.
- **QAT** (quantization-aware training) checkpoints, such as Gemma's QAT releases, are trained
  to tolerate 4-bit and lose less than post-training quantization.

The project's recommender walks down BF16 → Q8_0 → Q6_K → Q5_K_M → Q4_K_M → Q4_0, then
shorter contexts, then CPU offload until the high estimate fits
([catalog.md §4](../models/catalog.md#4-memory-estimator-d-10)).

## 11. The inference pipeline

### 11.1 Prefill and decode

| Phase | What happens | Bottleneck | Metric |
|---|---|---|---|
| **Prefill** | The whole prompt is processed in parallel; its KV cache is written | **Compute** (matrix-matrix products) | **TTFT**, time to first token; prompt tokens/s |
| **Decode** | One token per step per sequence; each step reads all active weights and the KV cache | **Memory bandwidth** (matrix-vector products) | **ITL** / TPOT, inter-token latency; output tokens/s |

Upper bound for single-stream decode **(estimate)**: tokens/s ≈ memory bandwidth ÷ bytes read
per token. With about 1 TB/s of VRAM bandwidth and 4.9 GB of Q4_K_M weights, a dense 8B model
cannot exceed about 200 tokens/s for one user; real numbers are lower. This is why
quantization and MoE speed up decode, and why the monitoring agent measures TTFT, ITL and
tokens/s separately ([observability.md](../architecture/observability.md)).

### 11.2 Batching and memory management

- **Batching** processes several sequences per step so that each weight read serves many
  tokens. Throughput (total tokens/s) rises with concurrency until compute saturates;
  per-user speed falls.
- **Continuous (in-flight) batching** (Orca, Yu et al., 2022) adds and removes sequences at
  every step instead of waiting for a whole batch to finish. vLLM and llama.cpp's server
  (parallel slots, `-np`) both do it.
- **PagedAttention** (vLLM, Kwon et al., 2023) stores the KV cache in fixed-size blocks, like
  virtual-memory pages, eliminating fragmentation and enabling prefix sharing. vLLM
  pre-allocates most of the GPU (`gpu_memory_utilization`) for these blocks, so its memory
  use looks "full" by design ([models.md §5.6](../research/models.md#56-runtime-overhead-and-activations)).
- **Chunked prefill** splits a long prompt so it does not stall other users' decode steps.

### 11.3 Speculative decoding

A small, fast **draft** model (or extra prediction heads such as MTP, multi-token prediction,
or n-gram lookup) proposes several tokens; the large model **verifies** them in one parallel
forward pass and keeps the longest correct prefix (Leviathan et al., 2022; Chen et al., 2023).
With the standard acceptance rule the output distribution is unchanged; the speed-up depends
on the acceptance rate (often 1.5–3× for predictable text such as code, **estimate**). The
console's Runtime parameters page has a "speculative decoding" tab.

## 12. Embeddings, RAG and reranking

**RAG** (retrieval-augmented generation, Lewis et al., 2020) gives a model knowledge it was
not trained on, without retraining: retrieve relevant passages, put them in the prompt, ask
the model to answer from them.

```mermaid
flowchart LR
    subgraph Index["Indexing (offline)"]
        D["Documents"] --> C["Chunking<br/>(for example 300-800 tokens, overlap)"]
        C --> EM1["Embedding model"]
        EM1 --> V[("Vector index<br/>(HNSW, IVF)")]
    end
    subgraph Query["Answering (online)"]
        Q["Question"] --> EM2["Embedding model"]
        EM2 --> S["Vector search: top 20-50"]
        V --> S
        Q --> KW["Keyword search (BM25),<br/>optional hybrid"]
        S --> RR["Reranker (cross-encoder):<br/>keep top 3-8"]
        KW --> RR
        RR --> P["Prompt = instructions +<br/>passages + question"]
        P --> LLM["LLM answers with citations"]
    end
```

| Component | Role | Notes |
|---|---|---|
| **Chunking** | Split documents into passages small enough to embed and to fit in the prompt | Respect structure (headings, paragraphs); keep metadata for citations |
| **Embedding model** | Maps a text to a vector so that similar meanings are close (cosine similarity) | Must be the same model for indexing and querying; dimension 384–4,096 |
| **Vector search** | Approximate nearest-neighbor search (HNSW graphs, Malkov and Yashunin 2016; IVF) | In a vector database or a library |
| **Reranker** | Scores each (question, passage) pair jointly; much more precise than vector similarity, too slow for the whole corpus | Cross-encoder, for example bge-reranker-v2-m3, Qwen3-Reranker |
| **Generation** | The LLM answers from the passages | Ask for citations; instruct it to say when the passages do not contain the answer |

RAG reduces but does not remove hallucinations, and retrieved documents are an injection
channel: a malicious page can contain instructions ("indirect prompt injection",
[ai-security.md §7.7](../research/ai-security.md#77-prompt-injection-and-tool-safety-p0-for-the-design-p1-for-implementation)).
The catalog has `embedding` and `reranker` categories; the RAG pipeline itself is a client or
front-end feature (Open WebUI and LibreChat include one, see
[chat-frontends.md](../administration/chat-frontends.md)).

## 13. Tool calling and structured output

**Tool calling** (function calling): the client sends tool descriptions (name, description,
JSON Schema of the arguments) with the request. The chat template renders them into the
prompt; a model trained for it answers with a structured call instead of text; the
**client** executes the tool and sends the result back as a `tool` message; the model then
continues. The model never executes anything itself.

```mermaid
sequenceDiagram
    participant C as Client / agent
    participant S as Server (API front + runtime)
    participant T as Tool (code, API, MCP server)
    C->>S: messages + tools [get_weather(city)]
    S-->>C: tool_call get_weather({"city":"Lyon"})
    C->>T: execute
    T-->>C: {"temp_c": 7}
    C->>S: messages + tool result
    S-->>C: "It is 7 °C in Lyon."
```

- Runtimes parse the model's tool-call syntax back into OpenAI `tool_calls` (llama.cpp needs
  `--jinja` and a template that supports tools; vLLM needs a tool parser per family).
- **Structured output** forces the output to match a JSON Schema or grammar by masking, at
  each step, the tokens that would break it (**constrained decoding**: GBNF grammars in
  llama.cpp, guided decoding in vLLM). It guarantees *syntax*, not *correct values*.
- **MCP** (Model Context Protocol) standardizes how agents discover and call tools; see
  [ai-landscape.md §3](ai-landscape.md#3-agents-and-protocols).

## 14. Reasoning traces

Reasoning ("thinking") models first generate a long intermediate text, then the answer.
Chain-of-thought prompting (Wei et al., 2022) showed the effect with prompts alone; LRMs are
trained for it with reinforcement learning ([training-and-fine-tuning.md §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)).

Operational consequences:

- Traces cost **output tokens**: often thousands per answer. Latency, quotas (tokens per
  minute) and `max_tokens` must account for them; a too-low `max_tokens` cuts the answer off.
- The trace is delimited by special tokens (`<think>...</think>` in Qwen/DeepSeek) and is
  usually returned in a separate `reasoning_content` field, or hidden.
- Effort is often configurable: `reasoning_effort` (gpt-oss, Mistral Small 4), a thinking
  switch in the chat template (Qwen3.x), or a thinking-token budget (vLLM
  `thinking_token_budget`); the project's presets can set reasoning effort.
- A trace is not a faithful explanation of how the model reached its answer; do not treat it
  as an audit log.
- Traces can contain sensitive content from the prompt; log them with the same care as
  prompts.

## 15. Multimodal adapters

Most open VLMs are built by connecting a pretrained **vision encoder** to a pretrained LLM:

```mermaid
flowchart LR
    IMG["Image"] --> VE["Vision encoder<br/>(ViT: CLIP / SigLIP)"]
    VE --> PR["Projector / adapter<br/>(MLP or cross-attention)"]
    PR --> TOK["Image tokens<br/>(hundreds to thousands)"]
    TXT["Text prompt"] --> EMB["Text embeddings"]
    TOK --> LLM["LLM decoder"]
    EMB --> LLM
    LLM --> OUT["Text answer"]
```

- The image becomes a sequence of **image tokens** in the context window: they consume KV
  cache like text (a high-resolution image can cost thousands of tokens).
- In GGUF, the encoder + projector ship as a separate **`mmproj`** file, which the project's
  llama.cpp presets reference with the `mmproj` key
  ([runtimes.md](../administration/runtimes.md#llamacpp-llama-server-router-mode)); the
  estimator excludes `mmproj` files from the weight size and notes that encoders add memory.
- Audio works the same way with an audio encoder (Whisper-style); some models are trained
  natively multimodal rather than assembled.

## Sources

All checked 2026-12-16 unless noted.

- Vaswani et al., "Attention Is All You Need", 2017. https://arxiv.org/abs/1706.03762
- Sennrich, Haddow, Birch, "Neural Machine Translation of Rare Words with Subword Units" (BPE), 2016. https://arxiv.org/abs/1508.07909 ; Radford et al., GPT-2 (byte-level BPE), 2019.
- Kudo and Richardson, "SentencePiece", 2018. https://arxiv.org/abs/1808.06226
- Hugging Face, "Chat templates". https://huggingface.co/docs/transformers/main/en/chat_templating
- Su et al., "RoFormer: Enhanced Transformer with Rotary Position Embedding", 2021. https://arxiv.org/abs/2104.09864 ; Peng et al., "YaRN", 2023. https://arxiv.org/abs/2309.00071
- Shazeer, "Fast Transformer Decoding: One Write-Head is All You Need" (MQA), 2019. https://arxiv.org/abs/1911.02150
- Ainslie et al., "GQA", 2023. https://arxiv.org/abs/2305.13245
- DeepSeek-AI, "DeepSeek-V2" (MLA), 2024. https://arxiv.org/abs/2405.04434
- Shazeer, "GLU Variants Improve Transformer" (SwiGLU), 2020. https://arxiv.org/abs/2002.05202
- Zhang and Sennrich, "Root Mean Square Layer Normalization", 2019. https://arxiv.org/abs/1910.07467 ; He et al., "Deep Residual Learning", 2015. https://arxiv.org/abs/1512.03385
- Dao et al., "FlashAttention", 2022. https://arxiv.org/abs/2205.14135
- Holtzman et al., "The Curious Case of Neural Text Degeneration" (top-p), 2019. https://arxiv.org/abs/1904.09751 ; Nguyen et al., "Turning Up the Heat: Min-p Sampling", 2024. https://arxiv.org/abs/2407.01082
- Fedus, Zoph, Shazeer, "Switch Transformers", 2021. https://arxiv.org/abs/2101.03961 ; Jiang et al., "Mixtral of Experts", 2024. https://arxiv.org/abs/2401.04088 ; DeepSeek-AI, "DeepSeek-V3 Technical Report", 2024. https://arxiv.org/abs/2412.19437
- OpenAI, gpt-oss model card, 2025-08. https://openai.com/index/introducing-gpt-oss/
- Frantar et al., "GPTQ", 2022. https://arxiv.org/abs/2210.17323 ; Lin et al., "AWQ", 2023. https://arxiv.org/abs/2306.00978 ; Dettmers et al., "LLM.int8()", 2022. https://arxiv.org/abs/2208.07339 ; Micikevicius et al., "FP8 Formats for Deep Learning", 2022. https://arxiv.org/abs/2209.05433 ; Open Compute Project, "OCP Microscaling Formats (MX) v1.0", 2023.
- llama.cpp `tools/quantize/README.md` (llama-quantize, imatrix), master, read 2026-12-16. https://github.com/ggml-org/llama.cpp/tree/master/tools/quantize
- Yu et al., "Orca: A Distributed Serving System for Transformer-Based Generative Models", OSDI 2022.
- Kwon et al., "Efficient Memory Management for Large Language Model Serving with PagedAttention", 2023. https://arxiv.org/abs/2309.06180
- Leviathan, Kalman, Matias, "Fast Inference from Transformers via Speculative Decoding", 2022. https://arxiv.org/abs/2211.17192 ; Chen et al., "Accelerating LLM Decoding with Speculative Sampling", 2023. https://arxiv.org/abs/2302.01318
- Lewis et al., "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks", 2020. https://arxiv.org/abs/2005.11401 ; Malkov and Yashunin, "HNSW", 2016. https://arxiv.org/abs/1603.09320
- Wei et al., "Chain-of-Thought Prompting Elicits Reasoning in Large Language Models", 2022. https://arxiv.org/abs/2201.11903
- Radford et al., "CLIP", 2021. https://arxiv.org/abs/2103.00020 ; Dosovitskiy et al., "ViT", 2020. https://arxiv.org/abs/2010.11929 ; Liu et al., "LLaVA", 2023. https://arxiv.org/abs/2304.08485
- Hugging Face, "Llama 3.1 - 405B, 70B & 8B" (memory tables), 2024-07-23. https://huggingface.co/blog/llama31
- Project code and docs: `src/local_ai_infra/models/estimator.py`, `src/local_ai_infra/apifront/presets.py`, [models.md §5](../research/models.md#5-memory-estimation), [catalog.md](../models/catalog.md), [ai-console.md](../administration/ai-console.md).
