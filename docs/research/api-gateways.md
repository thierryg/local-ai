# API gateways for a local AI inference server: research and audit

**Status:** Phase 1 research. **Accessed / verified:** 2026-12-15.
**Question:** Does a single-host (or small-LAN) inference server need an API gateway in front of vLLM, SGLang, llama.cpp, or Ollama? If so, which one?

**Method.** Versions come from GitHub `releases.atom` and `releases/latest`. Licenses come from the GitHub API and LICENSE files. Feature claims come from official docs and READMEs. Confidence scale:
- **H:** primary source read on 2026-12-15.
- **M:** partial primary source, or a reputable secondary source.
- **L:** conflicting sources or secondary only.

---

## 1. What a gateway would add on a local server

Runtimes already provide part of this. llama.cpp has `--api-key` / `--api-key-file`. vLLM has `--api-key`. Ollama binds to `127.0.0.1:11434` by default and has no authentication. Ollama and llama.cpp now both serve Anthropic-style `/v1/messages`.

A gateway adds:
1. TLS termination
2. Per-client keys, with revocation
3. Rate and token limits
4. Routing and fallback across several runtimes and models under one URL
5. API-format translation (OpenAI ↔ Anthropic)
6. Usage accounting and metrics per key
7. Request-size limits and timeouts

Items 1 and 7 are generic reverse-proxy features. Items 2–6 need an AI-aware gateway.

---

## 2. Inventory

### 2.1 Generic reverse proxies

| Product | License | Latest release (date) | AI-specific features | Local-server fit | Conf. |
|---|---|---|---|---|---|
| **Caddy** | Apache-2.0 | v2.11.9 (2026-11-05) | None native. `reverse_proxy` with `flush_interval -1` handles SSE streaming | **Excellent** for TLS (automatic HTTPS, including internal CA for LAN), basic auth or forward-auth, simple config | H (version, license) |
| **Nginx** (open source) | BSD-2-Clause-style (Nginx, Inc. copyright; full text in LICENSE) | 1.31.11 mainline and 1.30.9 stable (both 2026-12-09) | None native. `proxy_buffering off` for streaming; `limit_req` (request-rate, not token-based); `auth_request` | Excellent, ubiquitous; more config surface than Caddy | H (version); M (SPDX mapping: the LICENSE header was read, not the SPDX id) |
| **Traefik Proxy** | MIT | v3.8.2 (2026-12-11) | None in OSS. **The AI Gateway is a Traefik Hub (commercial) feature**, enabled with `--hub.aigateway=true`: multi-provider, semantic cache, content guard, token rate limit and quota | Good as a proxy; the AI features are not open source | H |
| **Envoy** | Apache-2.0 | v1.40.2 (2026-10-27) | Building block only | Heavy for one host | H |

### 2.2 AI-aware gateways

| Product | License | Latest release (date) | Key features | Local-server fit | Conf. |
|---|---|---|---|---|---|
| **LiteLLM Proxy** (BerriAI) | **MIT** for everything outside `litellm/enterprise/`. That directory is under the proprietary **"BerriAI Enterprise license"**: production use requires a paid subscription; dev and test use is allowed. GitHub API reports `NOASSERTION` because of the split | v1.113.5 (2026-12-15; release cadence is daily or faster) | OpenAI-compatible surface (`/chat/completions`, `/responses`, `/embeddings`, …) **and Anthropic `/v1/messages`**, including translation to OpenAI-compatible backends via `model_info.supported_endpoints`. Router with retries, fallbacks, and load balancing. **Virtual keys** with `models`, `max_budget`, `budget_duration`, `tpm_limit`, `rpm_limit` (**requires PostgreSQL** via `DATABASE_URL`, plus `master_key`). Spend tracking, admin UI, Prometheus metrics (`callbacks: ["prometheus"]`). Enterprise-only items include key rotation, SSO, and managed-batch metrics. The repo describes itself as "Rust core with Python SDK" (scope of the Rust rewrite **unverified**) | Feature-complete, but heavy (Python + Postgres, optional Redis) and has a **serious supply-chain track record** (§3) | H (license, endpoints, keys); M (Rust core) |
| **Agent Router** (formerly **Envoy AI Gateway**; `envoyproxy/ai-gateway` now redirects to `theagentrouter/agent-router`) | Apache-2.0 | v1.3.0 (2026-11-18) | OpenAI-compatible unified API; provider credentials, routing, quotas, failover, usage attribution; two-tier pattern; MCP. Governance: "an Agentic AI Foundation project", LF Projects LLC. CRDs, the `aigw` CLI, and images keep their old names. **Standalone mode:** `aigw run`, serving on `localhost:1975/v1` | Kubernetes-first; standalone is possible but brings Envoy complexity to one host | H (rename, features); M (Anthropic-native surface not stated) |
| **Kong Gateway** | Apache-2.0 (OSS repo) | OSS 3.9.5 (2026-11-19). **No OSS 3.10+ release.** Community reports say OSS releases stopped at 3.9 while Enterprise `kong/kong-gateway` images continue | OSS repo `master` contains `ai-proxy`, `ai-prompt-guard`, `ai-prompt-decorator`, `ai-prompt-template`, `ai-request-transformer`, `ai-response-transformer`. **Not in OSS:** `ai-proxy-advanced`, `ai-rate-limiting-advanced`, `ai-semantic-cache` (Enterprise). AI Gateway 2.x replaces the AI Proxy plugin with an "AI Model" entity. `ai-proxy` (min 3.6) lists Ollama, vLLM, and Llama providers | OSS future is unclear; token rate limiting is Enterprise. **Not recommended** | H (plugin presence in repo); M (OSS end status) |
| **Portkey AI Gateway** | MIT | v1.15.2 (**2026-01-12**; no release in about 11 months; last push 2026-11-20) | TypeScript/Node. Fallbacks, retries, load balancing, conditional routing, guardrails, virtual keys. Semantic cache, PII redaction, and access control are hosted or enterprise. README says the enterprise gateway is "merging into open-source with our 2.0 release" (status **unverified**). `npx @portkey-ai/gateway` serves on `:8787/v1` | Lightweight, but the release cadence has slowed and the useful governance features are not OSS. Anthropic `/v1/messages` exposure **unverified** | H (license, release); M (features) |
| **Bifrost** (Maxim) | Apache-2.0 (README). Enterprise build tags (`ent-v2.9.1-base`) indicate a separate enterprise edition | HTTP v2.9.1 (2026-12-11) | Go. OpenAI-compatible API for 23+ providers. Virtual keys, hierarchical budgets, rate limits, fallbacks, load balancing, semantic cache, native Prometheus metrics, tracing, web UI. Anthropic SDK path `/anthropic`. Adaptive load balancing, clustering, guardrails, and MCP gateway are listed as enterprise | Single static binary or `docker run`; lighter than LiteLLM; younger project. OSS vs enterprise boundary is **partly ambiguous** | H (license, version); M (feature split) |

---

## 3. Security record: LiteLLM

Two confirmed supply-chain compromises in 2026, both credential stealers:

| Date | Affected | Vector | Remediation | Conf. |
|---|---|---|---|---|
| **2026-03-24** | PyPI `litellm` **1.82.7, 1.82.8** (1.82.8 added `litellm_init.pth`, which runs at every interpreter start). The official `ghcr.io/berriai/litellm` image was *not* affected | Maintainer PyPI credentials, traced to the TeamPCP compromise of Trivy used in CI; CI was bypassed. Exfiltration to `models.litellm[.]cloud` | Rotate all secrets; remove the `.pth`; pin ≤1.82.6 or ≥1.83.0 (rebuilt pipeline). Images signed with cosign from v1.83.0-nightly onward | H (vendor post) |
| **2026-10-21** | **1.107.0**: all seven PyPI wheels, plus Docker images `ghcr.io/berriai/litellm:v1.107.0`. Floating tags `latest`, `main-latest`, and `main-stable` resolved to it for a window | Release-pipeline compromise. Injected `cook.pth`, `cook.py`, and `sitecustomize.py`, which run even if LiteLLM is never imported. Root cause is reported inconsistently (lookalike repo vs. leaked token) | Treat hosts as compromised; rotate credentials; vendor recommends pinning **1.106.2** | H (vendor incident post, Socket, Chainguard); L (root cause) |

**Lessons for this project, whichever gateway is chosen:**
- Pin by version **and hash** (`uv lock` / `pip --require-hashes`).
- Never use floating container tags (`latest`); pin image digests.
- Verify cosign signatures where they are offered.
- Run the gateway in its own unprivileged service account or container with no access to unrelated secrets.
- Audit `site-packages` for unexpected `.pth` and `sitecustomize.py` files (cheap to add to `local-ai-infra doctor`).

---

## 4. Comparison for the local-server use case

| Criterion | Caddy / Nginx | LiteLLM | Bifrost | Portkey OSS | Agent Router | Kong OSS | Traefik OSS |
|---|---|---|---|---|---|---|---|
| TLS termination | Native (Caddy auto) | Via front proxy | Via front proxy | Via front proxy | Envoy | Yes | Yes |
| Per-client API keys | Static (header match / basic auth) | Virtual keys (Postgres) | Virtual keys | Virtual keys | Yes | key-auth plugin | Middleware |
| Token-based rate limit or budget | No | Yes | Yes | Not in OSS | Quotas | Enterprise only | Hub only |
| Multi-runtime routing and fallback | Path-based only | Yes | Yes | Yes | Yes | ai-proxy (basic) | No |
| OpenAI ↔ Anthropic translation | No | Yes (`/v1/messages`) | Partial (`/anthropic` path) | Unverified | Unverified | No | No |
| Prometheus metrics | Caddy: yes; Nginx: stub_status / exporter | Yes | Yes | Unverified | Yes (Envoy) | Plugin | Yes |
| Footprint | Single binary | Python + Postgres (+ Redis) | Single binary | Node | Envoy + controller | OpenResty + DB/DB-less | Single binary |
| Fully open-source features used | Yes | Core MIT; some features proprietary | Mostly; enterprise split | Partial | Yes | Partial; OSS line stalled | AI features commercial |
| Supply-chain incidents (2026) | None found | **Two** | None found | None found | None found | None found | None found |

---

## 5. Recommendation

**Default (single user or small trusted LAN): no AI gateway. Use Caddy as the TLS reverse proxy.**

- Most local runtimes now speak both OpenAI and Anthropic formats natively. Ollama registers `/v1/chat/completions`, `/v1/responses`, and `/v1/messages`; llama.cpp documents `/v1/messages`.
- Runtime-level API keys plus a TLS reverse proxy cover the threat model of a single-host server. Bind runtimes to `127.0.0.1`; the proxy is the only listener on the LAN.
- Caddy (Apache-2.0) is preferred over Nginx for its automatic TLS (including an internal CA for `.lan` hosts), short config, and built-in Prometheus metrics. Nginx is the documented alternative for operators who already standardize on it.
- Add request-body size limits and long read timeouts for streaming, and disable buffering for SSE.

**Optional "multi-user / multi-runtime" profile: add an AI gateway behind Caddy.** Pick it when there are several users needing separate keys, budgets, or token limits, or several runtimes or models that should appear behind one endpoint with fallback.

- **First choice: Bifrost** (Apache-2.0, Go single binary, virtual keys, budgets, rate limits, Prometheus). Its footprint is smallest and it has no 2026 incident history.
  - Caveat: the enterprise boundary needs checking per feature in Phase 2.
  - Caveat: Anthropic `/v1/messages` compatibility must be tested.
- **Alternative: LiteLLM Proxy**, when Anthropic `/v1/messages` → OpenAI-compatible translation or its broader provider coverage is a hard requirement. Conditions:
  - Use only MIT-licensed features (no `litellm/enterprise/`).
  - Pin version and hash, or image digest, past the known-bad versions (1.82.7, 1.82.8, 1.107.0).
  - Run it isolated, with PostgreSQL local and not network-exposed.
- **Not recommended for this project:**
  - Kong OSS: the OSS line appears frozen at 3.9, and token rate limiting is Enterprise.
  - Traefik: AI Gateway is Hub-only.
  - Agent Router / Envoy AI Gateway: Kubernetes-first complexity; revisit for cluster deployments.
  - Portkey OSS: stale releases; key features are hosted or enterprise.

The `local-ai-infra` tool should treat the gateway as a **pluggable profile**: `none`, `caddy`, `caddy+bifrost`, or `caddy+litellm`. The observability agent's synthetic probes should run **through** the front door to measure user-perceived latency, and directly against the runtime, so the gateway's overhead can be isolated.

---

## 6. Unverified or open items

- Bifrost and Portkey exact `/v1/messages` behavior. Bifrost OSS vs enterprise feature boundary.
- LiteLLM "Rust core": scope and which components.
- Kong: no official statement found that OSS releases ended. The 3.9 conclusion rests on community reports and the absence of 3.10 OSS tags.
- Agent Router: date of the rename and whether Anthropic-native `/v1/messages` is supported.

---

## Sources

All accessed 2026-12-15.

| Org | Title | URL | Type | Date |
|---|---|---|---|---|
| BerriAI | litellm repo README and LICENSE | https://github.com/BerriAI/litellm | Repo | n/a |
| BerriAI | litellm/enterprise/LICENSE.md | https://github.com/BerriAI/litellm/blob/main/litellm/enterprise/LICENSE.md | License | n/a |
| BerriAI | `/v1/messages` (Anthropic unified) | https://docs.litellm.ai/docs/anthropic_unified | Official docs | n/a |
| BerriAI | Virtual keys | https://docs.litellm.ai/docs/proxy/virtual_keys | Official docs | n/a |
| BerriAI | Prometheus metrics | https://docs.litellm.ai/docs/proxy/prometheus | Official docs | n/a |
| BerriAI | Security update, March 2026 | https://docs.litellm.ai/blog/security-update-march-2026 | Vendor incident report | 2026-03-24 to 03-30 |
| BerriAI | Security incident, Oct 21 2026 | https://docs.litellm.ai/blog/security-incident-oct-21-2026 | Vendor incident report | 2026-10-21 |
| Socket | LiteLLM PyPI package and Docker images compromised | https://socket.dev/blog/litellm-compromise | Security research | 2026-10-21 |
| Chainguard | LiteLLM attacked again: malicious 1.107.0 wheels | https://www.chainguard.dev/unchained/litellm-attacked-again-malicious-1-107-0-wheels-on-pypi-and-docker-hub-october-2026 | Security research (via search) | 2026-10 |
| Openwall | oss-security: LiteLLM compromise | https://openwall.com/lists/oss-security/2026/03/25/5 | Mailing list (via search) | 2026-03-25 |
| Kong | kong repo (plugins directory, releases) | https://github.com/Kong/kong | Repo | 2026-11-19 |
| Kong | AI Gateway overview | https://developer.konghq.com/ai-gateway/ | Official docs | n/a |
| Kong | AI Proxy plugin | https://developer.konghq.com/plugins/ai-proxy/ | Official docs | n/a |
| Kong community | Kong OSS 3.10 image discussion #14405 | https://github.com/Kong/kong/discussions/14405 | Community | n/a |
| Traefik Labs | Traefik Hub AI Gateway overview | https://doc.traefik.io/traefik-hub/ai-gateway/overview | Official docs | n/a |
| Traefik Labs | traefik releases | https://github.com/traefik/traefik/releases | GitHub releases | 2026-12-11 |
| Agent Router / Envoy | theagentrouter/agent-router (formerly envoyproxy/ai-gateway) | https://github.com/theagentrouter/agent-router | Repo | 2026-11-18 |
| Envoy | envoy releases | https://github.com/envoyproxy/envoy/releases | GitHub releases | 2026-10-27 |
| Caddy | caddy releases | https://github.com/caddyserver/caddy/releases | GitHub releases | 2026-11-05 |
| Nginx | nginx repo, LICENSE, releases | https://github.com/nginx/nginx | Repo | 2026-12-09 |
| Portkey | Portkey-AI/gateway | https://github.com/Portkey-AI/gateway | Repo | 2026-01-12 |
| Maxim | maximhq/bifrost | https://github.com/maximhq/bifrost | Repo | 2026-12-11 |
| Ollama | server/routes.go | https://github.com/ollama/ollama/blob/main/server/routes.go | Source | n/a |
| Ollama | envconfig/config.go (default `127.0.0.1:11434`) | https://github.com/ollama/ollama/blob/main/envconfig/config.go | Source | n/a |
| ggml-org | llama.cpp server README (`--api-key`, `/v1/messages`) | https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md | Repo docs | n/a |
