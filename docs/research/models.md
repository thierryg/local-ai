# Model sources, open-weight families, seed catalog, and memory estimation

- **Project:** local-ai-infra (local AI inference server on GNU/Linux, dynamic model catalog)
- **Phase:** 1, research and audit
- **Research date:** 2026-12-15. Every evolving fact below was checked on this date unless stated otherwise.
- **Companion documents:** `licenses.md` (license analysis and policy classes) and `ai-security.md` (supply chain and runtime security).

## 0. Method, provenance, and confidence

**Design principle:** the catalog is **dynamic**. Every fact that can change (latest version, file list, size, license tag, gating, context length, commit SHA) is fetched at runtime from the source API. Section 4's seed table is bootstrap data only. It must be refreshed against the API before it is used, and it must never be treated as authoritative.

**How facts were collected:**

- Hugging Face (HF) Hub REST API, anonymous calls (no token):
  - `GET /api/models?author=<org>&sort=createdAt&direction=-1`
  - `GET /api/models/<repo>?expand[]=...`
  - `GET /api/models/<repo>/tree/<sha>?recursive=true`
  - `POST /api/models/<repo>/paths-info/<sha>`
  - `config.json` read at the pinned commit through `/<repo>/resolve/<sha>/config.json`
- Model cards (`README.md`) read raw. Gated repos (Meta Llama, for example) do not expose their card or full `config.json` anonymously. For those, Meta's public GitHub model cards were used instead.
- No model weights were downloaded. Only JSON metadata, configs, and cards were fetched.

**Provenance labels used in tables:**

| Label | Meaning |
|---|---|
| **O-API** | Official: HF API metadata of the publisher's own repo, such as `createdAt`, `sha`, `safetensors.total`, license tag, or `config.json` at the pinned SHA |
| **O-card** | Official: the publisher's model card, blog, or GitHub model card |
| **C** | Community source, such as a third-party conversion (`llava-hf`, `Systran`) |
| **E** | Estimated: computed by us from O-API/O-card inputs with a stated formula |
| **U** | Unverified: could not be confirmed from a primary source |

**Confidence:** high means read directly from a primary source on 2026-12-15. Medium means derived, or the source is ambiguous. Low means indirect evidence.

> **Important caveat about dates.** HF `createdAt` is the time the *repository* was created, not necessarily the public release date. Repos are often created privately days or weeks before launch. Release dates are given only where the publisher states them (O-card). Otherwise the column reads "repo created".

---

## 1. Model sources

### 1.1 Hugging Face Hub (primary source)

**Endpoints verified live on 2026-12-15 (anonymous):**

| Purpose | Endpoint | Notes |
|---|---|---|
| Search and list | `GET https://huggingface.co/api/models?author=&search=&pipeline_tag=&filter=&sort=createdAt\|lastModified\|downloads\|likes\|trendingScore&direction=-1&limit=` | Results are paginated through the `Link: <...>; rel="next"` header |
| Model info | `GET /api/models/{repo}` or `GET /api/models/{repo}/revision/{rev}` | The revision form returns the `sha` of that revision |
| Selective fields | `?expand[]=<prop>` (repeatable) | Allowed values, from `ExpandModelProperty_T` in `huggingface_hub`: `author, baseModels, cardData, childrenModelCount, config, createdAt, disabled, downloads, downloadsAllTime, evalResults, gated, gguf, inference, inferenceProviderMapping, lastModified, library_name, likes, mask_token, model-index, pipeline_tag, private, resourceGroup, safetensors, sha, siblings, spaces, tags, transformersInfo, trendingScore, usedStorage, widgetData` |
| File list with hashes | `GET /api/models/{repo}/tree/{rev}?recursive=true` | Returns per file: `path`, `size`, `oid` (git blob SHA-1), `lfs.oid` (**SHA-256 of the file content**), `lfs.size`, and `xetHash` |
| Per-file details and scans | `POST /api/models/{repo}/paths-info/{rev}` with body `{"paths":[...],"expand":true}` | Adds `lastCommit` and `securityFileStatus`: `protectAiScan`, `avScan`, `pickleImportScan`, `virusTotalScan`, `jFrogScan`. See `ai-security.md` |
| Safetensors header metadata | `GET /api/models/{repo}/safetensors-metadata/{path}` | Requires a `.safetensors.index.json` path. It returned an error for a single-file repo, so the client should fall back to an HTTP Range read of the 8-byte length prefix plus the JSON header |
| Raw file at a pinned commit | `GET /{repo}/resolve/{sha}/{path}` | Redirects to a CDN (use `-L`). `HEAD` returns `x-repo-commit`, `x-linked-etag` (the SHA-256), `x-linked-size`, and `x-xet-hash` |
| Full OpenAPI | `https://huggingface.co/.well-known/openapi.json` | As fetched on 2026-12-15, the spec documents repo sub-resources (`tree`, `paths-info`, `safetensors-metadata`, `refs`, `commits`, `scan`, …). The listing and info endpoints above are documented through the `huggingface_hub` client instead |

**Fields the catalog should consume** (all verified present in responses):

- **`sha`**: the commit SHA of the revision. Pin downloads to this SHA, never to `main`.
- **`createdAt` / `lastModified`**: ISO 8601. Use these for "newest" ordering and for change detection.
- **`gated`**: `false`, `"auto"` (automatic approval after the user accepts the terms), or `"manual"`.
  - Gated repos also hide the full `config.json` and the README from anonymous callers. With `expand[]=config`, only `architectures`, `model_type`, and `tokenizer_config` came back for `meta-llama/Llama-3.1-8B-Instruct`.
  - The catalog therefore needs the user's HF token, stored locally, to compute memory estimates for gated models.
- **`cardData`**: the YAML front matter of the model card, including `license`, `license_name`, `license_link`, `base_model`, `pipeline_tag`, `language`, and `tags`.
  - Many recent repos carry `license: other` with **no** `license_name`, for example `mistralai/Mistral-Large-4-1T-A52B` and `mistralai/Devstral-2-123B-Instruct-2512`. The catalog must classify these as *needs review* (see `licenses.md`).
- **`tags`**: contains `license:<id>`, `base_model:...`, `arxiv:...`, and library tags.
- **`pipeline_tag`**: `text-generation`, `image-text-to-text`, `any-to-any`, `feature-extraction`, `sentence-similarity`, `text-ranking`, `automatic-speech-recognition`, `text-to-speech`, `text-to-image`, `image-to-image`, `object-detection`, and so on. Map these to the catalog's capability types.
  - Several recent official repos have **no** `pipeline_tag` (all of the Mistral 2025–2026 repos checked). Fall back to `config.architectures` and `cardData`.
- **`safetensors.total` and `safetensors.parameters`**: parameter count per dtype, computed by HF from the safetensors headers.
  - **Caveat:** for packed formats the count is not a byte count. Examples: `openai/gpt-oss-20b` reports `U8: 19,110,297,600` while the card says 21B parameters, and `ibm-granite/granite-4.2-8b-mxfp4` reports a total of 5.06B for an 8B model.
  - Use file sizes from `tree` for byte estimates, and use the card or `safetensors.total` only for a "parameter count" display.
- **`gguf`** (for GGUF repos): `total` (parameters), `architecture`, `context_length`, and `chat_template`. Verified on `Qwen/Qwen3-8B-GGUF`: `total=8190735360`, `architecture=qwen3`, `context_length=40960`.
- **`config`** / `config.json` at the SHA: `max_position_embeddings`, `num_hidden_layers`, `num_attention_heads`, `num_key_value_heads`, `head_dim`, `hidden_size`, `sliding_window`, `layer_types`, `kv_lora_rank`, `qk_rope_head_dim`, `num_experts` / `n_routed_experts` / `num_local_experts`, `num_experts_per_tok`, and `quantization_config`.
  - Multimodal models nest these under `text_config`, `llm_config`, or `language_config`.
  - Section 5 explains why these drive the KV cache estimate.

**Practical notes:**

- **Repo size is not model size.**
  - Many repos ship duplicate weight sets: `consolidated.safetensors` (Mistral native format) alongside HF-format shards, `original/` directories (Meta, OpenAI), or multiple pipelines (FLUX).
  - Examples of total `.safetensors` bytes measured at the pinned SHA on 2026-12-15:
    - `mistralai/Magistral-Small-2509`: 96.05 GB for a 24B BF16 model, about twice the expected ~48 GB.
    - `openai/gpt-oss-20b`: 27.52 GB of `.safetensors` plus 13.75 GB under `metal/`.
  - The catalog must choose a **file set** per runtime (transformers/vLLM shards, `consolidated.*` for mistral-native, a single `.gguf` quant for llama.cpp) using `allow_patterns`. It should not sum the repo.
- **Pickle-format files still ship next to safetensors in official repos.** Examples:
  - `meta-llama/*`: `original/consolidated.*.pth`
  - `hexgrad/Kokoro-82M`: `.pth`
  - `BAAI/bge-m3`: `pytorch_model.bin`
  - `Ultralytics/YOLOv8`: `.pt`

  File extension does not reliably identify format. For example, `Systran/faster-whisper-*` `model.bin` is CTranslate2, not pickle. See `ai-security.md` for the policy.
- **Rate limits:** HF documents hub-wide rate limits (https://huggingface.co/docs/hub/rate-limits). The catalog should cache responses, use `ETag`/`If-None-Match` where the endpoint supports them, and refresh on a schedule (for example daily), not on every UI render.
- **Org renames happen.** `THUDM` became `zai-org`, and `CohereForAI` became `CohereLabs`. The API returns the current name. Store `_id` (the stable repo object ID returned by the API) in addition to the repo name.

### 1.2 Ollama library and registry

- **Library browsing API: none is documented.** The Ollama docs (https://docs.ollama.com/cloud) document `https://ollama.com/api` only as a remote host for **cloud** models, and say "Both connection methods require an Ollama account". They document no API for browsing the public library. The library and search are HTML pages (`https://ollama.com/library`, `https://ollama.com/search`).
  - Observed but undocumented: anonymous `GET https://ollama.com/api/tags` returned 200 with a JSON list of **28 cloud models** (for example `gpt-oss:20b`, `gemma4:31b`, `kimi-k3`, `deepseek-v4.1-flash`), not the full library. Confidence high for the observation. Do not build on it, because it is undocumented and cloud-only.
  - Scraping `ollama.com/library` HTML is fragile and probably against the site's terms (U). It is not recommended.
- **Registry: Docker/OCI distribution API v2, verified.**
  - `GET https://registry.ollama.ai/v2/library/<model>/manifests/<tag>` with `Accept: application/vnd.docker.distribution.manifest.v2+json` returns a manifest:
    - `schemaVersion: 2`
    - `config` (`application/vnd.docker.container.image.v1+json`)
    - `layers[]`, each with `mediaType`, `digest` (`sha256:...`), and `size`
  - Layer media types observed for `qwen3:8b`:
    - `application/vnd.ollama.image.model` (the GGUF blob, 5,225,374,496 bytes)
    - `.template`
    - `.license`
    - `.params`
  - Other documented layer types such as `.system`, `.projector`, and `.adapter` exist in the Ollama source (U for this research run).
  - Blobs are fetched with `GET /v2/library/<model>/blobs/<digest>`.
  - `/v2/_catalog` and `/v2/library/<model>/tags/list` return **404**, so a tag list cannot be enumerated through the registry.
- **Implications for local-ai-infra:**
  - Ollama models can be pinned by **manifest digest plus layer digests**, which are content-addressed SHA-256, and the license layer can be read.
  - The registry provides no listing, no parameter or context metadata beyond the GGUF header, and no signatures.
  - Treat Ollama as a *secondary* source keyed by a curated `name:tag` list. Read the GGUF header of the model layer to get architecture and context, the same way HF's `gguf` expand does.

### 1.3 ModelScope

- **Python SDK** (`modelscope` package, `HubApi`): the officially supported interface (https://github.com/modelscope/modelscope).
- **REST:** `GET https://modelscope.cn/api/v1/models/{owner}/{name}` returned 200 anonymously, with JSON `Data` fields including `License`, `LicenseName`, `LicenseLink`, `CreatedTime` and `LastUpdatedTime` (Unix epoch), `Revision`, `Architectures`, `BaseModel`, `ModelType`, `Tasks`, `StorageSize`, and `BackendSupport` (vLLM, SGLang, and LMDeploy versions).
  - `GET .../repo/files?Revision=master` returns files with a `Sha256` field.
  - These endpoints are **observed but not found in public reference documentation** during this research (U for stability).
- **Use case:** a mirror for users in regions where HF is slow or blocked. Many Chinese publishers (Qwen, DeepSeek, Z.ai, InternLM, MiniMax) dual-publish. Cross-check SHA-256 against HF `lfs.oid` when both exist.

### 1.4 GitHub

- **Sources:** release assets (`GET /repos/{owner}/{repo}/releases/latest`, assets with `browser_download_url`; asset `digest` availability U) and raw model cards. Meta's public model cards in `meta-llama/llama-models` (`models/<version>/MODEL_CARD.md`) are useful when HF repos are gated.
- **Role:** GitHub is a source for code, model cards, and license texts. For weights it is a minor source, because most projects (Piper voices, whisper.cpp GGML conversions) now host weights on HF.
- **Pinning:** pin by tag **and** asset SHA-256 computed after download. Release assets are mutable unless the repo uses immutable releases (U).

### 1.5 Recommended catalog ingestion design (summary)

1. **Discovery:** list by `author` per curated publisher allowlist, plus `pipeline_tag` filters, sorted by `createdAt` desc. Exclude derivative quant repos by default unless they are published by the original org or an allowlisted quantizer.
2. **Detail fetch:** call `/api/models/{repo}?expand[]=sha&expand[]=createdAt&expand[]=lastModified&expand[]=gated&expand[]=cardData&expand[]=safetensors&expand[]=gguf&expand[]=pipeline_tag&expand[]=tags&expand[]=config&expand[]=baseModels`.
3. **Pin:** store `sha`, then fetch `config.json` and `tree` at that SHA. Store the per-file `lfs.oid` (SHA-256) and size for later verification.
4. **Derive:** capability type, modalities, context length, parameter count, an estimated memory profile (section 5), and a license class (`licenses.md`).
5. **Flag:** `gated != false` (needs a token and acceptance), `license: other` without `license_name` (needs review), and pickle-format files present (security policy). Also flag `trust_remote_code` needs, detected when `config.json` has an `auto_map` key (see `ai-security.md`).
6. **Refresh:** on a daily schedule. Keep every previously seen SHA so that installed models remain reproducible.

---

## 2. Open-weight family inventory (state on 2026-12-15)

**Conventions for the family tables:**

- **Latest verified** is the newest official repo in the publisher's HF org whose `createdAt` was confirmed through the API. Release dates are O-card only where shown, otherwise "repo created YYYY-MM-DD".
- **License** is the HF `license:` tag. Where the tag is `other`, the `license_name` is given in parentheses.
- **Source and confidence:** source is `https://huggingface.co/api/models?author=<org>` plus per-repo `/api/models/<repo>`, accessed 2026-12-15. Confidence is **high** for presence, dates, tags, and config values. Context lengths come from O-card where cited, otherwise from `config.max_position_embeddings` (O-API). The two can differ, because a card may advertise extended context through YaRN.

### 2.1 General-purpose LLMs

| Family | Org / HF org URL | Latest verified (2026-12-15) | Sizes observed (official repos) | Context | Modalities | License (HF tag) |
|---|---|---|---|---|---|---|
| Llama | Meta, https://huggingface.co/meta-llama | **Llama 4** Scout 17B-16E and Maverick 17B-128E. Release **2025-04-05** (O-card). Newest repo in the org: `Llama-Prompt-Guard-2-*`, created 2025-04-28. No newer open-weight Llama found in the org as of 2026-12-15 | Scout 109B total / 17B active, Maverick 400B / 17B active (O-card). 3.3: 70B. 3.2: 1B, 3B, 11B-Vision, 90B-Vision. 3.1: 8B, 70B, 405B | Scout 10M, Maverick 1M (O-card). 3.1/3.2/3.3: 128k (O-card) | Llama 4: text + image in, text out. 3.2-Vision: text + image | `other` (`llama4`), `llama3.3`, `llama3.2`, `llama3.1`. All gated `manual` |
| Qwen | Alibaba Qwen, https://huggingface.co/Qwen | **Qwen4-35B-A3B** (repo created 2026-12-03). **Qwen3.8**: 27B (2026-08-05), 2.4T-A95B (2026-08-08), Flash-Next. Qwen3.6: 27B, 35B-A3B (2026-04). Qwen3.5: 0.8B to 397B-A17B (2026-02) | Qwen4-35B-A3B: "35B with 3B activated, plus 20B n-gram embedding and 2B MTP" (O-card), so `safetensors.total` = 56.8B. Qwen3.5: 0.8B, 2B, 4B, 9B, 27B, 35B-A3B, 122B-A10B, 397B-A17B | Qwen4-35B-A3B: 1,048,576 native (O-card). Qwen3.8-27B: 262,144 native, extensible to 1M (O-card). Qwen3.5: 262,144 (config) | Qwen3.5 and later are natively vision-language (`image-text-to-text`). Text and attention are hybrid: linear attention plus full attention (`layer_types`) | `apache-2.0` for Qwen4-35B-A3B, Qwen3.5/3.6, Qwen3.8-27B. **`other` (`qwen3.8-max`)** for Qwen3.8-2.4T-A95B. `other` for Qwen3.8-Flash-Next |
| DeepSeek | DeepSeek, https://huggingface.co/deepseek-ai | **DeepSeek-V4.1-Flash-1214** (repo created 2026-12-12). V4-Pro and V4-Flash (2026-04-22, "preview" per card). V3.2 (2025-12-01). R1-0528 (2025-05-28) | V4-Pro 1.6T / 49B active. V4-Flash 284B / 13B active (O-card). V3.2 671B-class (`safetensors.total` 685B incl. MTP). R1-0528-Qwen3-8B distill | V4: 1M (O-card "Million-Token Context"; config `max_position_embeddings` 1,048,576). V3.2: 163,840 (config) | V4/V4-Pro: text. V4.1-Flash: `image-text-to-text` | `mit` for V3-0324 and later, R1, and V4.x. The original V3 weights and V2/Coder-V2 use the DeepSeek Model License (`other`/`deepseek-license`, or no tag). See `licenses.md` |
| Mistral (Mistral, Mixtral, Magistral, Ministral) | Mistral AI, https://huggingface.co/mistralai | **Mistral-Large-4-1T-A52B** (2026-09-30). Mistral-Medium-3.5-128B (2026-03-31). Mistral-Small-4-119B-2603 (2026-01-23). Ministral-3 3B/8B/14B (repo 2025-10-31). Mistral-Large-3-675B (2025-11-28). Magistral-Small-2509. Mixtral 8x22B (2024-04, legacy) | Small 4: 119B, 6.5B active (O-card). Ministral 3: 3B, 8B, 14B (Instruct, Reasoning, Base) | Small 4: 256k (O-card). Ministral-3-8B: 262,144 (config) | Small 4 and Ministral 3: text + image (`Mistral3ForConditionalGeneration`) | `apache-2.0`: Small 4, Ministral 3, Large 3, Magistral Small, Mixtral. **`other` with no `license_name`**: Large 4, Medium 3.5 (needs review) |
| Gemma | Google, https://huggingface.co/google | **Gemma 4**: E2B, E4B (2026-03-02), 26B-A4B and 31B (2026-03-11), 12B (2026-05-23), plus QAT variants | E2B: 2.3B effective (5.1B with embeddings). E4B: 4.5B effective (8B). 12B: 11.95B. 31B: 30.7B (O-card). 26B-A4B: MoE, 128 experts (config) | E2B/E4B: 128K. 12B, 26B-A4B, 31B: 256K (O-card) | Text + image on all. Audio on E2B, E4B, 12B. Video input (O-card) | **`apache-2.0`** for Gemma 4 (earlier Gemma used `gemma`). Variants: MedGemma 2 is `other` (`health-ai-developer-foundations`). See `licenses.md` |
| Phi | Microsoft, https://huggingface.co/microsoft | Phi-4-reasoning-vision-15B (2026-01-23). Phi-4, Phi-4-mini, Phi-4-reasoning(-plus), Phi-4-multimodal (2024-12 to 2025-06) | 3.8B (mini), 14.7B (phi-4), 15B (reasoning-vision) | phi-4: 16,384. reasoning-plus: 32,768. mini: 131,072 (config) | Text. Multimodal variant: text, image, audio | `mit` |
| Granite | IBM, https://huggingface.co/ibm-granite | **Granite 4.2**: 3B, 8B, 30B (release "August 25, 2026", O-card). granite-switch-4.1, granite-vision-5.0-4b, granite-speech-5.0, granite-docling-v2-2b (2026-11-23) | 3B, 8B, 30B | 128K native, extension to 512K (O-card) | Text. Separate vision, speech, and docling models | `apache-2.0`. Exception: `granite-speech-5.0-470m-turboctc-nc` is `cc-by-nc-sa-4.0` |
| Command / Aya | Cohere Labs, https://huggingface.co/CohereLabs | **Command A+** (`command-a-plus-05-2026`, 2026-05-11). North-* models (2026). tiny-aya (2026-02). Command A (2025-03), R7B (2024-12) | Command A+: 218B total / 25B active, 128 experts with 8 active (O-card) | 128K in, 64K out (O-card) | Text + image | **`apache-2.0`** for Command A+. **`cc-by-nc-4.0`** for Command A, Command A Vision/Reasoning/Translate, R7B, Aya Vision/Expanse, tiny-aya |
| Yi | 01.AI, https://huggingface.co/01-ai | Yi-Coder (2024-08-21). Yi-1.5 (2024-05). **No newer repo**, so treat as dormant | 1.5B, 6B, 9B, 34B | Yi-1.5-9B-Chat: 4,096 (config). 16K/32K/200K variants exist | Text. Yi-VL (2023) | `apache-2.0` |
| GLM | Z.ai (formerly THUDM), https://huggingface.co/zai-org | **GLM-5.3** and GLM-5.3-Flash (2026-08-25). GLM-5.2 (2026-06-16). GLM-5.1, GLM-5 (2026). GLM-4.7-Flash (2026-01-19) | GLM-5.3: 753B (`safetensors.total`). GLM-5.3-Flash: 321B. GLM-4.7-Flash: 31B MoE (64 experts, 4 active) | 1,048,576 (config) for 5.3 and 5.3-Flash. 202,752 for 4.7-Flash | 5.3: text. 5.3-Flash: text + image | **`other` (`glm-5.3`)** for GLM-5.3. `mit` for GLM-5.3-Flash, 5.2, 5.1, 5, 4.x |
| Falcon | TII, https://huggingface.co/tiiuae | Falcon-H1R-7B (2025-10-29). Falcon-H1-Tiny (2026-01). Falcon-OCR and Falcon-Perception (2026-02). Falcon3 (2024-12) | H1: 0.5B to 34B. H1R: 7B | H1R-7B: 262,144 (config) | Text (hybrid Mamba-attention). OCR and perception models | **`other` (`falcon-llm-license`)** for Falcon3 and H1. `apache-2.0` for Falcon-OCR and Perception |
| OLMo | Ai2, https://huggingface.co/allenai | **Olmo 3.1** 32B Think and Instruct (2025-12-10). Olmo-Hybrid-7B (2026-01-28). olmicro base models (2026-11-15). Molmo3 4B/8B (VLM, 2026-11/12) | 7B, 32B | 65,536 (config, YaRN from 8,192) | Text. Molmo: vision | `apache-2.0`. Fully open: data, code, and checkpoints (O-card) |
| InternLM / Intern-S | Shanghai AI Lab, https://huggingface.co/internlm | **Intern-S2-397B** (2026-09-13). Intern-S1-Pro (2026-02). Intern-S1-mini (2025-08). internlm3-8b (2025-01) | 8B to 397B | Intern-S1-mini: 65,536 (config) | Text + image (science-oriented) | `apache-2.0` |
| gpt-oss | OpenAI, https://huggingface.co/openai | gpt-oss-20b and gpt-oss-120b (2025-08-04). gpt-oss-safeguard-20b/120b (2025-09-18). **No newer gpt-oss LLM** in the org | 120b: 117B / 5.1B active. 20b: 21B / 3.6B active (O-card). MXFP4 MoE weights | 131,072 (config) | Text | `apache-2.0` (plus a usage policy, see `licenses.md`) |
| Kimi | Moonshot AI, https://huggingface.co/moonshotai | **Kimi-K3.1-Pro** (2026-11-02). Kimi-K3 (2026-06-13). K2.7-Code, K2.6 (2026-04-14), K2.5, K2-Thinking | K2.6: 1T / 32B active (O-card). K3: `safetensors.total` 2.78T | K2.6: 256K (O-card). K3: 1,048,576 (config) | K2.5 and later: text + image | **`other`**: `modified-mit` for K2.x, `kimi-k3`, `kimi-k3.1-pro`. Kimi-Linear: `mit` |
| MiniMax | MiniMax, https://huggingface.co/MiniMaxAI | **MiniMax-M3.1-Flash** (2026-10-17). M3 (2026-06-02). M2.7 (2026-04-09). M2.5, M2.1, M2 | M2.7: 229B (`safetensors.total`, FP8). 256 experts, 8 active (config) | M2.7: 204,800 (config) | M3 and later: text + image | **`other`** (`minimax-community` for M3). M1 (2025-06): `apache-2.0` |
| Nemotron | NVIDIA, https://huggingface.co/nvidia | Nemotron 3.5 (Super-VL-120B-A12B, Lightning-30B-A3B, Bolt): Oct–Nov 2026. Nemotron-3-Nano-30B-A3B: release "December 15, 2025" (O-card) | Nano: 30B (31.6B), about 3B active. 6 attention layers, the rest Mamba-2 and MoE (O-card) | 262,144 (config) | Text. VL variants | **`other` (`nvidia-nemotron-open-model-license`)**. Some 2026 repos use the new tag **`openmdw-1.1`** |
| Others worth tracking | Xiaomi (`XiaomiMiMo`), Tencent (`tencent`, Hy4), Baidu (`baidu`, ERNIE 5.5), StepFun (`stepfun-ai`, Step-3.5-Flash), Liquid AI (`LiquidAI`, LFM2.5/LFM3), Swiss AI (`swiss-ai`, Apertus v1.1), EuroLLM (`utter-project`), Hugging Face (`HuggingFaceTB`, SmolLM3) | All have 2026 repos (see `/api/models?author=...`) | n/a | n/a | n/a | MiMo-V2.6: `mit`. Hy4-preview: `apache-2.0`. ERNIE-5.5-Flash-Preview: `apache-2.0`, but ERNIE-5.5-Flash-Base is `other`. LFM: `other` (`lfm1.0`). Apertus and EuroLLM: `apache-2.0` |

### 2.2 Reasoning and math or science models

Since 2025, most flagship families ship reasoning as a *mode* of the main model (thinking on/off or `reasoning_effort`). Examples: the Qwen3.5/3.8 cards ("Thinking mode is on by default"), Mistral Small 4 (`reasoning_effort`), and gpt-oss. Dedicated reasoning checkpoints that are still relevant:

| Model | Org | Repo created | Size | License | Notes |
|---|---|---|---|---|---|
| DeepSeek-R1-0528 and DeepSeek-R1-0528-Qwen3-8B | DeepSeek | 2025-05-28/29 | 671B-class MoE; 8.19B distill | `mit` | Successors are DeepSeek-V3.1 and later (hybrid thinking) and V4 ("Pro-Max" reasoning-effort mode, O-card) |
| DeepSeek-Math-V2 | DeepSeek | 2025-11-27 | U | `apache-2.0` | Math theorem proving |
| DeepSeek-Prover-V2 7B/671B | DeepSeek | 2025-04-30 | 7B, 671B | no license tag on the repo (U) | Lean 4 prover |
| QwQ-32B | Qwen | 2025-03-05 | 32.8B | `apache-2.0` | Superseded by Qwen3 and later thinking modes. Config context 40,960 |
| Magistral-Small-2509 | Mistral | 2025-09-12 | 24B | `apache-2.0` | Also Ministral-3-{8,14}B-Reasoning-2512 |
| Phi-4-reasoning / -plus, Phi-4-mini-reasoning, Phi-4-mini-flash-reasoning | Microsoft | 2025-04 to 2025-06 | 14.7B, 3.8B | `mit` | |
| Olmo-3.1-32B-Think | Ai2 | 2025-12-10 | 32B | `apache-2.0` | |
| Falcon-H1R-7B | TII | 2025-10-29 | 7.6B | `other` (`falcon-llm-license`) | |
| Leanstral (2603, 1.5-119B-A6B) | Mistral | 2026-03 / 2026-07 | 119B-A6B | `apache-2.0` | Lean-focused |
| Intern-S1 / S2 | Shanghai AI Lab | 2025–2026 | up to 397B | `apache-2.0` | Science-focused multimodal |

### 2.3 Code models

| Model | Org | Repo created | Size | Context (config) | License |
|---|---|---|---|---|---|
| Qwen3-Coder-Next | Qwen | 2026-01-30 | 79.7B MoE (512 experts, 10 active) | 262,144 | `apache-2.0` |
| Qwen3-Coder-30B-A3B-Instruct / 480B-A35B | Qwen | 2025-07 | 30.5B; 480B | 262,144 | `apache-2.0` |
| Devstral-Small-2-24B-Instruct-2512 | Mistral | 2025-11-28 | 24B | 393,216 | `apache-2.0` |
| Devstral-2-123B-Instruct-2512 | Mistral | 2025-11-28 | 123B | U | `other`, no `license_name`: **needs review** |
| Codestral-22B-v0.1 | Mistral | 2024-05-29 | 22.2B | 32,768 | `other` (`mnpl`, Mistral Non-Production License) |
| Mamba-Codestral-7B-v0.1 | Mistral | 2024-07-16 | 7B | U | `apache-2.0` |
| DeepSeek-Coder-V2-Lite-Instruct / V2 (0724) | DeepSeek | 2024-06 to 2024-09 | 15.7B (2.4B active, U); 236B | 163,840 | `other` (`deepseek-license`) |
| StarCoder2 3B/7B/15B | BigCode | 2024-02 | 3B, 7B, 16B | 16,384 (sliding window 4,096) | `bigcode-openrail-m` |
| CodeGemma 1.1 2B/7B | Google | 2024-04 to 2024-06 | 2B, 7B | U (config gated) | `gemma`, gated `manual`. Legacy |
| Kimi-K2.7-Code | Moonshot | 2026-06-11 | 1T-class (U) | U | `other` |
| Yi-Coder 1.5B/9B | 01.AI | 2024-08 | 1.5B, 9B | U | `apache-2.0` |
| North-Mini-Code-1.0 | Cohere Labs | 2026-06-05 | U | U | `apache-2.0` |

### 2.4 Vision and multimodal (image or video in, text out)

| Model | Org | Repo created | Size | Context | License | Notes |
|---|---|---|---|---|---|---|
| Qwen3.5 / 3.6 / 3.8 / Qwen4 (native VL) | Qwen | 2026 | see 2.1 | see 2.1 | `apache-2.0` (most) | Qwen's VL capability is folded into the main line since Qwen3.5 (`image-text-to-text`) |
| Qwen3-VL 2B/4B/8B/32B/30B-A3B/235B-A22B (Instruct/Thinking) | Qwen | 2025-09/10 | 8.77B (8B) | 262,144 (config) | `apache-2.0` | |
| InternVL3.5 1B to 241B-A28B (+Flash) | OpenGVLab | 2025-08/09 | 8.5B (8B) | 40,960 (8B, config) | `apache-2.0` | `InternVL3_5-*-HF` variants exist for native transformers. The original repos use custom code (`trust_remote_code`; check for `auto_map`) |
| Pixtral-12B-2409 | Mistral | 2024-09-11 | 12B + 400M vision encoder | 128k (O-card) | `apache-2.0` | Pixtral-Large-2411: `other` |
| Gemma 4 (all sizes) | Google | 2026-03 to 2026-05 | see 2.1 | 128K/256K | `apache-2.0` | Image on all; audio on E2B, E4B, 12B |
| Llama 3.2 Vision 11B/90B; Llama 4 | Meta | 2024-09; 2025-04 | 11B, 90B; 109B, 400B | 128k; 10M/1M | `llama3.2`; `llama4` | Llama 3.2 AUP has an EU clause for multimodal models. See `licenses.md` |
| LLaVA-OneVision (Qwen2 0.5B/7B/72B) | `llava-hf` (C, community conversions of the LLaVA project) | 2024-08 | 8.03B (7B) | U | `apache-2.0` | Legacy reference architecture. LLaVA-NeXT variants carry `llama2`/`llama3`/`other` tags |
| Molmo3 4B/8B | Ai2 | 2026-11/12 | 4B, 8B | U | `apache-2.0` | |
| Command A+ (vision) | Cohere Labs | 2026-05-11 | 218B / 25B | 128K | `apache-2.0` | |
| Nemotron-3.5-Super-VL-120B-A12B | NVIDIA | 2026-10-12 | 120B / 12B | U | `other` | |

### 2.5 Audio: speech-to-text and text-to-speech

| Model | Org | Repo created | Size | License | Notes |
|---|---|---|---|---|---|
| whisper-large-v3-turbo | OpenAI | 2024-10-01 | 809M (`safetensors.total` 808,878,080) | `mit` | Note: `whisper-large-v3` and earlier carry `apache-2.0` on HF |
| faster-whisper-large-v3 (CTranslate2) | Systran (C) | 2023-11-23 | ~3.09 GB `model.bin` (CTranslate2 format, not pickle) | `mit` | Engine: SYSTRAN/faster-whisper. Turbo conversions exist in community repos (C, U) |
| parakeet-tdt-0.6b-v3 | NVIDIA | 2025-08-04 | 627M | `cc-by-4.0` | Newer `parakeet-unified-en-0.6b` (2026-04-07): `other` (`nvidia-open-model-license`) |
| canary-1b-v2, canary-qwen-2.5b | NVIDIA | 2025-06/08 | 1B, 2.5B | `cc-by-4.0` | `canary-1b` (2024) was `cc-by-nc-4.0` |
| Qwen3-ASR 0.6B/1.7B | Qwen | 2026-01-28 | 2.35B (1.7B repo, `safetensors.total`) | `apache-2.0` | |
| cohere-transcribe-2.0 (+nano) | Cohere Labs | 2026-12-04 | U | `apache-2.0` | |
| Voxtral Mini 3B / Small 24B / Mini-4B-Realtime | Mistral | 2025-07; 2026-01 | 3B, 24B, 4B | `apache-2.0` | |
| granite-speech-5.0-2b | IBM | 2026-10-07 | 2B | `apache-2.0` | |
| **TTS** Kokoro-82M | hexgrad | 2024-12-26 | 82M (O-card) | `apache-2.0` | Weights ship as `.pth` (pickle), so loading needs `weights_only` handling (see `ai-security.md`) |
| **TTS** Piper voices | rhasspy, https://huggingface.co/rhasspy/piper-voices | repo 2023-06-22, last modified 2026-12-14 | ONNX voices (~12.8 GB total repo) | repo tag `mit` | Each voice is trained on a dataset with its own license, so the per-voice `MODEL_CARD` must be checked (U). Engine moved to OHF-Voice/piper1-gpl (U) |
| **TTS** Qwen3-TTS-12Hz 0.6B/1.7B | Qwen | 2026-01-21 | 0.6B, 1.7B | `apache-2.0` | |
| **TTS** Voxtral-4B-TTS-2603 | Mistral | 2025-11-17 (repo) | 4B | `cc-by-nc-4.0` | Non-commercial |
| **TTS** GLM-TTS | Z.ai | 2025-12-10 | U | `mit` | |

### 2.6 Embeddings

| Model | Org | Repo created | Params | Max positions (config) | License |
|---|---|---|---|---|---|
| bge-m3 | BAAI | 2024-01-27 | ~568M (U; repo has `pytorch_model.bin` + ONNX, no HF-computed safetensors count) | 8,194 | `mit` |
| Qwen3-Embedding 0.6B/4B/8B | Qwen | 2025-06-03 | 596M; 7.57B | 32,768 (0.6B); 40,960 (8B) | `apache-2.0` |
| Qwen3-VL-Embedding 2B/8B | Qwen | 2026-01-07 | 2B, 8B | U | `apache-2.0` |
| embeddinggemma-2 | Google | 2026-09-14 | 744M | 262,144 | `apache-2.0` |
| nomic-embed-text-v2-moe | Nomic | 2025-02-07 | 475M (8 experts) | U | `apache-2.0` |
| multilingual-e5-large-instruct | Microsoft (`intfloat`) | 2024-02-08 | 560M | 514 | `mit` |
| gte-multilingual-base | Alibaba-NLP | 2024-07-20 | 305M | 8,192 | `apache-2.0`. Custom code (`GteModel`), so `trust_remote_code` is needed (U; verify `auto_map`) |
| Mistral-Multimodal-Embed-1B | Mistral | 2026-11-18 | ~1B | U | `apache-2.0` |
| jina-embeddings-v5-omni (nano/small) | Jina AI | 2026-03/04 | U | U | `cc-by-nc-4.0` (non-commercial) |
| UEmbed 2B/4B/9B; core-emb 2B/8B | Alibaba-NLP | 2026-07/08 | 2B to 9B | U | `cc-by-4.0` |

### 2.7 Rerankers

| Model | Org | Repo created | Params | License |
|---|---|---|---|---|
| bge-reranker-v2-m3 | BAAI | 2024-03-15 | 568M | `apache-2.0` |
| Qwen3-Reranker 0.6B/4B/8B | Qwen | 2025-05-29 / 06-03 | 596M (0.6B) | `apache-2.0` |
| Qwen3-VL-Reranker 2B/8B | Qwen | 2026-01-07 | 2B, 8B | `apache-2.0` |
| jina-reranker-v3 / v3.5 | Jina AI | 2025-09-18 / 2026-07-14 | 597M (v3) | `cc-by-nc-4.0` |
| gte-multilingual-reranker-base / gte-reranker-modernbert-base | Alibaba-NLP | 2024-07 / 2025-01 | ~300M / ~150M (U) | `apache-2.0` |
| Nemotron-3.5-Rerank 1B/8B | NVIDIA | 2026-10/11 | 1B, 8B | `other` |

### 2.8 Other: image generation, OCR and document parsing, detection

| Model | Org | Repo created | Size | License | Notes |
|---|---|---|---|---|---|
| FLUX.1 [schnell] | Black Forest Labs | 2024-07-31 | 11.9B (transformer) | `apache-2.0`. Gated `auto` | The repo is gated even though the license is Apache-2.0 |
| FLUX.1 [dev] | Black Forest Labs | 2024-07-31 | 11.9B | `other` (`flux-1-dev-non-commercial-license`). Gated `auto` | |
| FLUX.2 [dev]; FLUX.2 [klein] 9B | Black Forest Labs | 2025-11-22; 2026-01-14 | 9B (klein) | `other` (`flux-non-commercial-license`). Gated `auto` | |
| FLUX.2 [klein] 4B | Black Forest Labs | 2026-01-14 | 3.9B | `apache-2.0` | Card: "Open weights available for commercial use under the Apache 2.0 license" |
| flux-3-image-klein | Black Forest Labs | 2026-10-13 | U | `other` | |
| Stable Diffusion 3.5 Medium / Large | Stability AI | 2024-10 | 2.5B (Medium) | `other` (`stabilityai-ai-community`). Gated `auto` | SDXL: `openrail++` |
| Qwen-Image-2.1 | Qwen | 2026-09-14 | U | `other` (`qwen-research`) | Research license, not Apache |
| DeepSeek-OCR-2 | DeepSeek | 2026-01-27 | 3.39B | `apache-2.0` | DeepSeek-OCR (v1): `mit` |
| GLM-OCR | Z.ai | 2026-01-30 | 1.33B | `mit` | |
| granite-docling-v2-2b | IBM | 2026-11-23 | 2.68B | `apache-2.0` | |
| Unlimited-OCR / -2 | Baidu | 2026-06 / 2026-10 | U | `mit` | |
| surya-ocr-2 / 2.5, chandra-ocr-2 | Datalab | 2026 | U | `openrail` (check for a modified revenue-threshold license in the repo, U) | |
| RT-DETRv2 (r18vd and others) | PekingU (author repos) | 2025-01-31 | 20.2M (r18vd) | `apache-2.0` | Native in transformers |
| DETR ResNet-50 | Meta (`facebook`) | 2022 | ~41M (U) | `apache-2.0` | |
| YOLOv8 / YOLO11 / YOLO26 | Ultralytics | 2024 onward | U | **`agpl-3.0`** | AGPL obligations apply to network use. `.pt` files are pickle |

---

## 3. Notable facts that contradict common assumptions (as of 2026-12-15)

1. **Gemma 4 is tagged `apache-2.0` on HF.** Gemma 1–3 used the `gemma` license tag (Gemma Terms of Use). The catalog must not hardcode "Gemma means Gemma ToU". Specialized derivatives differ: MedGemma 2 is `health-ai-developer-foundations`. Verify the license text in `licenses.md`.
2. **Cohere Command A+ is `apache-2.0`**, while all earlier Command/Aya open weights are `cc-by-nc-4.0`. The license varies *within* a family.
3. **Qwen is not uniformly Apache.** The flagship Qwen3.8-2.4T-A95B is `other` (`qwen3.8-max`), and Qwen-Image-2.1 is `other` (`qwen-research`).
4. **Z.ai GLM-5.3 moved to `other` (`glm-5.3`)**, while GLM-5.3-Flash and earlier GLM versions are `mit`.
5. **Mistral's largest 2026 models (Large 4, Medium 3.5, Devstral 2 123B) carry `license: other` without a `license_name`.** Their smaller models remain Apache-2.0. According to `licenses.md`, Devstral 2 123B and Medium 3.5 use a "Modified MIT" with a revenue cap, and Large 4 uses an "Ecosystem Open-Weight License". The catalog needs a per-repo override list for these.
6. **Meta has published no new open-weight Llama** in `meta-llama` since April 2025 (newest repo created 2025-04-28).
7. **No public API exists for the Ollama library.** The registry is OCI-like and content-addressed, but cannot be listed.
8. **Parameter counts from `safetensors.total` are misleading** for MoE models with extra embeddings or MTP layers, and for packed quant formats. Examples: Qwen4-35B-A3B reports 56.8B, and granite-4.2-8b-mxfp4 reports 5.06B.

---

## 4. Seed catalog (bootstrap data only; refresh from the API before use)

**About the seed rows:**

- **What a row holds:** HF API metadata at the listed commit (first 12 characters of `sha`) on 2026-12-15.
- **Params:** `safetensors.total` (O-API) unless marked. For MoE models, active parameters come from the O-card.
- **Ctx:** O-card where available, otherwise `config.max_position_embeddings` (O-API).
- **Disk:** sum of `.safetensors` bytes in the repo at that SHA (O-API `tree`). It may include duplicate formats (marked "dup"), so it is **not** a memory estimate.
- **Gated:** `false`, `auto`, or `manual`.
- **Prov:** provenance per row. For example, "O-API; ctx O-card".
- **Confidence:** high unless marked.

| # | Repo (HF) | Type | Created (repo) | SHA@2026-12-15 | Params | Ctx | Modalities in | License tag | Gated | Disk (safetensors, GB) | Prov |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Qwen/Qwen4-35B-A3B | LLM (MoE, hybrid attn) | 2026-12-03 | c93e56b88723 | 56.8B stored (35B + 20B n-gram emb + 2B MTP; 3B active) | 1,048,576 | text, image | apache-2.0 | false | 113.65 | O-API; params, ctx O-card |
| 2 | Qwen/Qwen3.8-27B | LLM (hybrid attn) | 2026-08-05 | 37561816e66b | 27.8B | 262,144 (ext. 1M) | text, image | apache-2.0 | false | 55.56 | O-API; ctx O-card |
| 3 | Qwen/Qwen3.5-9B | LLM (hybrid attn) | 2026-02-27 | c20223623576 | 9.65B | 262,144 | text, image | apache-2.0 | false | 19.31 | O-API |
| 4 | Qwen/Qwen3.5-4B | LLM | 2026-02-27 | 851bf6e806ef | 4.66B | 262,144 | text, image | apache-2.0 | false | 9.32 | O-API |
| 5 | meta-llama/Llama-3.1-8B-Instruct | LLM | 2024-07-18 | 0e9e39f249a1 | 8.03B | 128k | text | llama3.1 | manual | 16.06 (+16.06 `original/*.pth`) | O-API; ctx O-card (GitHub) |
| 6 | meta-llama/Llama-3.2-3B-Instruct | LLM | 2024-09-18 | 0cb88a4f764b | 3.21B | 128k | text | llama3.2 | manual | 6.43 (+`.pth`) | O-API; ctx O-card |
| 7 | meta-llama/Llama-3.3-70B-Instruct | LLM | 2024-11-26 | 6f6073b42301 | 70.6B | 128k | text | llama3.3 | manual | 141.11 (+`.pth`) | O-API; ctx O-card |
| 8 | meta-llama/Llama-4-Scout-17B-16E-Instruct | LLM (MoE) | 2025-04-02 | 92f3b1597a19 | 108.6B (17B active) | 10M | text, image | other (llama4) | manual | 217.28 | O-API; O-card |
| 9 | deepseek-ai/DeepSeek-V4-Flash | LLM (MoE) | 2026-04-22 | 60d8d70770c6 | 284B / 13B active | 1M | text | mit | false | 159.62 (FP4+FP8) | O-API; O-card |
| 10 | deepseek-ai/DeepSeek-V3.2 | LLM (MoE, MLA) | 2025-12-01 | a7e62ac04ecb | 685B stored (671B-class) | 163,840 | text | mit | false | 689.48 (FP8) | O-API |
| 11 | deepseek-ai/DeepSeek-R1-0528-Qwen3-8B | Reasoning | 2025-05-29 | 6e8885a6ff5c | 8.19B | 131,072 | text | mit | false | 16.38 | O-API |
| 12 | mistralai/Ministral-3-8B-Instruct-2512 | LLM | 2025-10-31 | d2ff65a33fc5 | 8.9B (FP8) | 262,144 | text, image | apache-2.0 | false | 20.84 (dup) | O-API |
| 13 | mistralai/Mistral-Small-4-119B-2603 | LLM (MoE, MLA-style `kv_lora_rank`) | 2026-01-23 | 7ecb947bde38 | 119B / 6.5B active | 256k | text, image | apache-2.0 | false | 241.85 (dup) | O-API; O-card |
| 14 | mistralai/Magistral-Small-2509 | Reasoning | 2025-09-12 | a31cc96ab10c | 24.0B | 131,072 | text, image | apache-2.0 | false | 96.05 (dup) | O-API |
| 15 | google/gemma-4-E4B-it | LLM (on-device) | 2026-03-02 | 4ecc2ba63bca | 8.0B stored (4.5B effective) | 128K | text, image, audio | apache-2.0 | false | 15.99 | O-API; O-card |
| 16 | google/gemma-4-26B-A4B-it | LLM (MoE) | 2026-03-11 | 4d7ae4984b7d | 25.8B (~4B active, per name; U) | 256K | text, image | apache-2.0 | false | 51.61 | O-API; ctx O-card |
| 17 | google/gemma-4-31B-it | LLM | 2026-03-11 | 842da3794eaa | 31.3B | 256K | text, image | apache-2.0 | false | 62.55 | O-API; O-card |
| 18 | microsoft/Phi-4-mini-instruct | LLM (small) | 2025-02-19 | cfbefacb9925 | 3.84B | 131,072 | text | mit | false | 7.67 | O-API |
| 19 | microsoft/Phi-4-reasoning-plus | Reasoning | 2025-04-17 | 69baf8528e1b | 14.7B | 32,768 | text | mit | false | 29.32 | O-API |
| 20 | ibm-granite/granite-4.2-30b | LLM | 2026-08-07 | 9e668ce1c538 | 29.3B | 128K (ext. 512K) | text | apache-2.0 | false | 58.55 | O-API; O-card |
| 21 | CohereLabs/command-a-plus-05-2026-bf16 | LLM (MoE) | 2026-05-11 | 5fb6fde5fd12 | 218B / 25B active | 128K | text, image | apache-2.0 | false | 437.5 | O-API; O-card |
| 22 | zai-org/GLM-4.7-Flash | LLM (MoE, MLA) | 2026-01-19 | 7dd20894a642 | 31.2B | 202,752 | text | mit | false | 62.44 | O-API |
| 23 | allenai/Olmo-3.1-32B-Instruct | LLM (fully open) | 2025-12-10 | ac0587e4a774 | 32.2B | 65,536 | text | apache-2.0 | false | 64.47 | O-API |
| 24 | openai/gpt-oss-20b | LLM (MoE, MXFP4) | 2025-08-04 | 6cee5e81ee83 | 21B / 3.6B active | 131,072 | text | apache-2.0 | false | 27.52 (dup; +13.75 `metal/`) | O-API; O-card |
| 25 | openai/gpt-oss-120b | LLM (MoE, MXFP4) | 2025-08-04 | b5c939de8f75 | 117B / 5.1B active | 131,072 | text | apache-2.0 | false | 130.5 (dup) | O-API; O-card |
| 26 | nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-BF16 | LLM (hybrid Mamba/MoE) | 2025-12-04 | bf77c3174f68 | 31.6B (~3B active) | 262,144 | text | other (nvidia-nemotron-open-model-license) | false | 63.16 | O-API; O-card |
| 27 | tiiuae/Falcon-H1R-7B | Reasoning (hybrid) | 2025-10-29 | a6f74bf18138 | 7.59B | 262,144 | text | other (falcon-llm-license) | false | 15.17 | O-API |
| 28 | MiniMaxAI/MiniMax-M2.7 | LLM (MoE) | 2026-04-09 | 0a6536713b0b | 229B (FP8) | 204,800 | text | other | false | 230.13 | O-API |
| 29 | moonshotai/Kimi-K2.6 | LLM (MoE, MLA) | 2026-04-14 | 7eb5002f6aad | 1T / 32B active | 256K | text, image | other (modified-mit) | false | 595.18 | O-API; O-card |
| 30 | Qwen/Qwen3-Coder-30B-A3B-Instruct | Code (MoE) | 2025-07-31 | b2cff646eb4b | 30.5B | 262,144 | text | apache-2.0 | false | 61.07 | O-API |
| 31 | Qwen/Qwen3-Coder-Next | Code (MoE) | 2026-01-30 | a7fbcb5c0e12 | 79.7B | 262,144 | text | apache-2.0 | false | 159.36 | O-API |
| 32 | mistralai/Devstral-Small-2-24B-Instruct-2512 | Code / agentic | 2025-11-28 | d9ff3a2e073c | 24.0B (FP8) | 393,216 | text, image | apache-2.0 | false | 51.59 (dup) | O-API |
| 33 | bigcode/starcoder2-15b | Code (base) | 2024-02-20 | 46d44742909c | 16.0B (F32 stored) | 16,384 | text | bigcode-openrail-m | false | 63.83 | O-API |
| 34 | Qwen/Qwen3-VL-8B-Instruct | Vision-language | 2025-10-11 | 0c351dd01ed8 | 8.77B | 262,144 | text, image, video | apache-2.0 | false | 17.53 | O-API |
| 35 | OpenGVLab/InternVL3_5-8B | Vision-language | 2025-08-25 | 9bb6a56ad9cc | 8.53B | 40,960 | text, image | apache-2.0 | false | 17.06 | O-API (custom code: check `auto_map`) |
| 36 | mistralai/Pixtral-12B-2409 | Vision-language | 2024-09-11 | a5ca2b7a9421 | 12B + 0.4B | 128k | text, image | apache-2.0 | false | 25.37 | O-API; O-card |
| 37 | openai/whisper-large-v3-turbo | ASR | 2024-10-01 | 41f01f3fe87f | 809M | 30 s audio windows | audio | mit | false | 1.62 | O-API |
| 38 | Systran/faster-whisper-large-v3 | ASR (CTranslate2) | 2023-11-23 | edaa852ec7e1 | ~1.55B (U) | 30 s windows | audio | mit | false | n/a (3.09 GB `model.bin`, CT2) | C |
| 39 | nvidia/parakeet-tdt-0.6b-v3 | ASR | 2025-08-04 | 541d1f99c6b0 | 627M | U | audio | cc-by-4.0 | false | 2.51 (+`.nemo`, GGUF) | O-API |
| 40 | hexgrad/Kokoro-82M | TTS | 2024-12-26 | f3ff3571791e | 82M | n/a | text | apache-2.0 | false | n/a (`.pth` pickle, 0.36 GB) | O-API; O-card |
| 41 | rhasspy/piper-voices | TTS (ONNX voices) | 2023-06-22 | 58a8b9408e89 | per voice | n/a | text | mit (repo; per-voice dataset licenses U) | false | n/a (ONNX 12.79 GB total) | O-API |
| 42 | BAAI/bge-m3 | Embedding | 2024-01-27 | 5617a9f61b02 | ~568M (U) | 8,194 | text | mit | false | n/a (`.bin` pickle + ONNX) | O-API |
| 43 | Qwen/Qwen3-Embedding-0.6B | Embedding | 2025-06-03 | 97b0c614be4d | 596M | 32,768 | text | apache-2.0 | false | 1.19 | O-API |
| 44 | Qwen/Qwen3-Embedding-8B | Embedding | 2025-06-03 | 1d8ad4ca9b3d | 7.57B | 40,960 | text | apache-2.0 | false | 15.13 | O-API |
| 45 | nomic-ai/nomic-embed-text-v2-moe | Embedding | 2025-02-07 | 1066b6599d09 | 475M | U | text | apache-2.0 | false | 1.90 | O-API (custom code, U) |
| 46 | intfloat/multilingual-e5-large-instruct | Embedding | 2024-02-08 | 274baa43b0e1 | 560M | 514 | text | mit | false | 1.12 | O-API |
| 47 | google/embeddinggemma-2 | Embedding | 2026-09-14 | f9972ac22e69 | 744M | 262,144 | text | apache-2.0 | false | 1.49 | O-API |
| 48 | BAAI/bge-reranker-v2-m3 | Reranker | 2024-03-15 | 953dc6f6f85a | 568M | 8,194 | text | apache-2.0 | false | 2.27 | O-API |
| 49 | Qwen/Qwen3-Reranker-0.6B | Reranker | 2025-05-29 | e61197ed4502 | 596M | 40,960 | text | apache-2.0 | false | 1.19 | O-API |
| 50 | jinaai/jina-reranker-v3 | Reranker | 2025-09-18 | d7d7e73b6ea1 | 597M | 131,072 | text | cc-by-nc-4.0 | false | 1.19 | O-API |
| 51 | black-forest-labs/FLUX.1-schnell | Text-to-image | 2024-07-31 | 169573f54945 | 11.9B (transformer) | n/a | text | apache-2.0 | auto | 57.84 (dup) | O-API |
| 52 | black-forest-labs/FLUX.2-klein-4B | Text/image-to-image | 2026-01-14 | e7b7dc27f91d | 3.88B | n/a | text, image | apache-2.0 | false | 23.72 (incl. text encoder, U) | O-API; O-card |
| 53 | stabilityai/stable-diffusion-3.5-medium | Text-to-image | 2024-10-29 | 176701ef482b | 2.47B (MMDiT) | n/a | text | other (stabilityai-ai-community) | auto | 48.85 (dup) | O-API |
| 54 | deepseek-ai/DeepSeek-OCR-2 | OCR / doc VLM | 2026-01-27 | aaa02f381194 | 3.39B (MoE) | 8,192 | image, text | apache-2.0 | false | 6.78 | O-API |
| 55 | ibm-granite/granite-docling-v2-2b | Document conversion | 2026-11-23 | 1188de9c73d1 | 2.68B | 131,072 | image, text | apache-2.0 | false | 5.37 | O-API |
| 56 | zai-org/GLM-OCR | OCR | 2026-01-30 | 2e85a62840cc | 1.33B | 131,072 | image | mit | false | 2.65 | O-API |
| 57 | PekingU/rtdetr_v2_r18vd | Object detection | 2025-01-31 | 5650961749fa | 20.2M | n/a | image | apache-2.0 | false | 0.08 | O-API |

**Seed policy recommendations:**

- **Ship a curated list of repo IDs only**, not the facts. All other columns are fetched on first run and cached with timestamps.
- **Default-visible set:** permissive licenses (`apache-2.0`, `mit`) plus gated or restricted models shown with clear badges. Non-commercial (`cc-by-nc-*`, `flux-*-non-commercial-*`), research (`qwen-research`, `mnpl`), and `other`-without-name models are hidden behind a license acknowledgment flow (see `licenses.md`).
- **Default runtime formats:** GGUF (llama.cpp/Ollama) for local CPU/GPU, and safetensors for vLLM/transformers. Exclude repos whose only weights are pickle (`.bin`, `.pt`, `.pth`, `.ckpt`) unless the user explicitly overrides (see `ai-security.md`).

---

## 5. Memory estimation

### 5.1 Components

```
M_total ≈ M_weights + M_kv + M_state + M_activations + M_runtime_overhead (+ M_encoders for multimodal)
```

### 5.2 Weights

**Exact method (preferred):** the sum of the byte sizes of the weight files the runtime will load. Take this from HF `tree` or `paths-info` (`size`), or from the Ollama manifest model layer `size`.

- For GGUF, the in-memory size is approximately the file size, because llama.cpp memory-maps the file. Some tensors may be duplicated or repacked for a particular backend (U, backend-dependent).
- For safetensors loaded in the stored dtype, in-memory size is approximately file size. On-the-fly quantization (for example bitsandbytes, FP8 online quantization) changes it.

**Approximate method** (when only the parameter count is known):

```
M_weights ≈ P × bpw / 8   bytes
```

Bits per weight (bpw) for common formats, derived from ggml block layouts in `ggml/src/ggml-common.h` (`static_assert` sizes), with QK_K = 256 and QK4_0 = QK8_0 = QK_MXFP4 = 32:

| Format | Block layout | bpw | Prov |
|---|---|---|---|
| F32 | n/a | 32 | definition |
| BF16 / F16 | n/a | 16 | definition |
| FP8 (E4M3/E5M2) | plus per-tensor or per-block scales | ~8 + scales | definition, E |
| Q8_0 | fp16 scale + 32 × int8 = 34 B / 32 | 8.5 | O (ggml) |
| Q6_K | 210 B / 256 | 6.5625 | O (ggml) |
| Q5_K | 176 B / 256 | 5.5 | O (ggml) |
| Q4_K | 144 B / 256 | 4.5 | O (ggml) |
| Q4_0 | fp16 scale + 16 B = 18 B / 32 | 4.5 | O (ggml) |
| MXFP4 | 1 B E8M0 scale + 16 B = 17 B / 32 | 4.25 | O (ggml) |
| Q4_K_M, Q5_K_M (mixes) | Q4_K/Q5_K with some tensors (for example `attn_v`, `ffn_down`, output) at higher precision | ~4.8–5.0 and ~5.6–5.8 | E (varies per architecture; use the real file size) |

**Worked check against an O-source:** the HF Llama 3.1 blog lists 8B weights at FP16/FP8/INT4 as 16/8/4 GB and 70B as 140/70/35 GB (https://huggingface.co/blog/llama31, published 2024-07-23). The measured `.safetensors` total for Llama-3.1-8B-Instruct is 16.06 GB (O-API), which matches P × 2 bytes.

**MoE:** *all* experts must be resident (or offloaded) unless the runtime supports expert offload. Memory scales with **total** parameters; compute and memory bandwidth per token scale with **active** parameters.

- Example: gpt-oss-20b has 21B total and 3.6B active (O-card), and the card says the 20b model fits in "16GB of memory" (not re-verified in this run; U).
- llama.cpp can place expert tensors on CPU through tensor-override options (U for current flag names; check `llama-server --help`).

### 5.3 KV cache (standard multi-head, GQA, or MQA attention)

```
M_kv = 2 × L_attn × n_kv_heads × d_head × T × B × s_kv   bytes
```

| Symbol | Meaning |
|---|---|
| 2 | one K tensor and one V tensor |
| L_attn | number of layers that keep a growing KV cache |
| n_kv_heads | `num_key_value_heads`: equals `num_attention_heads` for MHA, is smaller for GQA, and is 1 for MQA |
| d_head | `head_dim`, or `hidden_size / num_attention_heads` if `head_dim` is absent |
| T | tokens held (prompt plus generated) |
| B | concurrent sequences |
| s_kv | bytes per element: 2 for FP16/BF16, 1 for FP8 or q8_0 (+ scales) |

- **Check against an O-source:** Llama 3.1 8B has L = 32, n_kv = 8, d_head = 128, BF16, which gives 2 × 32 × 8 × 128 × 2 = 131,072 B = 128 KiB per token. That is 0.125 GiB per 1k tokens and 16 GiB at 128k, matching the HF blog table (0.125 GB at 1k, 15.62 GB at 128k).
- **GQA** (Ainslie et al., 2023, arXiv:2305.13245) reduces KV by `num_attention_heads / num_key_value_heads` compared with MHA. Llama 3.x uses GQA (O-card).
- **Sliding-window layers** cap T at the window W for those layers. Transformers documents that for sliding-window or chunked attention "the cache will stop growing when the layers using these types of attention have reached their maximum size" (https://huggingface.co/docs/transformers/en/kv_cache). With `layer_types` from `config.json`:

```
M_kv = 2 × n_kv × d_head × s_kv × B × [ L_full × T + L_sliding × min(T, W) ]
```

(`num_key_value_heads` and `head_dim` can differ between global and local layers. For example, Gemma 4 31B has `num_global_key_value_heads=4`, `global_head_dim=512` and local `num_key_value_heads=16`, `head_dim=256`, plus `attention_k_eq_v=true`. The estimator must read per-layer-type fields. Where semantics are unclear (`attention_k_eq_v`), it should compute an upper bound and mark the result E.)

### 5.4 MLA (Multi-head Latent Attention: DeepSeek V2/V3, Kimi K2, GLM-4.7-Flash, Mistral Small 4)

- **How it works:** MLA caches one compressed latent per token per layer plus a decoupled RoPE key, instead of per-head K and V.
- **Effect:** DeepSeek-V2 reports that MLA "reduces the KV cache by 93.3%" compared with DeepSeek 67B (arXiv:2405.04434).
- **Formula** (no factor 2, assuming the runtime caches the latent, as vLLM and SGLang do for DeepSeek; U for every runtime):

```
M_kv(MLA) ≈ L × (kv_lora_rank + qk_rope_head_dim) × T × B × s_kv
```

- **Example (E):** DeepSeek-V3.2 has L = 61, `kv_lora_rank` = 512, `qk_rope_head_dim` = 64, BF16. That gives 61 × 576 × 2 = 70,272 B ≈ 68.6 KiB per token, about 11 GiB at 163,840 tokens.
  - V3.2's DeepSeek Sparse Attention adds an indexer cache, which is not included (U).
  - A runtime that expands MLA into per-head K/V (naive implementation) uses far more memory.

### 5.5 Hybrid architectures (linear attention or state-space layers)

- **Which layers grow:** only full-attention layers grow with T. Linear-attention (for example Gated DeltaNet in Qwen3.5 and later, `layer_types: linear_attention`) and Mamba-2 layers keep a **fixed-size state per sequence**: `M_state` is independent of T.
- **Qwen3.5-9B (E):** 8 of 32 layers are full attention, with `num_key_value_heads`=4 and `head_dim`=256. KV = 2 × 8 × 4 × 256 × 2 B = 32 KiB per token, so about 8 GiB at 262,144 tokens.
  - Linear state per sequence is roughly 24 layers × `linear_num_value_heads`(32) × `linear_key_head_dim`(128) × `linear_value_head_dim`(128) × s. That is about 24 MiB at BF16, or 48 MiB if the state is kept in FP32 (runtime-dependent, U), plus small conv states.
- **Nemotron-3-Nano-30B-A3B:** 6 attention layers only (O-card), so KV per token is very small. With `num_key_value_heads`=2 and `head_dim`=128: 2 × 6 × 2 × 128 × 2 = 6 KiB per token (E).
- **gpt-oss-20b (E):** 12 full and 12 sliding (W = 128) layers, `num_key_value_heads`=8, `head_dim`=64. KV is about 24 KiB per token for the full layers (3 GiB at 131,072 tokens) plus about 3 MiB for the sliding layers.
- **DeepSeek-V4** (`num_key_value_heads`=1, `head_dim`=512, `sliding_window`=128, plus "Compressed Sparse Attention" and "Heavily Compressed Attention" per the O-card) does **not** fit any of the formulas above. Use the runtime's own reported KV capacity (U).

### 5.6 Runtime overhead and activations

- **vLLM** (`vllm/config/cache.py`, main branch, read 2026-12-15): `gpu_memory_utilization` is "the fraction of GPU memory to be used for the model executor". If unspecified, it resolves to "1.0 with the extensible KV cache (sized from measured memory) and 0.92 otherwise".
  - Older vLLM releases defaulted to 0.9 (U; version-dependent).
  - vLLM profiles activations and allocates the remainder to paged KV blocks (PagedAttention, Kwon et al., arXiv:2309.06180).
  - FP8 KV cache: `kv_cache_dtype` = `auto` | `fp8_e4m3` | `fp8_e5m2` (https://docs.vllm.ai/en/stable/features/quantization/quantized_kvcache/).
- **llama.cpp server** (`tools/server/README.md`, master, read 2026-12-15):
  - `-c/--ctx-size` (0 means take it from the model)
  - `-ctk/-ctv` KV types `f32, f16, bf16, f8_e4m3, q8_0, q4_0, q4_1, iq4_nl, q5_0, q5_1` (default `f16`)
  - `-np/--parallel` slots
  - `--kv-unified`
  - `-ngl` (default `auto`)
  - `--fit on` (default on), with a 1024 MiB default per-device margin (`--fit-target`)
  - With a unified KV, the context is shared across slots, so per-slot context ≈ `ctx-size / n_parallel` unless `--kv-unified-per-slot` is set.
- **Transformers:** `DynamicCache` (default) grows with T. Quantized (`hqq`, `quanto`, `fp8`) and offloaded caches are available (https://huggingface.co/docs/transformers/en/kv_cache).
- **Rule-of-thumb overhead (E, low confidence):**
  - CUDA context and libraries: about 0.3–1 GiB per GPU.
  - Activations and compute buffers: a few hundred MiB to several GiB, growing with batch and prefill chunk size.
  - The catalog should apply a configurable safety margin (for example 10–15% of device memory, or the llama.cpp default of 1024 MiB) rather than a fixed constant.
- **Multimodal:** add vision or audio encoder weights (for example a ~400M vision encoder for Pixtral, or ~150–550M for Gemma 4 per the O-card) and the image-token KV. Image tokens count toward T.

### 5.7 Limits of these estimates (must be shown to users)

1. Runtime-specific allocation policy (paged blocks, unified KV, CUDA graphs, prefix cache) changes the real footprint. vLLM, by design, pre-allocates most of the device.
2. Architecture-specific attention (MLA, DSA indexers, compressed attention, shared-KV layers, K=V sharing) needs per-architecture code. The generic formula can be off by more than 10×.
3. Quant "names" (Q4_K_M and others) are mixes. Always prefer the actual file size.
4. CPU offload, mmap, and swap blur the line between "fits" and "runs fast". Report *fits in VRAM*, *fits in VRAM+RAM*, and *does not fit* separately.
5. Context length advertised on a card may require RoPE scaling (YaRN) that the runtime must be configured for. `max_position_embeddings` may differ from the card.
6. Values for gated models cannot be computed anonymously, because `config.json` is hidden.

**Recommendation:** implement `estimate(model, runtime, quant, ctx, parallel)` that reads `config.json` (`layer_types`, per-type KV heads and head dims, `kv_lora_rank`, `sliding_window`), uses actual file sizes, and labels each output **E** with the formula version. After first load, calibrate with the runtime's own reported numbers (llama.cpp logs KV buffer sizes; vLLM logs "KV cache" capacity) and store the measured value with the model SHA.

---

## 6. Open items and unverified points

- Ollama: confirm the full list of layer media types and any manifest-signing plans from the Ollama source code.
- ModelScope: find official REST documentation, or rely on the SDK only.
- DeepSeek-V4 and GLM-5.x sparse or compressed attention: obtain official KV-sizing guidance.
- Piper voices: per-voice dataset licenses.
- `trust_remote_code` requirements per seed model: automate detection through `config.json` `auto_map`. For example, InternVL3_5-8B (non-HF variant) and gte-multilingual-base likely require it (U).
- gpt-oss "fits in 16GB" claim and Gemma 4 `attention_k_eq_v` semantics: re-verify against the cards or the transformers source.

---

## Sources

All sources were accessed on 2026-12-15.

| Org | Title | URL | Type | Date (if known) |
|---|---|---|---|---|
| Hugging Face | Hub API Endpoints (points to the OpenAPI playground) | https://huggingface.co/docs/hub/api | docs | n/a |
| Hugging Face | Hub OpenAPI specification | https://huggingface.co/.well-known/openapi.json | API spec | n/a |
| Hugging Face | `huggingface_hub` `hf_api.py` (`ExpandModelProperty_T`, `list_repo_tree`, `get_paths_info`, `get_safetensors_metadata`) | https://github.com/huggingface/huggingface_hub/blob/main/src/huggingface_hub/hf_api.py | source code | main (v2.8.0.dev0) |
| Hugging Face | Hub rate limits | https://huggingface.co/docs/hub/rate-limits | docs | n/a |
| Hugging Face | Models API listing (per-org queries) | https://huggingface.co/api/models?author=Qwen&sort=createdAt&direction=-1 (and same for every org cited) | API | live |
| Hugging Face | Model info, tree, and paths-info for each seed repo | https://huggingface.co/api/models/{repo} | API | live |
| Hugging Face | Transformers: Cache strategies (KV cache) | https://huggingface.co/docs/transformers/en/kv_cache | docs | v5.27.0 |
| Hugging Face | Llama 3.1 – 405B, 70B & 8B with multilinguality and long context (memory tables) | https://huggingface.co/blog/llama31 | blog | 2024-07-23 |
| Meta | Llama 4 herd blog | https://ai.meta.com/blog/llama-4-multimodal-intelligence/ | blog | 2025-04-05 |
| Meta | llama-models model cards (3.1, 3.2, 3.3, 4) | https://github.com/meta-llama/llama-models/tree/main/models | model card | 2024-07-23; 2024-10-24; 2024-12-06; 2025-04-05 |
| Qwen | Qwen4-35B-A3B model card | https://huggingface.co/Qwen/Qwen4-35B-A3B | model card | repo 2026-12-03 |
| Qwen | Qwen3.8-27B model card | https://huggingface.co/Qwen/Qwen3.8-27B | model card | repo 2026-08-05 |
| DeepSeek | DeepSeek-V4-Flash model card | https://huggingface.co/deepseek-ai/DeepSeek-V4-Flash | model card | repo 2026-04-22 |
| DeepSeek | DeepSeek-V2 paper (MLA) | https://arxiv.org/abs/2405.04434 | paper | 2024-05-07 |
| Google | Gemma 4 31B-it model card | https://huggingface.co/google/gemma-4-31B-it | model card | repo 2026-03-11 |
| Mistral AI | Mistral-Small-4-119B-2603 model card | https://huggingface.co/mistralai/Mistral-Small-4-119B-2603 | model card | repo 2026-01-23 |
| Mistral AI | Pixtral-12B-2409 model card | https://huggingface.co/mistralai/Pixtral-12B-2409 | model card | repo 2024-09-11 |
| Moonshot AI | Kimi-K2.6 model card | https://huggingface.co/moonshotai/Kimi-K2.6 | model card | repo 2026-04-14 |
| Cohere Labs | Command A+ model card | https://huggingface.co/CohereLabs/command-a-plus-05-2026-bf16 | model card | repo 2026-05-11 |
| IBM | granite-4.2-30b model card | https://huggingface.co/ibm-granite/granite-4.2-30b | model card | 2026-08-25 |
| NVIDIA | NVIDIA-Nemotron-3-Nano-30B-A3B model card | https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-BF16 | model card | 2025-12-15 |
| OpenAI | gpt-oss-20b model card | https://huggingface.co/openai/gpt-oss-20b | model card | repo 2025-08-04 |
| OpenAI | whisper-large-v3-turbo model card | https://huggingface.co/openai/whisper-large-v3-turbo | model card | repo 2024-10-01 |
| Black Forest Labs | FLUX.2 [klein] 4B model card | https://huggingface.co/black-forest-labs/FLUX.2-klein-4B | model card | repo 2026-01-14 |
| hexgrad | Kokoro-82M model card | https://huggingface.co/hexgrad/Kokoro-82M | model card | repo 2024-12-26 |
| MiniMax | MiniMax-M2.7 model card | https://huggingface.co/MiniMaxAI/MiniMax-M2.7 | model card | repo 2026-04-09 |
| Ollama | Ollama Cloud docs | https://docs.ollama.com/cloud | docs | n/a |
| Ollama | Registry manifest (observed) | https://registry.ollama.ai/v2/library/qwen3/manifests/8b | API (undocumented) | live |
| Ollama | ollama.com `/api/tags` (observed, cloud models) | https://ollama.com/api/tags | API (undocumented) | live |
| ModelScope | Model info REST (observed) | https://modelscope.cn/api/v1/models/Qwen/Qwen3-8B | API (undocumented) | live |
| ModelScope | ModelScope SDK repository | https://github.com/modelscope/modelscope | source code | n/a |
| ggml-org | llama.cpp server README (KV and ctx flags) | https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md | docs | master |
| ggml-org | llama.cpp `ggml-common.h` (quant block sizes) | https://github.com/ggml-org/llama.cpp/blob/master/ggml/src/ggml-common.h | source code | master |
| ggml-org | llama.cpp quantize README | https://github.com/ggml-org/llama.cpp/blob/master/tools/quantize/README.md | docs | master |
| vLLM | `vllm/config/cache.py` (`gpu_memory_utilization`) | https://github.com/vllm-project/vllm/blob/main/vllm/config/cache.py | source code | main |
| vLLM | Quantized KV cache | https://docs.vllm.ai/en/stable/features/quantization/quantized_kvcache/ | docs | stable |
| Kwon et al. | Efficient Memory Management for LLM Serving with PagedAttention | https://arxiv.org/abs/2309.06180 | paper | 2023-09 |
| Ainslie et al. | GQA: Training Generalized Multi-Query Transformer Models | https://arxiv.org/abs/2305.13245 | paper | 2023-05 |
