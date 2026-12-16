# AI console (operator guide)

The AI pages of the admin console (`/admin/ai/...`) tune the local inference stack:
engine parameters, generation defaults, routing and quotas, plus tools to measure and
size it (playground, benchmarks, memory planner, GPU live view). Every page has a JSON
twin under `/admin/api/ai/...`; every change is CSRF-protected, audited and recorded in
the configuration history.

Everything the console edits is plain YAML under `/etc/local-ai` that the CLI
(`local-ai config ...`) and the Ansible collection write too: see
[console-coverage.md](console-coverage.md) for the full parameter inventory.

## Pages

| Sidebar | Page | What for |
|---|---|---|
| Overview | AI overview | KPIs over 5 minutes from Prometheus (requests/s, output tokens/s, TTFT p50/p95, 5xx rate, 429 rate, active clients), runtime health, alerts, certificate and CVE status, recent changes and jobs. Without the monitoring stack the KPIs show "not available"; the rest works. |
| Inference | Runtime parameters | Typed editor per runtime (llama.cpp, vLLM, Ollama), grouped in tabs (memory & context, parallelism, GPU placement, KV cache, performance, speculative decoding, sampling defaults, endpoints...). Live memory-impact estimate for a chosen model. |
| Inference | Model presets | Generation defaults per model or glob pattern, applied by the API front. |
| Inference | Routing & limits | Aliases, default model, which models are offered, quotas, API front limits and timeouts. |
| Inference | Playground | One prompt to one model (streaming) or up to three models side by side, with TTFT, latency, tokens and tokens/s. |
| Inference | Benchmarks | Closed-loop load test (concurrency, prompt and output sizes, duration) as a background job; percentiles, throughput over time, comparison of up to three runs. |
| Hardware | GPU live & tuning | Per-GPU memory, utilization, temperature, power, processes; host tuning proposals (apply / revert as jobs). |
| Hardware | Memory planner | Weights + KV cache + overhead per GPU for a catalog model or a custom architecture; "open in the parameter editor" pre-fills matching runtime parameters. |
| Operations | Configuration history | Versions with who / when / source / reason / diff; rollback; export and import (dry run first); drift detection. |

## Safe apply

Runtime parameters, presets, routing, imports and rollbacks all go through the same
workflow (`configstore.ApplyWorkflow`; the CLI uses it too):

```mermaid
sequenceDiagram
    actor Admin
    participant UI as Console (or local-ai config)
    participant Store as configstore
    participant Jobs as Job runner
    participant Host as systemd units
    participant RT as Runtime / API front
    Admin->>UI: edit values, "Preview change"
    UI->>Store: propose(files) - validate whole config, allow-lists
    Store-->>UI: ChangeSet (diff, services to restart, IaC-managed keys)
    UI-->>Admin: diff + memory impact + restart list
    Admin->>UI: Apply (reason, IaC override if needed)
    UI->>Jobs: submit job (audited)
    Jobs->>Store: stale check, baseline version 0 if first change
    Store->>Host: Transaction: write files (backups, journal)
    Store->>Host: re-render ExecStart / drop-in, daemon-reload, restart
    loop until health_timeout
        Store->>RT: health check + GET /v1/models
    end
    alt healthy
        Store->>Store: history v(n+1) "applied"
    else not healthy / error
        Store->>Host: rollback: restore files, restart on previous config
        Store->>Store: history v(n+1) "rolled-back" + error
    end
    Jobs-->>Admin: job page (log, result)
```

Notes:

- `ai-policy.yaml` changes restart nothing (the API front reloads it within 2 s; an
  invalid file is refused and the previous policy kept).
- llama.cpp and vLLM units keep their installer-rendered arguments; only the operator tail
  (`extra_args`) and `--models-max` / `--gpu-memory-utilization` are swapped. A unit edited
  by hand is detected and the change refused (re-run `local-ai install`).
- A change prepared on stale files (someone else applied in between) is refused: prepare it
  again.
- In development mode (`local-ai web serve --dev`) the same workflow runs against the demo
  services; nothing on the host is touched.

## Presets and limits data flow

```mermaid
flowchart LR
    C[Client request] --> A[API front: auth]
    A --> R[Routing: alias / model_map]
    R --> D{model disabled?}
    D -- yes --> X404[404]
    D -- no --> P[Preset: fill defaults,<br/>override enforced keys,<br/>system prompt, tools]
    P --> L{Limits: input size,<br/>rpm / tpm / concurrency<br/>token, user, groups}
    L -- over --> X429[429 + Retry-After<br/>or 400 / 413]
    L -- ok --> Q[Model queue:<br/>max concurrent + queue]
    Q --> U[Runtime]
    U --> F[finish: release slots,<br/>charge actual tokens]
```

Precedence for generation parameters: **client value > preset default**, except for keys
listed in the preset's `enforce`, where **preset > client**. An exact model name wins over
a pattern. `limits.max_output_tokens` caps every request after the preset. Token buckets
are charged with an estimate (body bytes / 4) at admission and corrected with the actual
usage reported by the runtime.

## Configuration history, IaC and drift

- Every version stores the full text of the three managed files, so a rollback restores
  them exactly and is applied like any change.
- Source of each version: `console`, `cli`, `ansible` (or another tool name) or
  `external`; actor and reason are free text from the caller.
- `/etc/local-ai/iac.yaml` (written by the Ansible role) lists the keys IaC manages:

  ```yaml
  managed_by: ansible
  manage:
    - ai-policy.yaml                     # the whole file
    - config.yaml:runtimes.llama_cpp.*   # keys (dotted path, glob)
  ```

  The console shows "Managed by ansible" on the review page and requires an explicit
  override (the API answers 409 without `"override_iac": true`): the next Ansible run would
  revert the edit, so change the IaC variables instead.
- Drift: files that differ from the latest recorded version (hand edit, tool that did not
  record itself) are flagged on the history page (and by `local-ai config drift`);
  "Record as a new version" (or `local-ai config record`) adds them to the history after
  validation.
- Export (`local-ai config export`, "Download export") is a YAML bundle
  (`local_ai_config_export: 1`, `files: {config.yaml: ..., ai-policy.yaml: ...,
  api-front.yaml: ...}`) with secrets replaced by `<redacted>`. Import and
  `local-ai config apply --file` accept the same format (any subset of files); a
  `<redacted>` value keeps the host's current value. This is also the format the Ansible
  role renders.

## CLI equivalents

```text
local-ai config show|get|set|unset|apply|validate|export|history|diff|rollback|record|drift
local-ai config params <runtime> [--set key=value ...] [--compile]
```

All mutating commands take `--actor`, `--reason`, `--source` and honor the global
`--dry-run` (diff only); `--json` gives `{"changed": ..., "version": ...}` for idempotent
automation.

## Playground and benchmarks

Requests go through the API front with a console-internal token (client
`console playground`, file `state/web/console-inference.token`, mode 0600); the token never
reaches the browser. Presets, limits and aliases therefore apply exactly as for real
clients. Benchmarks are bounded (64 concurrent clients, 600 s); results are stored under
`state/web/benchmarks/` and can be deleted. Numbers are indicative: compare runs made on
the same host with one change at a time.

## JSON API

| Method | Path | Body / query |
|---|---|---|
| GET | `/admin/api/ai/overview` | |
| GET / POST | `/admin/api/ai/runtimes/<rt>/params` | POST `{"values": {...}, "raw_args": [...], "reason": "", "dry_run": true \| "confirm": true, "override_iac": false}` |
| GET / POST | `/admin/api/ai/presets` | POST the whole `presets` map |
| GET / POST | `/admin/api/ai/routing` | POST any of `model_map`, `default_model`, `disabled_models`, `limits`, `api_front` |
| POST | `/admin/api/ai/changes/<id>/apply` | `{"confirm": true, "reason": ""}` (apply a dry-run preview) |
| GET | `/admin/api/ai/history`, `/admin/api/ai/history/<v>` | |
| POST | `/admin/api/ai/history/<v>/rollback` | `{"confirm": true}` or `{"dry_run": true}` |
| GET / POST | `/admin/api/ai/config/export`, `/admin/api/ai/config/import` | import: `{"bundle": {...}, "dry_run": true}` |
| POST | `/admin/api/ai/playground/run` | `{"models": [...], "prompt": "", "system": "", "params": {...}}` |
| GET / POST | `/admin/api/ai/benchmarks`, GET `/admin/api/ai/benchmarks/<id>` | POST `{"model", "concurrency", "prompt_tokens", "output_tokens", "duration_s", "confirm": true}` |
| GET | `/admin/api/ai/planner` | `model`, `runtime`, `quant`, `context`, `parallel`, `kv_k`, `kv_v`, `gpu_util`, `tp`, `params_b`... |
| GET / POST | `/admin/api/ai/hardware`, `/admin/api/ai/hardware/tuning/<apply\|revert>` | POST `{"ids": [...], "confirm": true}` |

Mutating calls answer `202` with a job id (`GET /admin/api/jobs/<id>`); validation errors
answer `400`/`422` with the field errors and write nothing.
