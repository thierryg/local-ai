# Model and component updates

| | |
|---|---|
| Scope | Models, runtimes, chat front ends, the monitoring stack, the TLS front (Caddy) and the local-ai tool. OS packages are covered by the OS updates page. |
| Console | **Operations → Models & components** (`/admin/components`), JSON API `/admin/api/components` |
| CLI | `local-ai components check \| list \| show ID \| update ID \| rollback ID` |
| Settings | `components.pins`, `components.model_revisions`, `components.check` in `/etc/local-ai/config.yaml` |
| Units | `local-ai-component-check.timer` / `.service` (daily, read-only), `local-ai-component-update.service` (root, runs one console request) |
| Code | `src/local_ai_infra/components/` |

## Principles

* **"latest" is never trusted.** An update is a **new pin** that carries integrity data read
  from the official source at check time: a Hugging Face commit SHA plus the SHA-256 of
  every file (`lfs.oid`), an Ollama manifest digest, a GitHub release asset `digest`, or a
  registry manifest digest (the multi-arch index digest for multi-arch tags). If there is
  no integrity data, the update is refused. The only way past that refusal is the CLI flag
  `--allow-unverified-download`, and the pin is then recorded with `unverified: true`.
* **Nothing is installed automatically.** The daily check only reads and caches. An
  administrator reviews the update (pin diff, changelog, provenance, restarts, disk,
  rollback plan) and confirms it.
* **Every update is a configuration change.** The new pin is written to
  `config.yaml` (`components.pins.<key>` or `components.model_revisions.<id>`). It is
  recorded in the configuration history with the actor, the source (console/CLI), the
  reason, the old → new diff and the provenance URL. It is applied with the safe-apply
  workflow: install, restart, health checks, a `GET /v1/models` probe, and an automatic
  rollback on failure. A vulnerability re-scan (which also refreshes the SBOM) follows.
* The existing **security floors** still apply: a pin below a runtime's minimum version is
  refused. So does the **model license policy**: a license change is flagged, needs an
  explicit acceptance (console checkbox, `--accept-license`), and an unrecognized license is
  never installed unattended.
* **A model update never silently changes what clients get.** The new revision is
  downloaded next to the current one, which keeps serving. The switch happens inside the
  safe-apply transaction, and the previous revision stays on disk. The update is refused
  when disk space is short, and the planner shows its estimate: the files of the same
  quantization that differ from the installed ones, compared with free space minus
  `models.min_free_disk_gib`.

## Sources and integrity data

Verified on 2026-12-15 against the official APIs unless marked *unverified*.

| Component | Source (official) | Pinned integrity | Signatures / extra |
|---|---|---|---|
| Models (Hugging Face) | `https://huggingface.co/api/models/<repo>/commits/main`, `/api/models/<repo>/tree/<sha>` | commit SHA + SHA-256 per file (`lfs.oid`); git blob SHA-1 for small non-LFS files | none |
| Models (Ollama) | `https://registry.ollama.ai/v2/<name>/manifests/<tag>` | manifest digest (re-computed) + layer digests | none |
| llama.cpp | `https://api.github.com/repos/ggml-org/llama.cpp/releases`: the semver release carries `nightly-tag.txt` (the build tag); the binaries are assets of the build release `b<N>` | GitHub asset `digest` (SHA-256) per binary archive | none published |
| vLLM | `https://registry-1.docker.io/v2/vllm/vllm-openai/manifests/v<ver>`; notes from `vllm-project/vllm` GitHub releases; PyPI `https://pypi.org/pypi/vllm/json` for reference | registry manifest digest | PyPI `digests.sha256` exists; no PEP 740 attestations (provenance endpoint returns 404) |
| Ollama (runtime) | `https://api.github.com/repos/ollama/ollama/releases` | asset `digest` + `sha256sum.txt` | none. **Advisory**: shown with notes and digests; the operator upgrades Ollama |
| Open WebUI | `ghcr.io/open-webui/open-webui` (`v<ver>-slim` tag); notes from `open-webui/open-webui` releases (no assets) | registry index digest | none known (*unverified*) |
| LibreChat | `ghcr.io/librechat-ai/librechat`; notes from the LibreChat GitHub releases (repository renamed to `LibreChat-AI`; `/releases/latest` returns 404; current releases are pre-releases) | registry index digest | none known (*unverified*) |
| MongoDB | `docker.io/library/mongo` tags of the same minor; notes `https://www.mongodb.com/docs/manual/release-notes/` | registry index digest | Docker Official Image |
| Prometheus, Alertmanager, node_exporter, smartctl_exporter | GitHub releases of `prometheus/*`, `prometheus-community/smartctl_exporter` | asset `digest` per arch, cross-checked with `sha256sums.txt` | none |
| Loki, Alloy | GitHub releases of `grafana/loki`, `grafana/alloy` | asset `digest`, cross-checked with `SHA256SUMS` | SPDX SBOM published, no signature |
| Grafana | `grafana/grafana` releases (asset digest); the tarball URL is on `dl.grafana.com` | asset `digest` | SPDX SBOM only; whether every Grafana tarball is attached to the GitHub release is *unverified* |
| DCGM exporter, AMD device-metrics exporter | container registries (`nvcr.io`, `docker.io/rocm`) | registry index digest | the DCGM tag scheme (`<dcgm>-<exporter>-ubuntu22.04`) is *unverified* |
| Caddy | `https://api.github.com/repos/caddyserver/caddy/releases` | asset `digest` per arch | cosign signatures of the checksum file (`.sig`/`.pem`) and per-archive SBOMs are published; local-ai reports them but **does not verify cosign** |
| local-ai tool | `components.check.tool_source`: `none` (default: no public release channel is known; `pypi.org/pypi/local-ai-infra/json` returns 404), `pypi` (`tool_index`, `tool_package`) or `github` (`tool_repo`) | PyPI `digests.sha256` or asset digest | **Advisory**: upgrade with the release procedure (`docs/operations/update.md`) |

Release notes are rendered as escaped Markdown. Only `https://` links are kept, and raw
HTML is displayed as text. CVE and GHSA identifiers, security wording and breaking-change
hints in the notes are flagged.

## Checking

* The daily `local-ai-component-check.timer` runs at 05:10 with a randomized delay of up to
  2 h, as the service account. It is persistent, so a missed run happens at the next boot.
  It runs `local-ai components check --notify`.
  - **Why a separate timer from the vulnerability scan:** `security.scan_schedule` can be
    `weekly` or `off`, while update checks must stay daily. A source outage (GitHub rate
    limit, Hugging Face down) must not mark the scan unit failed. The two units write
    different state.
* **Check now** (console) or `local-ai components check` force a refresh.
* Results are stored in `/var/lib/local-ai/components/check-cache.json` and served from it
  for `components.check.cache_hours` (12 h by default).
* **An unreachable source never fails the page.** The item shows "unknown, last check
  failed: …" with the date of the last successful check, and the previous candidates are
  kept. Proxies (`HTTPS_PROXY`, `NO_PROXY`) are honored.
* A GitHub token (`GITHUB_TOKEN` or `/etc/local-ai/tokens/github_token`, mode 0600) raises
  the API rate limit. It is only sent to `api.github.com`.
* **E-mail:** when SMTP is configured and `components.check.notify_security` is true, the
  administrators (console administrators with an e-mail address, plus
  `alerts.recipients`) get one digest of the **security-relevant** candidates. Each
  candidate is announced once (`/var/lib/local-ai/components/notified.json`). Each sent
  alert is audited as `components.alert`.
* `component_updates_summary(ctx)` gives the counts used by the daily OS-updates report and
  the dashboard (cache only, no network).

## Updating

Console: **Update** opens the review page, then **Update <name>** starts a job.

1. The review page shows:
   - the current and new pin (JSON);
   - the provenance URLs and digests, and the changelog (the model card diff for models);
   - the restarts, the disk impact and the rollback plan;
   - the IaC and breaking-change warnings;
   - a **license checkbox** when the license changed;
   - a reason field.
2. The form carries the candidate's **fingerprint** (SHA-256 of the pin and its integrity
   data).
3. The console has no root privileges. It writes a request
   (`/var/lib/local-ai/web/component-requests/request.json`, 0600) and starts
   `local-ai-component-update.service`. That root service:
   - re-checks the component against the official source;
   - refuses the request if the fingerprint changed since the review;
   - plans again, enforcing blockers and license acceptance;
   - runs the update.
   Progress and result are written to `/var/lib/local-ai-components/`, which the job
   follows.
4. The result is visible on the Jobs page. Every step is audited: the job is
   submitted/succeeded/failed, and rejections are recorded as `components.update`.

CLI (as root):

```console
$ local-ai components check
$ local-ai components show runtime:llama.cpp --changelog
$ sudo local-ai components update runtime:llama.cpp --reason "CVE fix" [--version 1.2.0]
$ sudo local-ai components update model:qwen3-8b-gguf --accept-license
```

What an update does, per kind:

| Kind | Steps (inside one transaction) | Health |
|---|---|---|
| Hugging Face model | Before the transaction, download the new revision next to the current one (verified against `lfs.oid`). Then switch the runtime's selection and restart, or only mark the revision active when the model is not served. | runtime health + `/v1/models` serves the model |
| Ollama model | Before the transaction, run `ollama cp tag tag-lai-prev`. Then run `ollama pull`, update `models.lock` with the reviewed layer digests, restart. | same |
| llama.cpp | Download, verify, switch the `current` symlink, restart `local-ai-llama.service`. | health + `/v1/models` |
| vLLM | Pull the image by digest, re-render the unit, restart. | health + `/v1/models` |
| Chat front ends | Pull the image by digest, re-render, restart. | front-end verification |
| Monitoring | Install the pinned archive or image (the same code path as `local-ai monitoring install`), restart the unit. | component verification + unit active |
| Caddy | Install the binary under `/opt/local-ai/caddy/<version>/`, re-render the unit, restart. | unit active |

## Rollback

* **Automatic:** a failed install or health check rolls the transaction back. That
  restores `config.yaml`, the units, the symlink and `models.lock`, then restarts on the
  previous pin. The history entry is recorded as `rolled-back`.
* **Manual:** `sudo local-ai components rollback ID`, or **Roll back** in the console,
  restores the pin recorded before the last applied update. It goes through the same safe
  apply. History records it as `component-rollback`.
* Previous model revisions stay on disk. Remove them with
  `local-ai models remove ID --revision SHA` once the new one is proven.

## Infrastructure as code

Pins are configuration, so an update applied from the console or the CLI is reproducible:

* `local-ai config export` and the export bundle include `components:`.
* The installer and `local-ai monitoring install` read the pins through the packaged-version
  loaders, which overlay `components.pins`.
* Ansible variables (role `localai.infra.config`):

```yaml
localai_component_pins:          # -> components.pins
  llama_cpp: {version: "1.2.0", build: "b9999", assets: [...], source: "https://github.com/ggml-org/llama.cpp/releases/tag/b9999", verified: "2026-12-15"}
  caddy: {version: "2.11.9", sha256: {amd64: "<64 hex>", arm64: "<64 hex>"}, source: "https://github.com/caddyserver/caddy/releases/tag/v2.11.9", verified: "2026-12-15"}
localai_model_revisions:         # -> components.model_revisions
  qwen3-8b-gguf: "<40-hex HF commit SHA or sha256:… Ollama manifest digest>"
localai_component_check:         # -> components.check
  enabled: true
  notify_security: true
```

When `/etc/local-ai/iac.yaml` lists `config.yaml:components.pins.*` (or
`components.model_revisions.*`), the review page warns that the next IaC run reverts a
console update. Change the IaC variables instead. A console update of a managed key
shows up as drift.

## Offline servers

Without network access, every item shows "unknown, last check failed" and nothing breaks.
To update an air-gapped server:

1. Run `local-ai components check` and `local-ai components show ID --json` on a connected
   machine.
2. Copy the `components.pins` / `components.model_revisions` values into the offline
   server's configuration, either through IaC or with `local-ai config apply -f bundle.yaml`.
3. Provide the artifacts through the usual mirrors (registry mirror, HF mirror via
   `models.hf_endpoint`).

The pins keep their digests, so the offline install is verified exactly like an online one.
