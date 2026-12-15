# Security architecture and trust boundaries

This page describes the security controls that exist in the code and marks the ones that
are designed but not implemented yet. The threat research is in
[docs/research/ai-security.md](../research/ai-security.md). The decisions are D-02
(exposure), D-09 (model supply chain) and D-12 (honest client claims).

## 1. Trust boundaries

```mermaid
flowchart LR
    subgraph INTERNET["Zone 0: Internet (untrusted)"]
        HF["huggingface.co, registry.ollama.ai"]
        GH["github.com releases, docker.io, nvcr.io, dl.grafana.com"]
        ACME["Let's Encrypt ACME"]
        CVE["CVE.org, NVD, CISA KEV, GitHub advisories (planned scanner sources)"]
    end
    subgraph LAN["Zone 1: LAN (semi-trusted)"]
        DEV["Developer clients with a bearer token"]
        ADMIN["Administrator browser"]
    end
    subgraph HOST["Zone 2: host (trusted, root-administered)"]
        CADDY["Caddy :9443 / :80<br/>TLS termination, HSTS, security headers"]
        TOOL["local-ai CLI (root for changes)"]
        subgraph LOOPBACK["Zone 3: loopback 127.0.0.1"]
            WEB["Web console :8090<br/>argon2id login, sessions, CSRF"]
            RT["Runtimes :9931 / :8000 / :11434<br/>bearer token check by llama.cpp and vLLM"]
            MON["Monitoring stack and agent"]
            APIF["API front :8081<br/>per-client tokens, routing (in progress)"]
        end
        SECRETS[("/etc/local-ai/tokens 0700<br/>api.token 0600")]
    end
    DEV -->|"HTTPS + Authorization: Bearer"| CADDY
    ADMIN -->|"HTTPS + session cookie"| CADDY
    CADDY -->|"/admin/*"| WEB
    CADDY -.->|"/v1/* only when web.api_upstream is set"| RT
    CADDY -.->|"server.api_port /v1/* (in progress)"| APIF
    APIF -.->|"runtime key injected"| RT
    TOOL -->|"pinned URL + SHA-256 or digest"| GH
    TOOL -->|"commit SHA + lfs.oid"| HF
    CADDY -->|"HTTP-01 (letsencrypt mode)"| ACME
    TOOL -.->|"in progress"| CVE
    SECRETS -->|"LoadCredential="| RT
```

| Boundary | Control in the code | Status |
|---|---|---|
| Internet → host (downloads) | Pinned versions with SHA-256 or image digest. An unpinned asset is refused unless `--allow-unverified-download` is given (exit 10). | Unit tested |
| Internet → host (models) | Commit SHA pinning, file allowlist, pickle and remote-code refusal, streamed SHA-256 against `lfs.oid`, `models.lock` | Unit tested |
| LAN → host | Only Caddy listens off-host. TLS is mandatory (`letsencrypt`, `internal` CA or `provided`). | In progress (web console) |
| Host → loopback services | Validators refuse non-loopback binds for the console and Caddy upstreams. The installer refuses a runtime port that is bound to a non-loopback address (exit 8). | Unit tested |
| Service → host | systemd sandboxing on every unit ([deployment.md §5](deployment.md#5-systemd-hardening)) | Unit tested (unit files) |
| Operator → host | Root needed for changes. Critical confirmations for `--expose-lan` and pickle exceptions. Everything is journaled and reversible. | Unit tested |

## 2. Model supply chain (D-09)

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant CLI as local-ai models install
    participant Cat as Catalog (catalog.json)
    participant HF as Hugging Face API
    participant Pol as models/policy.py
    participant DL as models/download.py
    participant Store as /var/lib/local-ai/models
    participant Lock as models.lock

    Op->>CLI: models install ID [--quant Q] [--revision SHA]
    CLI->>Cat: resolve catalog entry
    CLI->>HF: GET /api/models/REPO (revision or main)
    HF-->>CLI: commit sha, gated, license, card data
    CLI->>HF: GET /api/models/REPO/tree/SHA?recursive=true
    HF-->>CLI: file list, sizes, lfs.oid (SHA-256)
    CLI->>Pol: plan files (allowlist, quantization)
    alt pickle file and no security.allow_pickle entry for REPO@SHA
        Pol-->>CLI: refused (exit 4)
    else pickle exception present
        CLI->>Op: critical confirmation
    end
    CLI->>Op: license confirmation when required
    CLI->>CLI: free-disk check against models.min_free_disk_gib (exit 11)
    loop each file
        CLI->>DL: fetch resolve/SHA/PATH into .incomplete/.../PATH.part
        Note over DL: resumes with Range when a .part exists,<br/>first bytes sniffed (pickle, zip, 7z refused)
        DL->>DL: streamed SHA-256
        alt digest differs from lfs.oid (or git blob SHA-1)
            DL-->>CLI: delete .part, IntegrityError (exit 10)
        else digest matches
            DL->>Store: os.replace(.part, ORG/REPO/SHA/PATH), atomic
        end
    end
    CLI->>CLI: re-check config.json for auto_map (remote code)
    CLI->>Lock: upsert entry (files, sha256, license, installed_at, active)
    CLI->>Cat: save refreshed entry
    Note over CLI,Lock: all in transaction "models-install":<br/>failure or SIGINT moves verified files back to .part for a later resume
```

`local-ai models verify [ID]` re-hashes the installed files against `models.lock`. A
mismatch exits with code 10.

## 3. Authentication and tokens

| Secret | Location | Created by | Used by | Status |
|---|---|---|---|---|
| API token `lai_...` | `/etc/local-ai/tokens/api.token` (0600 root) | Installer stage apply. It is never regenerated on a re-run. | llama.cpp `--api-key-file` through `LoadCredential=`. vLLM `VLLM_API_KEY` from `tokens/vllm.env` (0600). Ollama has **no** authentication. | Unit tested |
| Per-client API tokens | `/etc/local-ai/tokens/api-tokens.json` (SHA-256 digests only) | Web console `/admin/clients/tokens` | The API front (`apifront/auth.py`), in progress. The runtimes accept only `api.token`. | In progress |
| Admin accounts | `/etc/local-ai/web/admins.json` (argon2id) | `--admin-user`, `--admin-password-file` (never an argument value) | Web console login | In progress |
| Session key | `/etc/local-ai/web/session.key` | Web console step | HMAC-SHA256 signing of session ids | In progress |
| HF token | `HF_TOKEN` or `/etc/local-ai/tokens/hf_token` | Operator | Sent only to `models.hf_endpoint` | Unit tested |
| Client-side token | `~/.config/local-ai/token` or `$LOCAL_AI_TOKEN_FILE` | Developer | Generated wrappers read it at run time. The token value is never stored in client configuration files. | Unit tested |

**API front (in progress).** Decision D-02 places one authenticating API front between
clients and runtimes. Its code is `src/local_ai_infra/apifront/` and `cli/api.py`
(`local-ai api serve | status | models | test`). On 2026-12-15 it is **not yet usable**:
the `api` group is not registered in `cli/main.py`, no `local-ai-api.service` ships in
`systemd/`, and `local-ai install` does not install it. As designed in the code:

- Caddy listens on `server.api_port` (default 8443) and proxies `/v1/*` to the front on
  `127.0.0.1:8081` (`api_front.internal_port`).
- The front authenticates per-client tokens from `api-tokens.json` and the installer's
  bootstrap token, in constant time. Tokens created or revoked in the console apply to the
  next request.
- It routes each request by `model` to the runtime that serves it, and injects that
  runtime's own key. The client token is never forwarded.
- It streams SSE without buffering, enforces rate and concurrency limits, writes an access
  log without prompts or secrets, and exposes `local_ai_api_*` metrics.

Until the front is installed:

- Clients on the server itself can call a runtime on `127.0.0.1` with `api.token`.
- Remote clients can only reach a runtime when the operator sets `web.api_upstream` (for
  example `127.0.0.1:9931`) in `/etc/local-ai/web.yaml`. Caddy then proxies `/v1/*` on the
  console port with streaming (`flush_interval -1`), and the runtime checks the bearer
  token. `local-ai web setup` does not ask for this value.
- Ollama must not be published this way, because it has no authentication.
- `local-ai clients` derives a default URL of `https://<server.bind_address>:8443`. Set
  `clients.base_url` or `--url` until the front is installed.

### Client request path through the API front (designed, in progress)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client (wrapper CLIENT-local)
    participant F as Caddy :8443 (server.api_port)
    participant A as API front 127.0.0.1:8081
    participant R as Runtime on loopback
    C->>F: POST /v1/messages or /v1/chat/completions, Bearer client token
    F->>A: reverse_proxy /v1/*
    A->>A: token digest lookup (api-tokens.json or bootstrap), revoked or expired?
    alt unknown, revoked or expired token
        A-->>C: 401
    else model not served
        A-->>C: 404 (or 502 if its upstream is down)
    else accepted
        A->>R: same request, runtime key injected, client token removed
        loop tokens
            R-->>A: SSE chunk
            A-->>C: SSE chunk (unbuffered)
        end
        A->>A: access log (no prompt, no secret), local_ai_api_* metrics
    end
```

### Client request path (as implemented with `web.api_upstream`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client (wrapper CLIENT-local)
    participant F as Caddy :9443
    participant R as llama-server 127.0.0.1:9931
    C->>C: read ~/.config/local-ai/token
    C->>F: POST /v1/chat/completions, stream=true, Authorization: Bearer lai_...
    F->>F: TLS termination, headers, request_body max 10MB
    F->>R: reverse_proxy /v1/* (flush_interval -1)
    alt token differs from api.token
        R-->>F: 401
        F-->>C: 401
    else valid token
        R->>R: router mode loads or reuses the model
        loop tokens
            R-->>F: SSE data: chunk
            F-->>C: SSE data: chunk (unbuffered)
        end
        R-->>C: data: [DONE]
    end
```

## 4. Web console login and model switch (in progress)

Code: `webadmin/app.py`, `webadmin/security.py`, `webadmin/operations.py`. Status: **In
progress**. The console is installed by the installer's web step or by `local-ai web setup`.
It runs as `local-ai web serve` under `local-ai-web.service`.

```mermaid
sequenceDiagram
    autonumber
    actor A as Administrator
    participant F as Caddy :9443
    participant W as Web console 127.0.0.1:8090
    participant T as Transaction web-switch-model-RUNTIME
    participant RT as Runtime unit
    A->>F: GET /admin/login
    F->>W: proxy
    W-->>A: form with CSRF token, anonymous session
    A->>W: POST /admin/login (user, password, csrf_token)
    alt CSRF mismatch
        W-->>A: 403, audit result=csrf
    else locked out (per user and per IP)
        W-->>A: 429 + Retry-After, audit result=locked
    else wrong password (argon2id verify)
        W-->>A: 401, failure counted
    else success
        W-->>A: 303, session id rotated, cookie __Host-lai_session
    end
    A->>W: POST /admin/runtimes/NAME/switch (model, csrf)
    W->>W: model must be installed
    W->>T: open transaction
    T->>T: register undo: restart on previous model
    T->>T: write served model to config.yaml (backup)
    T->>RT: systemctl restart (polkit rule)
    loop until health_timeout (180 s)
        W->>RT: health check
    end
    alt healthy
        T-->>W: committed
        W-->>A: job result: switched
    else not healthy
        T->>T: rollback: restore config.yaml
        T->>RT: restart on previous model
        W-->>A: job result: rolled back, VerificationError
    end
```

`local-ai models switch ID [--revision SHA] [--runtime R]` runs the same use case from the
CLI (`services/model_switch.py`, transaction `models-switch-RUNTIME`). It updates
`models.lock`, the selection in `config.yaml`, and the runtime's model configuration, then
restarts the runtime. It waits for the health endpoint and for `/v1/models` to list the
model. On failure it rolls back with a restart on the previous model.

## 5. SBOM and CVE scanning (in progress)

`src/local_ai_infra/security/` now contains the SBOM generator (`sbom.py`, CycloneDX and
SPDX), the vulnerability scanner (`scan.py`), model checks (`models_check.py`), the
sources (`sources/`: CVE.org, NVD, CISA KEV, GitHub advisories, distribution OVAL, optional
third-party candidates) and suppressions (VEX). There is no `local-ai security` command
yet (`cli/security.py` does not exist). The web console calls the module through
`SecurityPort` (`webadmin/security_view.py`) with the contract below. Status: **In
progress**. The scan pipeline merges matches by (component, CVE id), confirms them against
the CVE.org record, fills CVSS and CWE from NVD when they are missing, and flags CISA KEV
entries.

```mermaid
sequenceDiagram
    autonumber
    actor A as Administrator
    participant W as Web console /admin/security
    participant J as Job worker
    participant S as local_ai_infra.security (contract)
    participant SRC as CVE.org, NVD, CISA KEV, GitHub advisories
    A->>W: POST /admin/security/sbom (cyclonedx or spdx)
    W->>J: queue job
    J->>S: generate_sbom(ctx, fmt, include_os_packages=True)
    S->>S: inventory tool, Python, runtimes, monitoring, web, OS packages, kernel, driver, models
    S-->>J: SbomResult(path, format, component_count, created_at, sha256)
    A->>W: POST /admin/security/scan
    W->>J: queue job
    J->>S: scan_vulnerabilities(ctx, sbom, offline=False)
    S->>SRC: query by purl / CPE, version ranges
    SRC-->>S: advisories, CVSS, KEV flag
    J->>S: scan_models(ctx)
    S-->>J: ScanReport + ModelSecurityReport list
    J-->>W: results (latest_results)
    W-->>A: findings by severity, suppressions, SBOM download
```

## 6. Deliberate exclusions

The tuning registry refuses any optimization flagged `weakens_security` (unit tested).
`mitigations=off`, disabling SELinux or AppArmor, relaxing systemd sandboxing, running
runtimes as root, disabling the IOMMU and binding runtimes on all interfaces are not
available in any profile ([performance-tuning.md](../administration/performance-tuning.md#deliberately-excluded-optimizations)).
