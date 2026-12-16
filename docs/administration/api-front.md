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

### Model presets, routing switches and limits (`ai-policy.yaml`)

`/etc/local-ai/ai-policy.yaml` (schema `apifront/ai_policy.py`) is hot-reloaded: the
front checks it every 2 s and keeps the previous policy when the new file is invalid. It
is edited from the console (Inference > Model presets, Routing & limits), with
`local-ai config set ai-policy.yaml:<key> <value>` or by the Ansible `config` role.

```yaml
version: 1
presets:
  "qwen3-*":                      # exact name or fnmatch pattern; exact wins
    temperature: 0.6
    top_k: 20
    max_tokens: 2048              # default when the client sends none
    system_prompt: "Answer in English."
    enforce: [top_k]              # enforced keys override client values
routing:
  disabled_models: [llama3:8b]    # hidden from /v1/models, requests get 404
limits:
  per_token: {requests_per_minute: 60, tokens_per_minute: 60000, max_concurrent: 4}
  per_user: {requests_per_minute: 30}
  groups: {students: {tokens_per_minute: 20000}}
  users: {}
  tokens: {tok_ci: {requests_per_minute: 600}} # by token id (console: Tokens & clients)
  max_input_tokens: 32000          # estimated (bytes / 4); larger requests: 400
  max_output_tokens: 4096          # caps max_tokens / max_completion_tokens
  models:
    qwen3-coder: {max_concurrent: 4, queue_length: 32, queue_timeout_seconds: 30}
```

Order inside a request: authentication, routing (alias), disabled-model check, preset,
output cap, limits (every applicable rule must pass: token, user, each group of the user),
per-model queue, upstream. Precedence of generation parameters: the client's value wins,
except for keys listed in `enforce`. Supported preset keys per runtime: llama.cpp gets
`top_k`, `min_p`, `typical_p`, `repeat_penalty`; vLLM gets `top_k`, `min_p`,
`repetition_penalty`, `thinking_token_budget`; Ollama only the OpenAI common keys.

Over a quota the front answers `429` with `Retry-After` (seconds); a full model queue or a
queue timeout also answers `429`. Counters are in memory, per API front process: a
restart resets them. They complement (do not replace) `rate_per_minute` /
`max_concurrent_streams` above, which remain the coarse per-token protection.

### Claude Code model names

Claude Code sends its own model ids (`claude-sonnet-...`, `claude-haiku-...` for background
tasks) unless `ANTHROPIC_MODEL` and `ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL` are set.
Prefer setting those variables to served names (`local-ai clients configure` does). If a
client cannot be configured, add an explicit `model_map` entry.

## Chat gateway tokens and per-user identity

The web chat reaches the API front with one **chat gateway token**
(`/etc/local-ai/tokens/chat-gateway.token`, 0600, scope `chat-gateway`), created by
`local-ai chat setup` (`webchat/gateway.py: ensure_gateway_token`) and rotated from the
[Credentials](credentials.md) page. The console token UI cannot create this scope.

| Rule | Behavior |
|---|---|
| Identity header | A `chat-gateway` token is accepted **only** with the identity header recorded with the token (`extra.user_header`, default `X-Local-AI-User`; Open WebUI uses `X-OpenWebUI-User-Email`). The value is a chat user name or that user's e-mail |
| Refusals (403, OpenAI or Anthropic error style) | Header missing, repeated with different values, malformed, unknown user, disabled user (same message as unknown), model outside the user's effective models |
| Model list | `GET /v1/models` with a gateway token lists only the user's effective models |
| Attribution | Access log, metrics and rate/stream buckets use `chat:<username>`, so one shared gateway token is not throttled globally |
| Other tokens | `inference` tokens: identity headers are **ignored**, never trusted |
| Upstream | Every `X-Local-AI-*` header and the token's identity header are stripped before forwarding |
| Store errors | Unreadable chat store: refused (fail closed); invalid file: the last good copy is kept |

Spoofing is not possible from outside: the header only means something together with the
gateway token, which never leaves the server (0600, read by the chat front end only).

### Personal tokens

Tokens created by chat users (client `user:<username>/<label>`, scope `inference`,
`extra.owner`) are bound to their owner: the identity header is ignored, the owner must
exist and be enabled, the token's expiry is enforced (401 after it), the models are the
owner's effective models intersected with the token's own list, and usage is labelled
`chat:<username>`. See [chat-users.md](chat-users.md#personal-api-tokens).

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
| `/etc/local-ai/tokens/api-tokens.json` | 0640 local-ai | Console, personal and gateway tokens (the `tokens/` directory must be traversable by group `local-ai`); writes are serialized by `api-tokens.json.lock`. |
| `/etc/local-ai/tokens/chat-gateway.token` | 0600 local-ai | Chat gateway token (read by the chat front end). |
| `/etc/local-ai/chat/users.json` | 0640 local-ai | Chat users and groups, read (cached by mtime) to resolve gateway identities. |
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
