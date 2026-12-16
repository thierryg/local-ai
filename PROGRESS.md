# Progress — local-ai-infra

Status levels: **Researched** → **Designed** → **Implemented** → **Unit tested** →
**Integration tested** (disposable containers / VMs) → **Production validated** (real host).
Nothing is declared operational before it reaches at least *Integration tested*.

| Phase | Scope | Status | Deliverables |
|---|---|---|---|
| 1 | Research and audit of existing tools | Done 2026-12-15 — decisions D-01…D-12 to confirm | `docs/research/*.md` |
| 2 | Design: architecture, data model, Python architecture, monitoring, security, interoperability | Not started | `docs/architecture/` |
| 3 | Technical reference (Markdown) | Not started | `docs/LOCAL_AI_INFRASTRUCTURE_TECHNICAL_REFERENCE.md` |
| 4 | Development (`local-ai` CLI, runtimes, models, hardware, monitoring, web console, clients; MCP/A2A later) | In progress (started 2026-12-15) | `src/local_ai_infra/` |
| 5 | Integration (containers, runtimes, API, clients, MCP, A2A) | Not started | `tests/integration/` |
| 6 | Validation (tests, coverage, PDF generation and checks) | Not started | `dist/` |
| 7 | Delivery report | Not started | `docs/delivery-report.md` |

## Phase 1 work packages

| Package | File | Status |
|---|---|---|
| Inference runtimes | `docs/research/runtimes.md` | Done |
| GPU stacks | `docs/research/gpu-stacks.md` | Done |
| Distributions | `docs/research/distributions.md` | Done |
| Observability | `docs/research/observability.md` | Done |
| API gateways | `docs/research/api-gateways.md` | Done |
| Python and PDF tooling | `docs/research/python-tooling.md` | Done |
| CLI / IDE clients | `docs/research/clients.md` | Done |
| Agentic protocols | `docs/research/agent-protocols.md` | Done |
| Models and catalog | `docs/research/models.md` | Done |
| Licenses | `docs/research/licenses.md` | Done |
| AI security | `docs/research/ai-security.md` | Done |
| Synthesis and decisions | `docs/research/README.md` | Done |

Research rule: every evolving fact (version, date, license, feature) carries a source URL,
a verification date and a confidence level; unverifiable facts are marked `unverified`.

## Phase 4 work packages (started 2026-12-15)

| Package | Owner paths | Status |
|---|---|---|
| Core: errors/exit codes, console (colors, NO_COLOR, JSON, redaction, operation log), safe runner, transactions (backup, journal, rollback, signals), typed settings, DI context | `core/`, `settings/` | Unit tested (55 tests incl. distributions) |
| Distribution detection, support tiers, package-manager strategies | `distributions/` | Unit tested |
| Hardware inventory (CPU/GPU/NPU/TPU/LPU/DPU, RAM, storage, network) + readiness check and recommendations | `hardware/`, `cli/system.py` | Unit tested (142 tests); full machine sheet (platform, OS, config); run read-only on a real host |
| Live monitoring, metrics agent, Prometheus/Grafana/Loki/Alloy stack installation | `monitoring/`, `cli/monitoring.py` | Unit tested (113 tests); live sampling incl. NVML run read-only on a real host; stack not yet installed on a host |
| Model catalog, Internet refresh, secure download store, memory estimator | `models/`, `cli/models.py` | Unit tested (129 tests); refresh run against the live Hugging Face API (35/35) |
| Runtimes (llama.cpp, vLLM, Ollama) and installer pipeline with operation log | `runtimes/`, `services/`, `cli/install.py`, `cli/runtime.py` | Unit tested (125 tests); dry-run plan verified; real install not yet run |
| Admin web console (Caddy TLS: Let's Encrypt / internal CA / provided; admin login; models, runtimes, GPU, inventory, clients, security pages) | `webadmin/`, `cli/web.py` | Unit tested (81 tests + 2 needing a caddy binary); run locally in dev mode; not yet deployed behind Caddy on a host |
| TLS certificate status (served + stored, renewal window, alerts) and renewal: automatic (timer, Caddy remains the only ACME client) and manual from the web console (renew / force with rollback / upload for provided certs) | `webadmin/certstatus.py`, `certrenew.py`, `cert_view.py`, `monitoring/tls.py` | Unit tested; run in dev mode with a demo certificate; not yet run against real Let's Encrypt |
| Host firewall, distribution-aware (nftables / firewalld / ufw / iptables backends, NixOS snippet), timed automatic rollback, SSH never locked out, fail-closed exposure | `firewall/`, `cli/firewall.py` | Unit tested (72 tests; nftables and iptables rules checked by the real tools in an unprivileged namespace); never applied on a real host |
| Authenticated API front on port 8443 (per-client tokens, model routing across runtimes, SSE pass-through, usage metrics) — gap found during integration | `apifront/`, `cli/api.py` | Unit tested (35 tests); run live against a fake upstream (OpenAI + Anthropic streaming); installer wiring in progress |
| Hardware-driven optimizations (OS, CPU/NUMA, GPU, storage, runtime parameters, quantization) proposed by the installer | `tuning/`, `cli/tune.py` | Unit tested (71 tests); `tune plan` run read-only on a real host |
| Security: SBOM (CycloneDX 1.7 ML-BOM, SPDX 2.3) and CVE checks from official sources (CVE.org, NVD, CISA KEV, GitHub advisories, Ubuntu OVAL live; Debian/Red Hat OVAL implemented, not run live) incl. AI-model checks; web console page | `security/`, `cli/security.py` | Unit tested (56 tests); real scan run on a host |
| Ansible IaC orchestrating the tool (collection `localai.infra`: 14 roles, 13 playbooks, vault, rolling upgrade, rollback) with lint, Molecule, idempotence and deep verify playbook | `ansible/`, `tests/iac/` | Integration tested in containers 2026-12-15: `run.sh` 24/24 (yamllint, ansible-lint production strict, syntax-check, contract, 17 unit, Molecule default on Debian 13 / Rocky 9 / Ubuntu 24.04 with idempotence, Molecule failure + rollback); containers have no systemd (install in dry-run), `verify.yml` never run on a real host |
| Web chat ("prompt web"): chat users managed from the admin console (login/password, Argon2id, must-change, allowed models), `local-ai-chat.service` login + forward-auth, three front ends chosen in the installer (`builtin`, `openwebui`, `librechat`), API-front gateway identity | `webchat/`, `settings/chat.py`, `cli/chat*.py`, `webadmin/chat_users_view.py`, `apifront/` | Designed 2026-12-15 (`docs/architecture/web-chat.md`); settings + user store unit tested (18 tests); implementation in progress |
| CLI client adapters (21 clients incl. ChatGPT/Gemini status), backend conformance, client smoke tests | `clients/`, `cli/clients.py`, `integrations/` | Unit tested (183 tests); no client validated against a real server yet |

## Delivered 2026-12-15/16 (unit tested; whole-suite gate green on 2026-12-16: ruff, mypy strict 346 files, 2959 tests passed, IaC static)

| Item | Where | Validation |
|---|---|---|
| Time: NTP + time zone set by the installer, shown in the console and the chat, editable from the console | `timesync/`, `cli/time.py`, console Date & time (privilege bridge `local-ai-time-apply.service`), Prometheus clock alerts, `docs/administration/time.md` | 102 tests; chronyc/ntpq fixtures from docs, polkit start not tried on a real host |
| Daily automatic OS updates + pending packages, changelogs and update buttons in the console | `updates/`, `cli/updates.py`, console OS updates, `local-ai-update.timer`, `docs/administration/updates.md` | 128 unit + 2 container integration tests (Debian 13, Rocky 9); RHEL 10 checked on Alma 10 only |
| Model and component updates (models, runtimes, chat front ends, monitoring, Caddy, tool) with changelog, integrity data, review, safe apply + rollback | `components/`, `cli/components.py`, console Models & components, `local-ai-component-check.timer`, `docs/administration/component-updates.md` | 51 tests, no real download; cosign signatures not verified |
| CLI clients for end users: `local-ai clients login/status/logout/install/uninstall/setup` (workstation, no root, official install routes, CA fingerprint) | `clients/`, `docs/users/cli-quickstart.md`, `/_auth/ca.pem` | 54 tests + container install test (Debian 13) |
| Per-user UI language, 12 languages (en default/key, fr, es, pt, it, nl, de, zh-Hant, ru, ja, ko, id), installer default language | `i18n/`, both UIs, e-mails, guides, `docs/administration/i18n.md`, C-19 | complete catalogs, every page rendered in 12 languages; **machine-translated, needs native review**; admin guide en+fr only |
| Model configuration in the console: extended presets (DRY, XTC, Mirostat, dynamic temperature, logit bias, response format, thinking switch, allowed ranges with clamp metric), use-case profiles, model-card defaults, MoE CPU offload and vLLM LoRA load parameters, effective-request preview | `apifront/presets.py`, `apifront/profiles.py`, `runtimes/params.py`, console AI → Presets | field names checked against pinned runtime sources; not run against real runtimes |
| Fine-tuned models: `local-ai models import` (local GGUF/safetensors) and LoRA adapters (`local-ai models adapters`, console AI → Adapters, API alias `<base>+<name>`), Ansible `localai_model_imports` / `localai_lora_adapters` | `models/importer.py`, `models/adapters.py`, `docs/administration/lora-adapters.md` | unit tested + IaC static; Molecule not run for these tasks; llama.cpp `lora` INI keys unverified |
| AI concepts guide (fundamentals, classical ML algorithms, model taxonomy, LLM anatomy, model parameters, training and fine-tuning, landscape, agentic systems and multi-agent teams, agent protocols MCP/A2A/ACP/AG-UI, AI ecosystem tech stack, glossary of 371 terms) | `docs/concepts/` | links and Mermaid checked |
| PDF editions: whole documentation, AI knowledge book (`docs/local-ai-ai-knowledge.pdf`, order `docs/pdf-knowledge.txt`, `docs_to_pdf.py knowledge`), admin manual (en, fr), user manual (12 languages), converter `scripts/docs_to_pdf.py` / `make docs-pdf` | `docs/local-ai-documentation.pdf`, `docs/manuals/`, `src/local_ai_infra/docs_pdf/` | outlines, links, CJK/Cyrillic text checked with pypdf |
| Ansible: every new feature deployable, all credentials in Ansible Vault (enforced) | `ansible/`, `docs/deployment/ansible.md` | `run.sh static` + Molecule default (debian13, rocky9, ubuntu2404) passed |

## Future work (documented, not implemented)

| Item | Design |
|---|---|
| Chat users and console admins from an external SSO / IAM (Keycloak or any OIDC provider; JIT provisioning, SCIM or pull sync, group mapping, delegated MFA, back-channel logout) | `docs/architecture/web-chat.md` §11 — **chat-user SSO implemented 2026-12-15** (OIDC + PKCE, Keycloak 26.8.3 integration test passed; local management stays the default); SCIM and console-admin SSO remain future work |

## Integration findings (open, 2026-12-15)

Found while assembling the modules; each must be closed before Phase 5.

| # | Finding | Plan |
|---|---|---|
| I-1 | Nothing listens on the API front port 8443; per-client tokens are not enforced; client URLs point to it | **Implemented + unit tested 2026-12-15, not integration tested**: installer stage writes `local-ai-api.service` + Caddy site `conf.d/api-front.caddy`, reloads Caddy, `--no-api-front`, `/readyz` check (WARN); loopback-only without the console; tokens dir 0750 root:local-ai; `uninstall --component api`, `doctor` api section |
| I-2 | `runtimes.<name>.version` setting is never read (pins come only from `config/runtime-versions.toml`) | **Closed 2026-12-15 (unit tested)**: honored as an override only with integrity data (`[[llama_cpp.alternates]]`, `[[vllm.alternates]]`), else ConfigError; `--allow-unverified-download` allows it loudly; security floor enforced |
| I-3 | `models switch` (CLI) flips the active revision but does not reload the runtime; only the web console has the health-check rollback | **Closed 2026-12-15 (unit tested)**: shared `services/model_switch.py` (lock + config + presets/units/alias + restart + health/`/v1/models` + rollback) used by `models switch` and the web console |
| I-4 | Commands from the specification not implemented: `backup create/restore`, `doctor`, `self-test`, `security audit`, `api status/test`, `agents list/test`, `uninstall` | **Partly closed 2026-12-15 (unit tested)**: `backup create/list/verify/restore`, `uninstall`, `doctor`, `self-test`. Open: `security audit` (security module), `agents` (MCP/A2A phase) |
| I-5 | Default tuning profile: `tune` = safe, `install` = balanced | documented; decide whether to align |
| I-6 | Ollama has no authentication of its own | only reachable through the API front on loopback (D-02) |
| I-7 | Web console security page expects `latest_results` etc. from `security/` | Closed: contract implemented, web tests pass against the real module |
