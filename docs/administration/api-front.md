# Authenticated API front (`local-ai-api.service`)

The API front is the **only** door to the inference runtimes (decision D-02). Clients such as
Claude Code, OpenCode, Codex, Continue or any OpenAI/Anthropic SDK use
`https://<host>:<server.api_port>` (8443 by default). The runtimes listen on loopback and are
never exposed directly. No third-party AI gateway is involved (decision D-03). Facts below were
verified on 2026-12-15 (sources: `docs/research/runtimes.md` §§3–5 and §16,
`docs/research/clients.md`, `docs/research/api-gateways.md`).

```
client ──TLS──▶ Caddy :8443 ──/v1/*──▶ local-ai-api 127.0.0.1:8081 ──▶ llama.cpp 127.0.0.1:9931
                (TLS, no buffering)     (tokens, routing, limits)     ├▶ vLLM     127.0.0.1:8000+
                                                                      └▶ Ollama   127.0.0.1:11434
```

```bash
local-ai api status                       # unit, /healthz, /readyz (exit 14 when not ready)
local-ai api models                       # routing table: model -> upstream runtime
local-ai api test --token-file ~/.config/local-ai/token          # OpenAI + Anthropic smoke test
local-ai api test --url https://ai.example.org:8443 --ca-file /var/lib/caddy/.../root.crt
sudo systemctl restart local-ai-api       # needed only after changing api-front.yaml
```

## What it does

| Function | Behavior |
|---|---|
| Authentication | `Authorization: Bearer <token>` (OpenAI SDKs, `ANTHROPIC_AUTH_TOKEN`) or `x-api-key: <token>` (`ANTHROPIC_API_KEY`). Tokens are the per-client tokens created in the web console (`/etc/local-ai/tokens/api-tokens.json`: SHA-256 digests, constant-time compare, `revoked` honored) with scope `inference`, plus the installer's bootstrap token (`/etc/local-ai/tokens/api.token`, client label `bootstrap`). The store is re-read when the file changes: creating or revoking a token takes effect on the next request, no restart. |
| Routing | Each request is routed by its `model` field to the runtime serving that model. The table is built from the enabled runtimes (`Runtime.endpoints()`) and their `GET /v1/models`, refreshed every `refresh_seconds` (30 s). When two runtimes serve the same name, the default runtime wins (`local-ai api models` shows the shadowed ones). |
| Upstream credentials | The front injects the **runtime's own key** (`Authorization: Bearer`, from `api.token` through `LoadCredential=`). The client's `Authorization`, `x-api-key` and `Cookie` headers are **never** forwarded. Ollama gets no key (it has none; loopback only). |
| Pass-through | Request and response bodies pass unchanged (only `model` is rewritten when an explicit alias is used). `anthropic-version`, `anthropic-beta`, `openai-beta`, SDK headers and the query string (`/v1/messages?beta=true`) are preserved; hop-by-hop headers are stripped. SSE is relayed chunk by chunk without buffering; a slow client slows the upstream read (backpressure); a client that disconnects closes the upstream connection, which aborts the generation. |
| Errors | In the client's dialect: OpenAI `{"error": {...}}` for `/v1/chat/...`, `/v1/responses`...; Anthropic `{"type": "error", "error": {"type": "authentication_error", ...}}` for `/v1/messages*` (and `/v1/models` when `anthropic-version` is sent). |
| Limits | Token bucket per client token (`rate_per_minute`, `rate_burst`) → 429 + `Retry-After`; concurrent streams per token (`max_concurrent_streams`) → 429; body size (`max_body_bytes`) → 413; non-JSON body on JSON endpoints → 415; per-token model allowlist → 403. |
| Logs | `/var/log/local-ai/api-access.log` (JSON Lines): time, request id, client label, token id, endpoint, model, upstream, status, latency, time to first byte, prompt/completion tokens, outcome (`ok`, `rejected`, `client_closed`, `upstream_error`). Never prompts, completions, headers or secrets. |
| Metrics | `/metrics` on the internal port only (see below). |
| Health | `/healthz` (process alive), `/readyz` (200 when at least one runtime answers and serves a model, else 503). |

Not done on purpose: no CORS (browsers are not clients of this API), no protocol translation
(OpenAI ↔ Anthropic: every managed runtime speaks both natively), no response caching.

## Endpoints and runtime support

The front proxies an endpoint only to a runtime known to serve it; otherwise it answers
**501** with an explanation (no request reaches the runtime).

| Endpoint | llama.cpp | vLLM | Ollama |
|---|---|---|---|
| `POST /v1/chat/completions` | yes | yes | yes |
| `POST /v1/completions` | yes | yes | yes |
| `POST /v1/embeddings` | yes (embedding model / `--embeddings`) | yes (pooling model) | yes |
| `POST /v1/responses` | yes | yes | yes |
| `POST /v1/responses/input_tokens`, `/v1/chat/completions/input_tokens` | yes | 501 | 501 |
| `POST /v1/responses/compact` | 501 | 501 | yes |
| `GET/DELETE /v1/responses/{id}`, `POST .../cancel` | 501 | 501 | 501 |
| `POST /v1/messages` (Claude Code: `?beta=true`) | yes | yes | yes (≥ 0.14.0) |
| `POST /v1/messages/count_tokens` | yes | yes | **501** (Claude Code then estimates locally) |
| `POST /v1/audio/speech` | yes | 501 | yes |
| `POST /v1/audio/transcriptions`, `/translations` (multipart) | 501 | 501 | yes |
| `GET /v1/models`, `GET /v1/models/{id}` | aggregated by the front (`owned_by` = runtime) | | |

`/v1/models` answers in the OpenAI format, or in the Anthropic format (`type: "model"`,
`has_more`, `first_id`, `last_id`) when the request carries `anthropic-version`. It only lists
models the token may use.

## Configuration

Settings come from `api_front:` in `/etc/local-ai/config.yaml`, overridden by
`/etc/local-ai/api-front.yaml` (same keys, optionally under `api_front:`). Restart the
service after a change. The public port is `server.api_port`.

| Key | Default | Meaning |
|---|---|---|
| `bind` / `internal_port` | `127.0.0.1` / `8081` | Loopback address of the ASGI app (non-loopback refused). |
| `allowed_hosts` | `[]` | Extra `Host` names accepted (loopback names and the console's `web.domain`/`extra_names` are implicit). `"*"` disables the check. |
| `accept_bootstrap_token` | `true` | Accept `api.token` as client `bootstrap`. Set to `false` once every client has its own console token. |
| `token_scopes` | `[inference]` | Console token scopes accepted (admin tokens are for the console API). |
| `model_map` | `{}` | Explicit aliases, exact names or fnmatch patterns, e.g. `{"claude-*": "qwen3-coder"}`. A model actually served always wins; nothing is mapped implicitly. |
| `upstreams` | `[]` | Static upstreams (`name`, `runtime`, `base_url` loopback only, `key_file`, `models`, `capabilities`); empty = discover the enabled runtimes. |
| `refresh_seconds` | `30` | Routing table refresh period. |
| `max_body_bytes` | `33554432` | Request body limit (also written to Caddy's `request_body`). |
| `connect_timeout` / `read_timeout` / `write_timeout` | `5` / `900` / `60` s | Upstream timeouts; `read_timeout` is the longest silence between two bytes (long prompts delay the first token). |
| `rate_per_minute` / `rate_burst` | `120` / `30` | Token bucket per client token (`0` disables). |
| `max_concurrent_streams` | `8` | Simultaneous streamed requests per token (`0` = unlimited). |
| `access_log` / `access_log_file` | `true` / `/var/log/local-ai/api-access.log` | Access log. |

Per-token policy (optional, in the token's `extra` object of `api-tokens.json`): `models`
(list of names or fnmatch patterns the token may use) and `expires` (ISO 8601 UTC). Tokens
without them may use every model and do not expire.

### Claude Code model names

Claude Code sends its own model ids (`claude-sonnet-...`, `claude-haiku-...` for background
tasks) unless `ANTHROPIC_MODEL` and `ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL` are set.
Prefer setting those variables to served names (`local-ai clients configure` does). If a
client cannot be configured, add an explicit `model_map` entry.

## Caddy (TLS on `server.api_port`)

The installer writes `/etc/local-ai/caddy/conf.d/api-front.caddy`, imported by the console's
Caddyfile, so both share the TLS mode and certificate names chosen in `local-ai web setup`
(`apifront.caddy.render_site_block`):

```caddyfile
https://ai.example.org:8443 {
	tls internal
	request_body {
		max_size 33554432
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		X-Content-Type-Options "nosniff"
		-Server
	}
	handle /v1/* {
		reverse_proxy 127.0.0.1:8081 {
			flush_interval -1
		}
	}
	handle {
		respond "Not found" 404
	}
}
```

`flush_interval -1` is mandatory (a buffering proxy makes Claude Code stall); there is no
`encode` (compression delays events) and no `log` (Caddy's access log masks `Authorization`
but not `x-api-key`). `/metrics`, `/healthz`, `/readyz` and `/internal/routes` are not
published, and the front refuses them when the request carries `X-Forwarded-For`.

**Single-host plain mode.** With `server.tls: false` (clients on the same machine only), skip
Caddy and point clients at `http://127.0.0.1:8081`; the front still enforces tokens.

## Metrics

Scrape job (Prometheus, `monitoring/prometheus/prometheus.yml`):

```yaml
  - job_name: local-ai-api
    static_configs:
      - targets: ["127.0.0.1:8081"]
```

| Metric | Type | Labels |
|---|---|---|
| `local_ai_api_requests_total` | counter | `client`, `model`, `endpoint`, `status` |
| `local_ai_api_request_duration_seconds` | histogram | `model`, `endpoint` |
| `local_ai_api_ttft_seconds` | histogram (first SSE byte) | `model`, `endpoint` |
| `local_ai_api_tokens_total` | counter (`usage` fields, Anthropic `message_start`/`message_delta`) | `client`, `model`, `type` = `prompt`\|`completion` |
| `local_ai_api_in_flight_requests` | gauge | `endpoint` |
| `local_ai_api_upstream_up` | gauge | `upstream`, `runtime` |
| `local_ai_api_routable_models` | gauge | — |

Label values are bounded: `client` is a console token label (`anonymous` before
authentication), `model` is a routable name or `unknown`, `endpoint` a route template.
Streamed OpenAI chat completions report tokens only when the client asked for
`stream_options.include_usage` (the front never alters requests to force it).

## Files and permissions

| Path | Mode | Purpose |
|---|---|---|
| `/etc/systemd/system/local-ai-api.service` | 0644 | Unit (user `local-ai`, `ProtectSystem=strict`, loopback-only IP policy). |
| `/etc/local-ai/tokens/api.token` | 0600 root | Bootstrap token and runtime key, read via `LoadCredential=api-token`. |
| `/etc/local-ai/tokens/api-tokens.json` | 0640 local-ai | Console tokens (the `tokens/` directory must be traversable by group `local-ai`). |
| `/etc/local-ai/api-front.yaml` | 0640 | Optional settings. |
| `/var/log/local-ai/api-access.log` | 0640 | Access log (rotate with logrotate `copytruncate`). |

## Troubleshooting

| Symptom | Check |
|---|---|
| 401 for every request | Token revoked, admin scope, or `api-tokens.json` unreadable by `local-ai` (`journalctl -u local-ai-api`). |
| 404 "model ... is not served here" | `local-ai api models`; the client sends a name no runtime serves (set `ANTHROPIC_MODEL`... or add `model_map`). |
| 501 on `/v1/messages/count_tokens` | Expected on Ollama; Claude Code falls back to an estimate. |
| 502 / `/readyz` 503 | Runtime down: `local-ai runtime status`. |
| Claude Code hangs on streams | Caddy block without `flush_interval -1`, or another buffering proxy in front. |
