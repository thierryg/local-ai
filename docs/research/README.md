# Phase 1 — Research and audit: synthesis and decisions

| | |
|---|---|
| Phase | 1 — Research and audit of existing tools |
| Research date | 2026-12-15 (all evolving facts verified on that date) |
| Status | Complete; decisions below are **proposals** to be confirmed at the start of Phase 2 |
| Audience | Senior Linux, SRE, AI infrastructure and security engineers |

## 1. Method

Eleven research packages were produced from primary sources: vendor documentation, GitHub
repositories (route-registration code, release feeds, `git ls-remote`), specifications, NVD,
arXiv, distribution release notes and the Hugging Face and PyPI APIs. Every evolving fact
carries a source, the verification date and a confidence level (`high` / `medium` / `low`,
or `[H]/[M]/[L]`). Facts that could not be confirmed are written as **unverified**.

Limits of the method:

- Nothing was executed against a running runtime: API routes were read in source code, not
  exercised. Metric names marked "to verify by scraping" stay open until Phase 5.
- `/etc/os-release` values come from distribution source packages, not from running images.
- Several packages used secondary aggregators (endoflife.date, Repology); those facts are
  marked `medium`.

### 1.1 Independent spot checks (main thread, 2026-12-15)

The most surprising agent claims were re-checked directly against primary sources:

| Claim | Check | Result |
|---|---|---|
| llama.cpp server default port is 9931 | `common/common.h` on `master` | Confirmed (`int32_t port = 9931`) |
| CVE-2026-103663 (Ollama `/api/pull` path traversal) | NVD CVE API 2.0 | Confirmed |
| ROCm Core SDK 10.2 | `ROCm/TheRock` release feed (`therock-10.2`, `10.1.0`, `10.0.0`) | Confirmed; the legacy `ROCm/ROCm` feed stops at 7.14 |
| MCP latest revision `2026-07-28` | `modelcontextprotocol` release feed | Confirmed |
| Ollama latest release | `ollama/ollama` release feed | v0.40.23 appeared after the research snapshot (runtimes.md cites v0.40.22 + v0.40.23-rc0) |

## 2. Package index

| File | Scope | Size |
|---|---|---|
| [runtimes.md](runtimes.md) | 11 inference runtimes in depth + 6 briefly; API, metrics, licenses, status | 72 sources |
| [gpu-stacks.md](gpu-stacks.md) | NVIDIA, AMD, Intel, Vulkan/OpenCL/SYCL, generic detection | — |
| [distributions.md](distributions.md) | 20 distributions, compatibility matrix, support tiers | — |
| [observability.md](observability.md) | Prometheus stack, GPU exporters, OTel GenAI, runtime metrics | — |
| [api-gateways.md](api-gateways.md) | LiteLLM, Bifrost, Kong, Traefik, Agent Router (ex Envoy AI Gateway), Caddy, nginx | — |
| [python-tooling.md](python-tooling.md) | CLI stack, quality tooling, Markdown → PDF pipeline | — |
| [clients.md](clients.md) | 16 CLI/IDE/web clients, compatibility matrix, client test plan | 71 sources |
| [agent-protocols.md](agent-protocols.md) | MCP, A2A, ACP, ANP, Agora, AGNTCY, LMOS, Coral, LOKA, ACNBP, Pilot, FIPA/KQML, AG-UI, Agent Client Protocol, commerce | 87 sources |
| [models.md](models.md) | Model sources, dynamic catalog design, 57-model seed table, memory formulas | — |
| [licenses.md](licenses.md) | License families, open source vs open weights, catalog behavior | — |
| [ai-security.md](ai-security.md) | Model supply chain, CVEs, OWASP/ATLAS/NIST mapping, draft STRIDE | — |

## 3. Findings that change the initial specification

1. **Hugging Face TGI is archived** (last push 2026-03-21). **ExLlamaV2** declares itself
   archived (superseded by ExLlamaV3 + TabbyAPI, AGPL-3.0). **Roo Code** was shut down
   2026-05-15. **IPEX-LLM** and **Intel Extension for PyTorch** are archived. These are
   documented as historical and not integrated.
2. **Anthropic Messages API (`/v1/messages`) is now served natively** by Ollama (≥ 0.14.0),
   llama.cpp `llama-server`, vLLM, SGLang, LMDeploy, TensorRT-LLM and LocalAI (feature
   coverage differs; see runtimes.md §16). No translation gateway is needed for those.
3. **Claude Code on a non-Claude model is not supported by Anthropic**; it works only because
   backend vendors document it. It is classified **experimental** in our matrices.
4. **Codex CLI accepts only the OpenAI Responses API** (`wire_api = "responses"`).
   **Gemini CLI cannot target OpenAI- or Anthropic-compatible endpoints** at all.
5. **MCP `2026-07-28` is stateless** (no `initialize` handshake, no `Mcp-Session-Id`,
   mandatory `server/discover`); most deployed servers still speak `2025-11-25`. Our MCP
   components must support both. **A2A reached 1.0** (v1.0.1, 2026-05-28) with
   `TASK_STATE_*` states, three bindings and signed Agent Cards; it joined the Agentic AI
   Foundation (Linux Foundation) on 2026-08-17. IBM's ACP merged into A2A in August 2025.
6. **GPU stacks moved**: CUDA 13.5 (driver ≥ 580; Turing minimum for the 13.x math libraries),
   NVIDIA open kernel modules only from branch 620, ROCm Core SDK 10.2 with new `amdrocm-*`
   packages under `/opt/rocm/core-10.2`, `rocm-smi` deprecated in favor of `amd-smi`.
7. **Distributions**: Ubuntu 26.04 is released; openSUSE Leap 16 / SLES 16 default to
   **SELinux** (not AppArmor); Debian 11 is past LTS; Alpine (musl) cannot run CUDA, ROCm or
   vLLM. Default Python ranges from 3.6 to 3.15, so the tool must manage its own interpreter.
8. **Observability**: Ollama and mlx-lm expose **no metrics endpoint**; llama.cpp exposes
   counters but no TTFT histogram or KV gauge; DCGM Exporter 4.9/4.10 renamed metrics and
   changed units (community dashboards break). OpenTelemetry GenAI conventions are still
   "Development".
9. **Supply chain**: LiteLLM had two compromised releases in 2026 (PyPI 1.82.7/1.82.8 in
   March; 1.107.0 wheels and images in October). Official model repos still ship pickle files.
   Critical runtime CVEs in 2026 (Ollama path traversal → root RCE, vLLM auth bypass,
   llama.cpp `rpc-server` unauthenticated RCE) set minimum versions.

## 4. Proposed decisions for Phase 2

| ID | Decision | Rationale | Source |
|---|---|---|---|
| D-01 | Runtime integration order: **llama.cpp `llama-server`** (reference engine) → **vLLM** → **Ollama** as a hardened compatibility target → SGLang, OpenVINO Model Server. TensorRT-LLM, LMDeploy, LocalAI, MLC-LLM: documented, not managed. TGI, ExLlamaV2: excluded. | llama.cpp covers CPU and every GPU vendor, MIT, router mode gives load/unload without our own scheduler, OpenAI + Anthropic APIs, semver releases. | runtimes.md §18 |
| D-02 | **Never expose runtimes directly**: bind to loopback or Unix sockets; one authenticating front (Caddy for TLS + our token check, or a gateway when multi-user). | Several runtimes have optional or no auth and powerful admin routes. | runtimes.md §18.3, ai-security.md §7.4 |
| D-03 | **No AI gateway by default**. Optional **Bifrost** for multi-user quotas; **LiteLLM** only when protocol translation is required, pinned by hash and digest. | Native Anthropic endpoints remove the main reason for LiteLLM; LiteLLM supply-chain incidents. | api-gateways.md §5 |
| D-04 | Monitoring = **Prometheus + Alertmanager + Grafana OSS + node_exporter + vendor GPU exporter + smartctl_exporter + native runtime `/metrics`**, plus a thin Python agent limited to synthetic TTFT/ITL/tokens-per-second probes, per-model resource attribution (NVML / amdsmi / psutil), metric normalization and inventory metrics. Ship our own dashboards and alert rules. | Reuse mature exporters; fill only real gaps. | observability.md §5.1 |
| D-05 | Python ≥ 3.11 (target 3.12), tool-managed interpreter via **uv**; **Typer + Rich**, pydantic v2 + pydantic-settings, httpx, structlog; nvidia-ml-py (not `pynvml`), amdsmi, psutil, huggingface_hub; ruff, mypy `--strict`, pytest + pytest-cov, bandit, pip-audit, pre-commit; hash-pinned lockfile. | Distro Pythons range from 3.6 to 3.15. | python-tooling.md, distributions.md §5 |
| D-06 | PDF pipeline: **Pandoc (Markdown → HTML, template + Lua filters) → WeasyPrint (CSS paged media)**; Mermaid pre-rendered to SVG by `mmdc` in a pinned container, cached; automatic PDF checks. | No LaTeX toolchain; CSS paged media covers TOC page numbers, running headers, bookmarks. | python-tooling.md §5.1 |
| D-07 | Support tiers. **Tier 1 (tested)**: Ubuntu 24.04/26.04, Debian 13, RHEL 9/10 (Rocky as CI stand-in). **Tier 2 (best effort)**: Ubuntu 22.04, Debian 12, EL8, Alma, Oracle, Fedora, Leap 16, SLES 15 SP7/16, Mint 22.x, Arch. **Tier 3 (detect only)**: Tumbleweed, Manjaro, Gentoo, NixOS, Alpine (CPU/Vulkan), LMDE. **Unsupported**: EOL releases. | Honest support claims; CI capacity. | distributions.md §4 |
| D-08 | Model catalog is **dynamic** (Hugging Face API at a pinned commit SHA; Ollama registry digests); the seed table is bootstrap data only; every field carries a provenance label (official / community / estimated / unverified) and an ISO 8601 UTC retrieval timestamp; per-repo license override list. | Facts change weekly; API size and parameter counts mislead for some formats. | models.md §1.5, licenses.md §7 |
| D-09 | Model security defaults: allowlist safetensors/GGUF/tokenizer/config files; **refuse pickle** unless pinned `repo@sha` override; never `trust_remote_code` by default; download at commit SHA, stream-hash against `lfs.oid`, write `models.lock`; minimum runtime versions enforced at startup. | 2025–2026 CVEs and malicious-model reports. | ai-security.md §7 |
| D-10 | Memory planner uses the documented formulas (weights, KV cache incl. GQA/MLA/sliding window, MoE, overhead) and always outputs an **estimate with a margin**, never a capacity guarantee. | Specification requirement; model-dependent error. | models.md (memory section) |
| D-11 | Agent layer: MCP (dual-revision client/server support), A2A 1.0 (JSON-RPC binding first), AG-UI for UIs. No payment protocol in the base server. | Maturity and governance; commerce protocols out of scope. | agent-protocols.md §19–20 |
| D-12 | Client support levels in our docs: Native / Via adapter / Experimental / Not supported, per client; three-level test plan (API conformance always; CLI smoke tests when installed; manual checklist for IDE/web clients). A generic API test is never reported as a client validation. | Honest compatibility claims. | clients.md |

## 5. Open questions carried into Phase 2 and Phase 5

- Ollama `OLLAMA_AUTH` semantics; mlx-lm on Linux/CUDA.
- Exact metric names for TensorRT-LLM, LocalAI, MLC-LLM, vLLM queue depth (verify by scraping in Phase 5).
- PyTorch/vLLM wheel availability for Python 3.14 and 3.15.
- Production NVIDIA driver branch designation (620 vs earlier).
- A2A SDK versions other than Python; MCP SDK versions for C#, Ruby, Java, Swift, PHP, Kotlin.
- Unverified licenses: Grok 2, DeepFloyd, Apple AMLR, FLUX.2 non-commercial text, Kimi K2.5/K2.6 and MiniMax M2.5/M2.7 text identity.
- Pilot Protocol: only an expired individual IETF draft; documented as low-credibility.

## 6. Items needing re-verification before publication of the reference document

Fast-moving facts (re-check at each release of the reference document): runtime versions,
CUDA/ROCm/driver versions, distribution releases and EOL dates, MCP/A2A spec revisions,
client config schemas (OpenCode v2, Codex CLI), CVE minimum versions, model releases and
licenses.
