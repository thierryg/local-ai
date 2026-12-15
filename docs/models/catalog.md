# Model catalog, refresh, security policy and memory estimates

This document describes the `local_ai_infra.models` package and the `local-ai models`
commands. Decisions: D-08 (dynamic catalog), D-09 (model security defaults), D-10 (memory
planner) in `docs/research/README.md`. Research: `docs/research/models.md`,
`docs/research/licenses.md`, `docs/research/ai-security.md` (all verified 2026-12-15).

## 1. Data model

The catalog is a list of entries (`local_ai_infra.models.schema.CatalogEntry`):

| Field | Meaning |
|---|---|
| `id` | Our stable id (`qwen3.5-9b`). Uncurated entries use `<org>--<repo>` |
| `name`, `organization`, `category` | Display data. Categories: `llm`, `reasoning`, `code`, `vision`, `audio`, `embedding`, `reranker`, `image`, `other` |
| `source.hf_repo` / `source.ollama` | Hugging Face repo id and/or Ollama `name:tag`. `source.hf_object_id` is the stable HF `_id` (survives org renames) |
| `curated` | `false` for entries discovered with `models search` / `hf:<org>/<repo>` |
| `modalities`, `parameters`, `active_parameters`, `context_length` | Facts, each with a provenance label |
| `license`, `license_name`, `license_url`, `gated` | HF license tag, free-text `license_name`, resolved link, gating (`false`, `auto`, `manual`) |
| `formats`, `quantizations`, `runtimes` | `gguf`/`safetensors`/`pickle`/`onnx`; GGUF quant names or stored dtypes; suggested runtimes (estimated from formats) |
| `sha` | Full 40-hex commit, only set by a refresh. `seed_sha` is the 12-char prefix of the research table and is never used to pin |
| `sha_history` | Every SHA seen by refreshes (last 20), so installed revisions stay reproducible |
| `files` | Per file at the pinned SHA: `path`, `size`, `sha256` (`lfs.oid`), `blob_oid` (git SHA-1) |
| `architecture` | Attention/MoE geometry from `config.json` at the pinned SHA (estimator input; `has_auto_map`) |
| `ollama_manifest` | Manifest digest and layers (`media_type`, `digest`, `size`) from the Ollama registry |
| `repo_weights_bytes` | Sum of `.safetensors` + `.gguf` bytes in the repo. May include duplicate formats: **not** a memory size |
| `provenance` | Label for every fact field (see below) |
| `retrieved_at` | ISO 8601 UTC time of the last retrieval |

### Provenance labels

| Label | Meaning | models.md |
|---|---|---|
| `official-api` | Read from the publisher's repo through the source API | O-API |
| `official-card` | Publisher's model card, blog or GitHub card | O-card |
| `community` | Third-party conversion or mirror | C |
| `estimated` | Computed by local-ai-infra from official inputs | E |
| `unverified` | Not confirmed by a primary source; every `null` value is `unverified` | U |

Validation rejects a fact that has a value but no label, unsafe file paths (`..`, absolute)
and malformed repo ids, SHAs and OCI digests.

### Storage

| Path | Content |
|---|---|
| `config/catalog/seed.yaml` (packaged) | **Bootstrap data only**: ~35 curated entries copied from models.md §4 with their provenance, retrieved 2026-12-15 |
| `/var/lib/local-ai/catalog/catalog.json` | Local catalog database (JSON, mode 0640), written through a transaction |
| `/var/lib/local-ai/models/<org>/<repo>/<sha>/` | Installed files |
| `/var/lib/local-ai/models/.incomplete/.../<file>.part` | Resumable downloads (same filesystem: the final `rename()` is atomic) |
| `/var/lib/local-ai/models.lock` | Lock file (JSON) |

When `catalog.json` is missing the seed is used (commands warn "catalog not refreshed yet").
Seed entries absent from `catalog.json` (added by an upgrade) are merged in on load.

## 2. Refresh from the Internet

`local-ai models refresh [ID...] [--dry-run]` queries, for each entry:

1. `GET {hf_endpoint}/api/models/<repo>?expand[]=sha,createdAt,lastModified,gated,cardData,safetensors,gguf,pipeline_tag,tags,config,baseModels`
2. `GET {hf_endpoint}/api/models/<repo>/tree/<sha>?recursive=true` (follows `Link: rel="next"`)
3. `GET {hf_endpoint}/<repo>/resolve/<sha>/config.json` when present; GGUF repos have none, so
   the single declared `base_model` config is read at its own current SHA (label `estimated`)
4. Ollama: `GET https://registry.ollama.ai/v2/library/<name>/manifests/<tag>` with
   `Accept: application/vnd.docker.distribution.manifest.v2+json` (digest from
   `Docker-Content-Digest`, else SHA-256 of the manifest). There is no Ollama library API.

`hf_endpoint` comes from `models.hf_endpoint` (default `https://huggingface.co`).

* **HTTP:** timeouts (30 s, connect 10 s), up to 4 retries with exponential backoff on 429 and
  5xx and on transport errors, honoring `Retry-After` (capped at 30 s). User-Agent is
  `local-ai-infra/<version>`: no host or user data.
* **Token:** `HF_TOKEN`, else `/etc/local-ai/tokens/hf_token` (warned if group-writable or
  world-readable). It is only sent to the `hf_endpoint` host (httpx drops it on cross-origin
  CDN redirects) and never logged: request logs contain method and URL only, and the console
  redacts `hf_...` patterns. Gated repos answer 401/403 with a hint to accept the terms.
* **Updates:** API values replace seed values and become `official-api`. Values the seed took
  from a model card (`official-card`, e.g. MoE parameter counts or advertised context) are kept
  and a `refresh:` note records the differing API value (`safetensors.total` misleads for
  packed formats, models.md §1.1). License fields are always overwritten.
* **Diff** shown to the operator: `new-entry`, `new-revision`, `license` (**WARN**), `gated`
  (WARN), `size`, `ollama-digest`. The diff is seed-aware: the seed SHA prefix and sizes within
  the seed rounding (1%) are not reported as changes; a value that was unknown is reported but
  is not a warning.
* **Partial failures:** one failing entry keeps its previous facts and does not stop the
  others. Exit code **0** all refreshed, **14 (DEGRADED)** some failed, **9 (NETWORK)** all
  failed.
* `--dry-run` (global, or after `refresh`) prints the diff and writes nothing.

`local-ai models search QUERY [--limit N] [--all-formats]` calls
`/api/models?search=QUERY&filter=gguf&sort=downloads&direction=-1&limit=N`. Results not in the
curated catalog are flagged **not curated**; they can be installed as `hf:<org>/<repo>`.

## 3. Security policy (D-09)

* **Pinning:** every install resolves the commit SHA (`--revision` accepts a SHA or ref; the
  resolved SHA is recorded). Files are downloaded from `/<repo>/resolve/<sha>/<path>`, never
  from a branch.
* **Allowlist:** `*.safetensors`, `*.safetensors.index.json`, `*.gguf`, tokenizer/config JSON
  (`config.json`, `tokenizer*.json`, `generation_config.json`, `special_tokens_map.json`,
  ...), `tokenizer.model`, `*.txt`, `*.md`, `LICENSE*`/`NOTICE*`/`USE_POLICY*`. Other files are
  skipped. Duplicate weight sets under `original/`, `metal/`, `onnx/` and `consolidated*`
  (when HF shards exist) are not selected by default.
* **Pickle:** `*.bin`, `*.pt`, `*.pth`, `*.ckpt`, `*.pkl`, `*.joblib`, `*.npy`, `*.npz`, `*.zip`,
  `*.7z` are refused (exit 4) unless `security.allow_pickle` lists `"<repo>@<full sha>"`; the
  exception is logged as a warning and needs a critical confirmation. **Magic bytes** are
  checked on the first bytes of every download whatever its name: a pickle header
  (`0x80 0x02..0x05`), a zip (PyTorch checkpoints embed `data.pkl`) or 7z payload is refused
  without the exception (exit 10, file deleted).
* **Remote code:** `*.py` files are never part of a default download; selecting them, or a
  `config.json` with `auto_map` (also re-checked after download), is refused unless
  `security.allow_remote_code` lists `"<repo>@<sha>"`.
* **Integrity:** the SHA-256 is computed while streaming and compared with `lfs.oid`; small
  non-LFS files are compared with the git blob SHA-1. A mismatch deletes the `.part` and exits
  with **10 (INTEGRITY)**. A file without a reference hash is not downloaded.
* **Disk space:** checked **before** any download: the remaining bytes to fetch must leave at
  least `models.min_free_disk_gib` free (exit 11 otherwise).
* **Resume:** an existing `.part` is hashed and the download continues with
  `Range: bytes=<offset>-` (a `200` answer restarts it; the `Content-Range` start is checked).
  SIGINT rolls the transaction back: completed files of the operation are moved back to
  `.part`, so only `.part` files remain and re-running resumes without re-downloading.
* **Licenses** (licenses.md §6–7): the tag/`license_name` and the repo override list give a
  class. `restricted-use`, `restricted-commercial-threshold`, `non-commercial`,
  `research-only` and AGPL need a critical confirmation (the acceptance time is stored in the
  lock). `needs-review` (`other` without a name, unknown tags) is **never installed
  unattended**. Base-model inheritance is flagged (`inherits_base_model`), not walked yet.
* **Ollama:** `models install <id> --source ollama` does not reimplement the Ollama client: it
  requires the runtime (`ollama` on `PATH`, exit 4 otherwise), runs `ollama pull name:tag`
  through the transaction (undo `ollama rm`), then compares the local manifest
  (`$OLLAMA_MODELS`, `/usr/share/ollama/.ollama/models`, `/var/lib/ollama/models`,
  `~/.ollama/models`) with the registry digest/layers (exit 10 on mismatch). `models verify`
  also re-hashes the blobs.

### `models.lock`

```json
{
  "version": 1,
  "models": [
    {
      "id": "qwen3-8b-gguf", "source": "hf", "repo": "Qwen/Qwen3-8B-GGUF",
      "sha": "<40-hex commit>", "quantization": "Q4_K_M", "active": true,
      "files": [{"path": "Qwen3-8B-Q4_K_M.gguf", "size": 5027783488, "sha256": "<64-hex>"}],
      "license": "apache-2.0", "license_class": "permissive", "license_accepted_at": null,
      "installed_at": "2026-12-15T10:00:00Z",
      "store_path": "/var/lib/local-ai/models/Qwen/Qwen3-8B-GGUF/<sha>"
    }
  ]
}
```

Several revisions of one id can be installed; exactly one is `active`.

## 4. Memory estimator (D-10)

`estimate_memory(entry, quantization=None, context=None, batch=1, kv_cache_type="f16")`
returns an `Estimate` with a **low/high range**, `is_estimate = True`, the formula version and
notes. It is **an estimate, not a guarantee**.

```
M_total   ≈ M_weights + M_kv + M_overhead
M_weights = Σ size of the selected weight files                 (preferred: exact)
          ≈ P x bpw / 8                                          (parameter count)
M_kv      = 2 x n_kv x d_head x s_kv x B x [L_full x T + L_sliding x min(T, W)]
M_kv(MLA) ≈ L x (kv_lora_rank + qk_rope_head_dim) x T x B x s_kv
```

* `d_head` = `head_dim`, else `hidden_size / num_attention_heads`; `n_kv` =
  `num_key_value_heads` (GQA/MQA), else `num_attention_heads`.
* Layer types from `layer_types`: `full_attention` grows with T; sliding layers are capped at
  `sliding_window`; linear-attention / Mamba layers keep a fixed-size state (not in KV).
  Nemotron-H `hybrid_override_pattern`: `*` = attention layer. Per-layer-type geometry
  (Gemma 4 `num_global_key_value_heads`, `global_head_dim`) uses the largest values (upper bound).
* MLA (`kv_lora_rank` present) assumes the runtime caches the latent (vLLM/SGLang).
* MoE: all experts are resident; memory scales with total parameters.
* Bits per weight (ggml block layouts): F32 32, BF16/F16 16, FP8 8–8.25, Q8_0 8.5,
  Q6_K 6.5625, Q5_K 5.5, Q5_K_M 5.6–5.8, Q4_K 4.5, Q4_K_M 4.8–5.0, Q4_0 4.5, MXFP4 4.25.
* KV bytes per element: f16/bf16 2, fp8 1, q8_0 1.0625, q4_0 0.5625.
* Overhead (low confidence rule of thumb): 0.3–1 GiB runtime per GPU plus 256 MiB–2 GiB of
  compute buffers (5% of weights, bounded).

Worked checks (unit tests): Llama 3.1 8B = 128 KiB/token, 16 GiB at 131,072 tokens; weights
8.03B x 2 B = 16.06 GB (HF Llama 3.1 blog); Qwen3.5-9B hybrid = 32 KiB/token; DeepSeek-V3.2
MLA = 70,272 B/token; gpt-oss-20b = 24 KiB/token full layers + 128-token sliding layers;
Nemotron-3-Nano = 6 KiB/token.

`check_fit(entry, vram_bytes, ram_bytes, safety_margin)` compares the **high** estimate with
capacity x (1 − `models.vram_safety_margin`): `fits-vram`, `fits-vram+ram` (CPU offload, with
the GPU layer fraction), `does-not-fit`, or `unknown`. It recommends, in order, a lower GGUF
quantization (BF16 → Q8_0 → Q6_K → Q5_K_M → Q4_K_M → Q4_0), a shorter context (halving down
to 4,096), then CPU offload.

**Limits (shown to operators):** runtime allocation policy (paged KV, vLLM pre-allocation,
CUDA graphs, unified KV) changes the real footprint; sparse/compressed attention (DeepSeek
V3.2 indexer, V4 CSA/HCA) and K=V sharing are not modeled; quant names are mixes (actual file
sizes are preferred); mmap/swap blur "fits" and "runs fast"; advertised context may need RoPE
scaling; gated repos hide `config.json` without a token (KV is then not estimated); for GGUF
repos the architecture comes from the base model (`estimated`). Calibrate with the runtime's
own logs after the first load.

## 5. Commands

| Command | Effect |
|---|---|
| `local-ai models list [--installed] [--category C]` | Catalog table (license class, formats, retrieval date) |
| `local-ai models search QUERY [--limit N] [--all-formats]` | HF discovery, "not curated" flag |
| `local-ai models refresh [ID...] [--dry-run]` | Refresh + diff; exit 0 / 14 / 9 |
| `local-ai models inspect ID [--quant Q] [--context N] [--parallel B] [--vram-gib G --ram-gib G]` | Every field with provenance, license class, memory estimate and fit |
| `local-ai models install ID [--file GLOB \| --quant Q4_K_M] [--revision SHA] [--source hf\|ollama]` | Pinned, policy-checked, verified install; `ID` may be `hf:<org>/<repo>` |
| `local-ai models remove ID [--revision SHA]` | Confirmed, transactional removal (staged, rolled back on failure) |
| `local-ai models verify [ID]` | Re-hash installed files against `models.lock` (exit 10 on mismatch) |
| `local-ai models update ID` | Refresh; a new SHA is installed side by side, the current revision stays active |
| `local-ai models switch ID --revision SHA` | Activate an installed revision |

All commands accept the global `--json`, `--dry-run`, `--yes`, `-v`. Mutating commands write
an operation log under `/var/log/local-ai/` and need root unless `LOCAL_AI_ROOT` relocates
the tree.

## 6. Python API (installer)

```python
from local_ai_infra.models import (
    Catalog, load_catalog, refresh_catalog, install_model, estimate_memory,
    select_models_interactively,
)

catalog = load_catalog(ctx)
report = refresh_catalog(ctx)                    # RefreshReport (refreshed, failures, changes)
picks = select_models_interactively(ctx, catalog, {"vram_bytes": ..., "ram_bytes": ...})
for pick in picks:                               # list[ModelSelection]
    install_model(ctx, pick.id, catalog=catalog, quantization=pick.quantization)
```

`select_models_interactively` shows a numbered table (category, parameters, high memory
estimate, license class, fit) and accepts numbers (`1,3`), a category name to filter, or an
empty answer. In non-interactive mode it returns `models.selected` from the configuration and
warns when it is empty (also with `--yes`).
