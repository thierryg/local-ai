# SBOM and vulnerability (CVE) checks

`local-ai security` and the **Security** page of the web admin console do three things:

- Inventory everything installed on the server and write it as an **SBOM**.
- Check that inventory against **official CVE publishers**.
- Report **AI-model-specific risks**.

All of it runs on the server. Results are stored under `/var/lib/local-ai/security/` and can be downloaded from the web console.

```text
local-ai security sbom   [--format cyclonedx|spdx] [--output FILE] [--no-os-packages]
                         [--engine builtin|syft] [--plain-hostname]
local-ai security scan   [--offline] [--engine builtin|grype|osv-scanner] [--use-osv]
                         [--fail-on critical|high|medium|low|none] [--include-unfixed]
                         [--no-os-packages] [--no-models] [--markdown FILE]
local-ai security models [--offline] [--no-rehash]
local-ai security report [--format md|json] [--output FILE]
local-ai security suppress CVE-ID --component NAME --justification TEXT --until YYYY-MM-DD
local-ai security suppressions
local-ai security advisories [--verify]
```

## 1. What is inventoried

| Component | How | Identifier |
|---|---|---|
| local-ai-infra itself | package metadata | `pkg:pypi/local-ai-infra` |
| Python dependencies of the tool venv | `importlib.metadata` (dependency graph from `Requires-Dist`) | `pkg:pypi/...` |
| llama.cpp | installed release (`bNNNN` build) | `pkg:github/ggml-org/llama.cpp@bNNNN` |
| vLLM | container image digest | `pkg:docker/vllm/vllm-openai@sha256:...` |
| Ollama | `ollama --version` | `pkg:github/ollama/ollama@vX.Y.Z` |
| Monitoring stack | `/opt/local-ai/<component>/current` | Prometheus, Alertmanager, Grafana, Loki, Alloy, exporters |
| Caddy | `/opt/caddy/<version>/caddy` | `pkg:github/caddyserver/caddy` |
| OS packages | `dpkg-query` / `rpm -qa` (argv only, read-only) | `pkg:deb/...`, `pkg:rpm/...` |
| Kernel, GPU drivers, AI kernel modules | hardware probe | `linux-kernel`, `nvidia-driver`, ... |
| AI models | `models.lock` (pinned revision and SHA-256 of every file) | `pkg:huggingface/org/repo@commit` |

The following are **not** inventoried:

- containers other than vLLM;
- software installed outside the package manager and outside `/opt/local-ai`;
- firmware;
- browser extensions on client machines.

`--no-os-packages` skips dpkg/rpm. They are included by default.

## 2. SBOM formats

- **CycloneDX 1.7 JSON** (default, `*.cdx.json`):
  - Models are `machine-learning-model` components (ML-BOM) with a `modelCard`.
  - Model files are `file` components with SHA-256 hashes.
  - The document also carries licenses (SPDX ids when they can be classified), provenance properties (`local-ai:*`) and a `dependencies` graph.
  - Metadata: timestamp, tool, `serialNumber` (`urn:uuid:`), and the host name hashed with SHA-256. Use `--plain-hostname` to record the name itself.
- **SPDX 2.3 JSON** (`*.spdx.json`):
  - Same content, with `DESCRIBES` and `DEPENDS_ON` relationships, purl external references and SHA256 checksums.
  - SPDX 3.0 exists, but 2.3 is still the version most consumers read.

Both formats are validated in the tests against the official schemas, which are vendored in `config/security/schemas/` (see its README for licenses).

`--engine syft` merges a [syft](https://github.com/anchore/syft) scan of the root filesystem into the built-in SBOM. syft is used only when it is already installed. It is never downloaded.

## 3. Sources of record

A finding is reported as a CVE only when an **official** publisher says so. "Official" means one of the following.

| Source | What it gives | How components are matched |
|---|---|---|
| **CVE.org**: CVE Services API `cveawg.mitre.org/api/cve/<id>`, or a local [cvelistV5](https://github.com/CVEProject/cvelistV5) mirror | the record of reference: state (PUBLISHED / REJECTED), CNA, dates, CNA and ADP CVSS, CWE | **Every CVE id is confirmed here.** REJECTED or unknown ids are dropped. |
| **NVD** API 2.0 (NIST) | CPE applicability statements, NVD CVSS and CWE | **CPE only**: `virtualMatchString=cpe:2.3:a:<vendor>:<product>`, evaluated locally against the installed version (`versionStart*`/`versionEnd*`). Keyword search is never used for matching. A bound in another numbering (for example a date compared with a `bNNNN` build) never matches. |
| **CISA KEV** | known-exploited flag, due date | lookup by CVE id |
| **GitHub Security Advisories** (CNA) | reviewed advisories for pip/Go, and the llama.cpp repository advisories | package and version ranges (`affects=` server-side filter, then re-checked locally) |
| **Distribution trackers**, as OVAL: Canonical (Ubuntu), Debian, Red Hat (RHEL, Rocky, AlmaLinux) | fixed versions per release | dpkg/rpm EVR comparison of the installed binary or source package |
| **Curated advisories** (`config/security/advisories.yaml`) | AI runtimes whose CPE data is incomplete (llama.cpp builds, Ollama, vLLM, Open WebUI, LiteLLM, PyTorch) | version ranges copied from the CNA record |

Every entry in the curated advisories file references a CVE id and records the CNA and `dateUpdated` it was checked against. Entries that failed verification have `status: failed` and are ignored. Re-check them with `local-ai security advisories --verify`.

### Per-finding details

Each finding lists:

- its id and aliases (GHSA);
- the component and version;
- severity and score. The best CVSS is used: v4.0 if published, else v3.1/v3.0; v3.x scores are recomputed from the vector, and v4 scores are taken as published;
- the fixed version and advice;
- the **source links**: `cve.org/CVERecord?id=`, `nvd.nist.gov/vuln/detail/`, and the CNA advisory URL;
- the **CNA name**;
- the **record's last-modified date**;
- the **date the data was fetched**;
- the KEV flag.

Ids that are not CVEs (a GHSA without a CVE) are shown as **"advisory (not a CVE)"**, together with their source.

### Third-party aggregators

These are opt-in and never a source of record:

- `--use-osv` asks OSV.dev for candidate ids.
- `--engine grype|osv-scanner` runs an installed scanner on the SBOM.

A candidate is kept as a finding only if its CVE id is PUBLISHED on CVE.org. Otherwise it is listed under **"Unconfirmed (third-party)"** with `confirmed: false`. Such candidates never count in the totals or the exit code.

### Not implemented

- SUSE/openSUSE OVAL, Fedora, Arch and Alpine trackers. On those distributions, OS packages are inventoried but not checked; the report says so.
- EPSS scores.
- Ubuntu kernel livepatch definitions. OVAL `variable_test` kernel checks are counted as "not evaluated" and are not reported.

## 4. Rate limits, keys and caching

| Source | Limit | What `local-ai` does |
|---|---|---|
| NVD | 5 requests / 30 s without a key, 50 / 30 s with one | One request every 6 s, or 0.6 s with a key. At most 20 per-CVE enrichment calls without a key, 300 with one. The key is read from `/etc/local-ai/security/nvd-api-key` (mode 0600, sent as the `apiKey` header, never logged). |
| GitHub | 60 requests/h anonymous, 5000/h with a token | Batched `affects=` queries (40 packages each). The token comes from `GITHUB_TOKEN` or `/etc/local-ai/security/github-token` (0600). |
| CVE.org | `ratelimit-policy: 25000;w=60` (response header) | One request every 50 ms. Cached for 3 days. |
| CISA KEV, OVAL | static files | Cached for 12 h (KEV) and 24 h (OVAL). |

Responses are cached in `/var/cache/local-ai/security/` with mode 0640.

- `--offline` uses only that cache, whatever its age. The **Sources** section of the report shows the data age of every source.
- When a source is unreachable, the stale cache is used and flagged.
- When no source is available at all, the command exits with code 9.

To work without the CVE.org API, mirror cvelistV5, for example:

```bash
git clone --depth 1 https://github.com/CVEProject/cvelistV5 /var/lib/local-ai/security/cvelistV5
```

Records are then read locally (`cves/<year>/<NNxxx>/<id>.json`).

The NVD limits come from the NVD developer documentation. Its page is rendered by JavaScript and could not be read automatically on 2026-12-15, so the values above were applied conservatively rather than read from the page.

## 5. Why models rarely have CVEs, and what is checked instead

CVEs are assigned to **software**. A model's weights are data, so the risk lies in:

1. **The format.** Pickle-based files (`.bin`, `.pt`, `.ckpt`, `.pkl`) can run code when loaded. Formats are detected by magic bytes, not by extension. GGUF and safetensors are data-only.
2. **Custom code.** A `*.py` file or a `config.json` with `auto_map` needs `trust_remote_code`. Both pickle files and custom code are allowed only through the per-`repo@sha` allowlists in `settings.security`.
3. **Hugging Face scanners.** For the pinned revision: Protect AI, ClamAV, pickle import scan and JFrog (`securityFileStatus`). A file flagged unsafe raises the model's risk to *critical*.
4. **Integrity** against `models.lock`: sizes always, and SHA-256 unless `--no-rehash`.
5. **The runtimes that parse it.** GGUF is parsed by llama.cpp and Ollama, and safetensors by vLLM. A model inherits the open CVEs of those parsers, for example the llama.cpp GGUF parsing CVEs.

## 6. Results, retention and the web console

| File in `/var/lib/local-ai/security/` | Content |
|---|---|
| `sbom-<UTC>.cdx.json`, `sbom-<UTC>.spdx.json` (+ `.meta`) | SBOMs |
| `scan-<UTC>.json` | full report: findings, sources, models, notes |
| `scan-<UTC>.vdr.cdx.json` | CycloneDX VDR: the SBOM components plus `vulnerabilities` with ratings and VEX analysis |
| `latest.json` | pointers to the latest SBOM of each format and to the latest scan |

- Files have mode 0640.
- The 20 most recent files of each kind are kept.
- The web console calls the same API: `generate_sbom`, `scan_vulnerabilities`, `scan_models`, `latest_results`, `list_sboms`, `list_suppressions` and `add_suppression`, all in `local_ai_infra.security`.

## 7. Suppressions (VEX)

```bash
local-ai security suppress CVE-2024-56326 --component Jinja2 \
  --justification "templates are rendered from trusted files only" --until 2027-03-31 \
  --vex-justification code_not_reachable
```

- A justification of at least 20 characters is mandatory.
- The expiry date is mandatory and at most one year ahead.
- `--component` accepts a glob.
- Suppressions are stored in `/etc/local-ai/security/suppressions.yaml` and written through a transaction, so they are backed up.
- Every change is appended to `/var/log/local-ai/security-audit.log` with the actor (`cli` or `web:<user>`).
- A suppressed finding stays in the report and in the VDR, with its VEX analysis, but is excluded from the totals and the exit code.
- Once a suppression expires, the finding counts again.

## 8. Status, exit codes and CI

The **status** is:

- `critical` if any open finding is critical or listed in KEV;
- otherwise `warn` if there is any open finding;
- otherwise `ok`.

Exit codes of `scan`:

| Code | Meaning |
|---|---|
| 0 | No open, confirmed finding at or above `--fail-on`. The default is `high`. |
| 14 | At least one such finding (DEGRADED). |
| 9 | No source reachable and nothing cached. |
| 4 | `--engine` binary not installed. |
| 2 | Usage error. |

In CI, run against cached data and archive the reports:

```bash
local-ai security scan --offline --fail-on critical --markdown report.md
local-ai security report --format json --output report.json
```

OS CVEs without a published fix are not counted. They are reported as `unfixed_count`; `--include-unfixed` lists them.

On Ubuntu, Canonical's OVAL lists fixes that exist only in **Ubuntu Pro (ESM)** packages, with versions containing `esm`. These findings are counted like the others. Their advice says the fix requires Ubuntu Pro, and the scan notes how many there are. On a test desktop running 22.04 on 2026-12-15, 3,900 of 3,918 OS findings were ESM-only.

## 9. Alerting (CVE e-mails)

Every scan ends by e-mailing the administrators about findings that are **new** since the
last alert (vulnerability id × component × installed version), that entered CISA KEV, or
whose severity rose — at or above `alerts.cve.min_severity` (default `high`; KEV always).
Suppressed findings and unconfirmed third-party candidates never alert. The hook is in
`scan_vulnerabilities` (`security/scan.py`, after the report is saved), so the console job,
the CLI and the scan timer (section 10) all alert; it is best effort and never changes the scan result or exit
code. The outcome is returned in `ScanReport.alert` (`status`: `sent`, `nothing-new`,
`disabled`, `smtp-disabled`, `no-recipients`, `rate-limited`, `error`), written to the
console job log and kept in `/var/lib/local-ai/security/cve-alerts.json` with the keys
already alerted. Policy, recipients, content and failure handling:
[smtp.md — Security alerts](../administration/smtp.md#security-alerts-cve-e-mails).

## 10. Scheduled scan

Alerts are only as frequent as the scans. `local-ai install` therefore installs
`local-ai-security-scan.timer`, which runs `local-ai-security-scan.service`
(`local-ai --no-color security scan`) once a day, and so sends the CVE e-mails without anyone
starting a scan.

| Setting / option | Effect |
|---|---|
| `security.scan_schedule: daily` (default) | every night at 03:30, spread over 2 h (`RandomizedDelaySec`, so hosts do not hit the feeds together); `Persistent=true` catches up a run missed while the host was off |
| `security.scan_schedule: weekly` | Sunday 03:30 (same spread) |
| `security.scan_schedule: "off"` | no timer: `local-ai install` disables and removes it; scans run only on demand (console, CLI) |
| `local-ai install --no-security-scan-timer` | the installer leaves the timer alone (neither installs nor removes it) |

Change the schedule in `/etc/local-ai/config.yaml` and run `sudo local-ai install` again (quote
`"off"`; an unquoted `off` is read as false by YAML and accepted as `off`). The timer is
installed only when the security module is part of the installed tool.

The service runs as the service account (`local-ai`), like the console's on-demand scan: it
reads the configuration (group), the NVD/GitHub keys of `/etc/local-ai/security/` and the
SMTP password (0600, owner `local-ai`), and writes only `/var/lib/local-ai/security`,
`/var/cache/local-ai/security` and `/var/log/local-ai` (no capabilities, `ProtectSystem=strict`,
`ProtectHome`, `PrivateTmp`, system-call filter, low CPU and I/O priority). The installer
creates `/var/lib/local-ai/security` and `/var/cache/local-ai/security` 0750
`local-ai:local-ai` and hands over any earlier root-owned reports. Exit code 14 (findings at
or above `--fail-on`) counts as a successful run: the findings are in the report and the
e-mail. Any other failure marks the unit failed.

Check it:

```bash
systemctl list-timers local-ai-security-scan.timer
journalctl -u local-ai-security-scan.service -e
sudo local-ai doctor --section security
```

`local-ai doctor` (section `security`) reports the timer (active, next run, result of the
last run), the age of the last scan (WARN after 2 days, 8 days with `weekly`) and the CVE
alert e-mails: WARN when they are enabled but nobody receives them (fix:
`local-ai security alerts admin-email <admin> <address>`, or `alerts.recipients`), plus every
warning of the alert status (for example a failed last alert). `local-ai uninstall
--component security` (and a full uninstall) removes the timer and the service; the reports
and `cve-alerts.json` are kept. Backups include `/var/lib/local-ai/security/` (category
`state`); restore keeps the files' mode (0640) and gives them back to the service account.

