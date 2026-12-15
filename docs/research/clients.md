# Client integration with a local inference backend

Phase 1 research and audit for `local-ai-infra`. Scope: CLI, IDE, and web clients that talk to a self-hosted LLM backend over an OpenAI-compatible or Anthropic-compatible HTTP API.

- Research date: 2026-12-15. Every evolving fact below was checked on that date against official documentation, official GitHub repositories, or official package registries (npm, PyPI).
- Confidence scale: **High** means quoted or extracted verbatim from an official page or registry. **Medium** means it comes from an official page, but through a summary or with some ambiguity (for example, a release page with no "latest" flag). **Low** means it was inferred and needs re-checking before anyone relies on it.
- "Unverified" means no official source confirmed the fact on 2026-12-15. It does not mean the feature is absent.
- Config examples use only syntax shown in the cited official docs. The only changes are hostnames, ports, and model IDs, replaced by local placeholders and marked as such.

> **Core rule:** OpenAI-compatible is not the same as Anthropic-compatible. A backend that serves `/v1/chat/completions` does not automatically serve `/v1/messages`. Codex CLI now requires the **Responses API** (`/v1/responses`), not Chat Completions. Each client/backend pair must be validated on the exact wire protocol it uses.

---

## 1. Summary matrix

Legend: **Native**: built in and documented. **Via adapter**: needs a translating proxy such as LiteLLM. **Experimental**: documented as experimental, or documented only by a third party (the backend vendor) and not by the client vendor. **Not supported**: official docs exclude it. **Unverified**: no official source found on 2026-12-15. The numbers in brackets refer to the Sources section.

| Client | OpenAI API | Anthropic API | MCP (client) | A2A | Streaming | Tool calling | Local models |
|---|---|---|---|---|---|---|---|
| Claude Code 2.1.347 | Not supported natively; Via adapter (LiteLLM) [1][2][9] | Native (`ANTHROPIC_BASE_URL`) [1][2] | Native [3] | Unverified (not in docs search) [1] | Native, SSE required [2] | Native, required by backends [6] | Experimental: documented by Ollama, LM Studio, vLLM, and LiteLLM; Anthropic "doesn't support routing Claude Code to non-Claude models" [1][5][6][7][9] |
| OpenCode v2.5.1 (anomalyco/opencode) | Native (`openai-compatible`, `openai-compatible/responses`) [12] | Native (`anthropic-compatible`) [12] | Native (local/remote) [13] | Unverified | Unverified (not documented as a toggle) | Native (`capabilities.tools`) [12] | Native (Ollama, LM Studio, vLLM discovery) [12] |
| Aider 0.86.2 | Native (`OPENAI_API_BASE`) [15] | Unverified for custom base URL | Unverified (not in docs) [17] | Unverified | Native (`--stream`) [17] | Not used: aider uses text edit formats [18] | Native (Ollama `ollama_chat/`) [16] |
| Cline (ext. v4.1.28 / CLI 3.0.76) | Native ("OpenAI Compatible" provider) [19] | Native ("Use custom base URL") [21] | Native [22] | Unverified | Unverified | Unverified (format not documented on fetched pages) | Native (Ollama, LM Studio; "Use Compact Prompt") [20] |
| Roo Code 3.54.0 | n/a: **archived 2026-05-15** [24] | n/a | n/a | n/a | n/a | n/a | n/a |
| Continue (ext. v2.0.0 / `cn` 1.5.47) | Native (`provider: openai` + `apiBase`) [25] | Unverified for custom `apiBase` | Native [27] | Unverified | Unverified | Native (`capabilities: tool_use`) [26] | Native (Ollama provider) [26] |
| Goose 1.63.0 (aaif-goose/goose) | Native (`OPENAI_HOST`, `OPENAI_BASE_PATH`, custom `engine: openai`) [29] | Native (`ANTHROPIC_HOST`, custom provider "Anthropic Compatible") [29] | Native (extensions) [31] | Unverified (ACP documented, not A2A) [30] | Native (`supports_streaming`) [29] | Native, required ("models without it can only do chat completion") [29] | Native (Ollama, `OLLAMA_HOST`) [29] |
| Codex CLI 0.177.4 | Native, **Responses API only** (`wire_api = "responses"` is "the only supported value") [33] | Not supported (no Anthropic wire API) [33] | Native (`mcp_servers`) [33] | Unverified (not in config reference) [33] | Unverified (JSONL output documented, not provider streaming) [36] | Native (needs a tool-capable model) [35] | Native (`--oss` with `ollama` / `lmstudio`) [34][35] |
| Gemini CLI 0.73.0 | Not supported (only Gemini/Vertex base URLs) [37] | Not supported [37] | Native [38] | **Native** (remote subagents over A2A) [39] | Native (`stream-json`) [40] | Native (Gemini API) | Experimental: local Gemma only as a *router*, over the Gemini API (LiteRT-LM) [41] |
| Qwen Code 0.30.1 | Native (`OPENAI_BASE_URL`, `modelProviders.openai`, `wireApi`) [43][44] | Native (`modelProviders.anthropic` with `baseUrl`) [44] | Native (`mcpServers`) [45] | Unverified (design doc only, no user doc) [46] | Native (`streamIdleTimeoutMs`) [44] | Native | Native (Ollama, vLLM, LM Studio examples) [44] |
| Kilo Code 7.8.40 (CLI is an OpenCode fork) | Native (`openai-compatible` provider) [48][49] | Unverified for custom base URL | Native [49] | Unverified | Unverified | Native (`tool_call: true` per model) [48] | Native (Ollama, LM Studio, Atomic Chat) [50] |
| Crush 1.0.0 | Native (`type: completions` or `responses`) [52] | Native (`type: messages`) [52] | Native (stdio, http, sse) [54] | Unverified | Unverified | Native (agent tool permissions) [55], medium confidence | Native (`ollama`, `llamacpp`, `lmstudio`, `litellm`, `omlx` with auto-discovery) [53] |
| Open WebUI 0.14.0 | Native ("OpenAI-Compatible (Chat Completions)") [58] | Not supported natively: Anthropic is reached through its OpenAI-compatible endpoint [58] | Native, Streamable HTTP only; stdio/SSE via `mcpo` [59] | Unverified | Unverified | Native (`tools`/`tool_choice`), with a "Legacy" fallback [58] | Native (Ollama, llama.cpp, vLLM, LM Studio) [58] |
| LobeHub (LobeChat) 2.3.9 | Native (`OPENAI_PROXY_URL`) [61] | Native (`ANTHROPIC_PROXY_URL`) [61] | Native (MCP marketplace); transports unverified [62] | Unverified | Unverified | Unverified | Native (`OLLAMA_PROXY_URL`) [61] |
| LibreChat 0.8.9 | Native (`endpoints.custom`) [64] | Native (`provider: 'anthropic'` on a custom endpoint) [64] | Native (`mcpServers`) [65] | Unverified (no official doc) | Unverified | Native ("pick a model that supports tool calls") [65] | Native (Ollama example) [64] |
| AnythingLLM 1.21.0 | Native (`LLM_PROVIDER='generic-openai'`) [67] | Unverified for custom base URL (no `ANTHROPIC_*` base path in `.env.example`) [67] | Native (stdio, SSE, streamable HTTP) [68] | Unverified | Unverified | Native via agents; format unverified [68] | Native (Ollama, LM Studio, LocalAI, KoboldCPP) [66][67] |

**Key takeaways (2026-12-15):**

1. **Anthropic-protocol clients:** Claude Code, Goose, Qwen Code, Crush, Cline, OpenCode, LibreChat, and LobeHub. For a local backend, Claude Code is by far the most demanding (see section 3).
2. **Responses-only client:** Codex CLI. A backend that serves only `/v1/chat/completions` will not work with it.
3. **Gemini CLI** cannot target OpenAI or Anthropic endpoints. It only accepts a Gemini-API-compatible base URL.
4. **A2A** is documented only by Gemini CLI, as a client of remote A2A agents. Goose and OpenCode document **ACP** (Agent Client Protocol), which is a different protocol.

---

## 2. Repository, license, and version audit

Versions come from GitHub `releases/latest`, npm `dist-tags.latest`, or PyPI, read on 2026-12-15. Repository moves were confirmed with HTTP 301 redirects from github.com.

| Client | Canonical repo | License | Latest version (date) | Install (official) | Notes | Conf. |
|---|---|---|---|---|---|---|
| Claude Code | anthropics/claude-code | Proprietary ("© Anthropic PBC. All rights reserved", Commercial Terms) | 2.1.347 (GitHub 2026-12-14; npm 2026-12-14) | `curl -fsSL https://claude.ai/install.sh \| bash`; npm install is **deprecated** | | High |
| OpenCode | **anomalyco/opencode** (sst/opencode redirects with 301) | MIT | GitHub v2.5.1 (2026-12-09); npm `opencode-ai` 1.19.6 (2026-11-17, v1 line) | `curl -fsSL https://opencode.ai/v2/install \| bash`; `npm i -g @opencode/cli@latest`; `brew install anomalyco/tap/opencode-v2` | v2 changed the config schema (`providers`, `package`, `settings`, `mcp.servers`). Docs keep a separate "V1" section | High (version), Medium (npm v2 version unverified) |
| Aider | Aider-AI/aider | Apache-2.0 | PyPI `aider-chat` 0.86.2 (2026-02-12); GitHub latest release v0.86.0 (2025-08-09); last push 2026-05-22 | `python -m pip install aider-install` then `aider-install` | Low release activity in 2026 | High |
| Cline | cline/cline | Apache-2.0 | Extension v4.1.28 (2026-11-26); CLI npm `cline` 3.0.76 (2026-11-26) | VS Code Marketplace; `npm i -g cline` (package name from npm) | | High |
| Roo Code | RooCodeInc/Roo-Code | Apache-2.0 | v3.54.0 (2026-05-15) | n/a | **Archived 2026-05-15**: "The Roo Code Extension was shut down on May 15th." The README points to ZooCode (a community fork) and Cline | High |
| Continue | continuedev/continue | Apache-2.0 | GitHub v2.0.0-vscode (2026-06-19); npm `@continuedev/cli` 1.5.47 (2026-06-18); repo pushed 2026-12-09 | VS Code/JetBrains marketplaces; `cn` CLI | No tagged release since June 2026 | High |
| Goose | **aaif-goose/goose** (block/goose redirects with 301) | Apache-2.0 | v1.63.0 (2026-12-10) | `curl -fsSL https://github.com/aaif-goose/goose/releases/download/stable/download_cli.sh \| bash` | "part of the Agentic AI Foundation (AAIF) at the Linux Foundation". Docs moved to goose-docs.ai | High |
| Codex CLI | openai/codex | Apache-2.0 | rust-v0.177.4 (2026-12-12); npm 0.177.4 | `curl -fsSL https://chatgpt.com/codex/install.sh \| sh`; `npm install -g @openai/codex`; `brew install --cask codex` | Docs moved from developers.openai.com to learn.chatgpt.com (308 redirects) | High |
| Gemini CLI | google-gemini/gemini-cli | Apache-2.0 | v0.73.0 (2026-12-08) | `npm install -g @google/gemini-cli` or `npx @google/gemini-cli` | | High |
| Qwen Code | QwenLM/qwen-code | Apache-2.0 | npm `@qwen-code/qwen-code` 0.30.1 (2026-12-15). The GitHub "latest" release is an SDK tag | `npm install -g @qwen-code/qwen-code@latest`, or the standalone script in the README | | High |
| Kilo Code | Kilo-Org/kilocode | MIT | v7.8.40 (2026-11-27); npm `@kilocode/cli` 7.8.40 | `npm install -g @kilocode/cli`; `curl -fsSL https://kilo.ai/cli/install \| bash`; `brew install Kilo-Org/tap/kilo` | "Kilo CLI is a fork of OpenCode" | High |
| Crush | charmbracelet/crush | **FSL-1.1-MIT** (source-available; not OSI-approved) | v1.0.0 (2026-12-10); npm `@charmland/crush` 1.0.0 | `brew install charmbracelet/tap/crush`; `npm install -g @charmland/crush`; `go install github.com/charmbracelet/crush@latest` | 1.0 config is a Bash `crushrc` (`~/.config/crush/crushrc`); JSON state lives in `~/.local/share/crush/crush.json` | High |
| Open WebUI | open-webui/open-webui | **Open WebUI License** (BSD-3 plus a branding clause) since v0.6.6 (2025-04-19); code up to v0.6.5 stays BSD-3 | v0.14.0 (2026-12-07) | Docker or `pip install open-webui` | Branding must stay unless the deployment has 50 or fewer users in a rolling 30-day window, written permission, or an enterprise license. Not OSI-approved. PyPI classifier: "Other/Proprietary License" | High |
| LobeHub (LobeChat) | **lobehub/lobehub** (lobehub/lobe-chat redirects with 301) | **LobeHub Community License** (not OSI-approved) | v2.3.9 (2026-12-10) | Docker / self-hosting docs | | High |
| LibreChat | **LibreChat-AI/LibreChat** (danny-avila/LibreChat redirects with 301) | MIT | v0.8.9 (2026-11-17, from the releases page) | Docker Compose | `releases/latest` did not resolve; the version was read from the releases list | Medium |
| AnythingLLM | Mintplex-Labs/anything-llm | MIT | v1.21.0 (2026-12-11) | Desktop app or Docker | | High |

---

## 3. Claude Code in detail

### 3.1 Environment variables (source: [2-ev], [1c]; High)

| Variable | Official meaning (paraphrased from the docs) |
|---|---|
| `ANTHROPIC_BASE_URL` | Overrides the API endpoint so requests go through a proxy or gateway. Since v2.1.196, Remote Control is disabled when it points anywhere other than `api.anthropic.com`. |
| `ANTHROPIC_AUTH_TOKEN` | Value for the `Authorization` header, sent as `Bearer <value>`. Takes precedence over a saved claude.ai login immediately. |
| `ANTHROPIC_API_KEY` | Sent as the `X-Api-Key` header. In interactive mode you approve it once; in `-p` mode it is always used. |
| `apiKeyHelper` (settings key) | A command whose output is sent in **both** `Authorization` and `x-api-key`. Cached for 5 minutes by default (`CLAUDE_CODE_API_KEY_HELPER_TTL_MS`). |
| `ANTHROPIC_MODEL` | The model setting to use. |
| `ANTHROPIC_DEFAULT_SONNET_MODEL` / `_OPUS_MODEL` / `_HAIKU_MODEL` | The model IDs the `sonnet`, `opus`, and `haiku` aliases resolve to. Haiku is also used for background functionality. |
| `ANTHROPIC_SMALL_FAST_MODEL` | **Deprecated.** Use `ANTHROPIC_DEFAULT_HAIKU_MODEL` instead. |
| `ANTHROPIC_DEFAULT_MODEL` | The model new sessions start on (v2.1.236 or later). |
| `ANTHROPIC_CUSTOM_MODEL_OPTION` (+ `_NAME`, `_DESCRIPTION`, `_SUPPORTED_CAPABILITIES`) | Adds a custom entry to the `/model` picker. |
| `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1` | Fills the `/model` picker from the gateway's `/v1/models` endpoint. Off by default. |
| `CLAUDE_CODE_MAX_CONTEXT_TOKENS` | Overrides the assumed context window when routing a model through `ANTHROPIC_BASE_URL`. **Important:** since v2.1.323, an unknown model ID is assumed to have a **1M-token** window. |
| `CLAUDE_CODE_DISABLE_UNKNOWN_MODEL_WINDOW_ENFORCEMENT=1` | Skips proactive auto-compaction for unrecognized model IDs. |
| `CLAUDE_CODE_AUTO_COMPACT_WINDOW` | Sets the auto-compact window. It is clamped to at least 100,000 tokens. |
| `CLAUDE_CODE_MAX_OUTPUT_TOKENS` | For an unrecognized model ID: default 32000, cap 128000. |
| `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1` | Strips pre-release `anthropic-beta` headers, the body fields paired with them, and beta tool-schema fields (`defer_loading`, `eager_input_streaming`). The fix for `Extra inputs are not permitted` errors. |
| `CLAUDE_CODE_DISABLE_STRUCTURED_OUTPUTS=1` | Stops sending `output_config.format`. |
| `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | Any non-empty value, **including `0` or `false`**, disables auto-updates, telemetry, error reporting, `/feedback`, and feature-flag fetching. Unset the variable to re-enable them. It does not affect gateway model discovery. |
| `API_TIMEOUT_MS` | Time to receive response headers. Default 600000. `0` removes the limit (v2.1.305 or later). |
| `ANTHROPIC_CUSTOM_HEADERS` | Extra headers, as newline-separated `Name: Value` pairs. |
| `CLAUDE_CODE_ATTRIBUTION_HEADER=0` | Recommended by **vLLM** to keep prefix caching working on vLLM 0.17.1 and earlier ([6]). |

**The settings.json `env` key** ([2-ev], High): "Add variables under the `env` key in a `settings.json` file … they take effect no matter how `claude` was launched." When both a shell export and a settings file set a variable, **the settings-file value wins** ([1c]). Do not put credentials in a project's `.claude/settings.json`, because that file is committed. Use `~/.claude/settings.json` or `.claude/settings.local.json` instead.

### 3.2 What Claude Code requires from the backend (source: [2]; High)

- **API format:** Anthropic Messages. Inference uses `POST /v1/messages?beta=true`. `POST /v1/messages/count_tokens` is **optional**; without it, Claude Code falls back to a character-based estimate of context usage.
- **Headers:** the gateway must forward `anthropic-beta` and `anthropic-version` unchanged. Claude Code also sends a best-effort `HEAD /api/hello` warm-up probe, which the backend may reject.
- **Streaming (SSE):** required. A buffering gateway makes Claude Code stall. The backend must send the full event sequence, through `message_delta` and `message_stop`. A stream that ends early is treated as a dropped connection. `ping` events matter, because an idle-timeout watchdog aborts silent streams.
- **Tool use:** required in practice. vLLM: "Claude Code requires a model with strong tool calling capabilities" ([6]). Server tools such as WebSearch get a 400 from vLLM.
- **Request fields for unknown model IDs:** with `ANTHROPIC_BASE_URL`, Claude Code sends "Everything current Claude models accept … including adaptive reasoning, effort, and context management", and the upstream may reject these. Mitigations are `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1` and `CLAUDE_CODE_DISABLE_STRUCTURED_OUTPUTS=1`. Troubleshooting also lists version-specific regressions, such as v2.1.265 to v2.1.267 sending a `\p{...}` regex in the Artifact tool schema and v2.1.275 sending an advisor tool entry. **Pin the Claude Code version in tests.**
- **Policy:** "Anthropic doesn't endorse, maintain, or audit third-party gateway products, and **doesn't support routing Claude Code to non-Claude models through any gateway**" ([1]). Using a local model is therefore possible but **unsupported by Anthropic**. The documentation for it comes from the backend vendors.

### 3.3 Local backends that document Claude Code (2026-12-15)

| Backend | Documents Claude Code? | Evidence | Conf. |
|---|---|---|---|
| **Ollama** | Yes. `ollama launch claude`, or `ANTHROPIC_AUTH_TOKEN=ollama`, `ANTHROPIC_API_KEY=""`, `ANTHROPIC_BASE_URL=http://localhost:11434`. Recommends a context window of 64k or more. Its Anthropic layer does **not** support `/v1/messages/count_tokens`, `tool_choice`, prompt caching, or SSE `error` events | [5][5b] | High |
| **vLLM** | Yes. Dedicated "Claude Code" integration page: `--enable-auto-tool-choice --tool-call-parser …`, `--served-model-name` (IDs containing `/` don't work), `ANTHROPIC_AUTH_TOKEN` is required (any value works), and the Opus/Sonnet/Haiku variables should be set to the served name | [6] | High |
| **LM Studio** | Yes. `/v1/messages`; `ANTHROPIC_BASE_URL=http://localhost:1234`, `ANTHROPIC_AUTH_TOKEN=lmstudio`. Accepts `x-api-key` or Bearer. No minimum version documented | [7] | High |
| **LiteLLM** | Yes. A Claude Code tutorial with a unified endpoint (`http://0.0.0.0:4000`) or a `/anthropic` pass-through. Its examples show only Claude models; for non-Claude models, check LiteLLM's compatibility matrix | [9] | High (doc exists), Medium (non-Claude) |
| **llama.cpp (`llama-server`)** | Implements `POST /v1/messages` with SSE streaming and `POST /v1/messages/count_tokens`. "Tool use requires `--jinja` flag." The server README makes "no strong claims of compatibility". **No Claude Code-specific page was found** in the server README | [8] | High (API), Unverified (Claude Code doc) |

### 3.4 Config example (Claude Code + local Ollama; syntax from [5] and [1c])

```bash
# Shell (from Ollama's "manual local setup")
export ANTHROPIC_AUTH_TOKEN=ollama
export ANTHROPIC_API_KEY=""
export ANTHROPIC_BASE_URL=http://localhost:11434
claude --model qwen3.5
```

```json
// ~/.claude/settings.json  (env-block form from code.claude.com; values are local placeholders)
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://localhost:11434",
    "ANTHROPIC_AUTH_TOKEN": "ollama",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  }
}
```

---

## 4. Per-client details

### 4.1 OpenCode v2 (anomalyco/opencode)
- **Config files:** `opencode.json(c)` in the project, `.opencode/opencode.json(c)`, and `~/.config/opencode/opencode.json(c)`. Files are merged from the farthest directory to the nearest ([13b]).
- **Provider schema (v2):** `providers.<id>` with `name`, `env` (an ordered list of credential env var names), `package`, `settings.baseURL`, `headers`, `body`, and `models`. Packages include `@opencode/ai/providers/openai-compatible`, `…/openai-compatible/responses`, and `…/anthropic-compatible` ([12]).
- **Local backends:** Ollama is auto-probed at `http://127.0.0.1:11434`. LM Studio and vLLM have built-in discovery at `:1234/v1` and `:8000/v1`. **vLLM-discovered models start with tools disabled.** Enable them per model with `"capabilities": { "tools": true }` and set `"limit": { "context": … }` ([12]).
- **MCP:** `mcp.servers.<name>` with `type: local|remote`. "V2 does not place server names directly under `mcp`" ([13]).
- **Non-interactive:** `opencode run "<prompt>"` ([13c]).

```jsonc
// opencode.jsonc (syntax from opencode.ai/docs/providers; host is a local placeholder)
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "vllm": {
      "settings": { "baseURL": "http://127.0.0.1:8000/v1" },
    },
  },
}
```

### 4.2 Aider
- **OpenAI-compatible:** `export OPENAI_API_BASE=<endpoint>`, `export OPENAI_API_KEY=<key>`, then `aider --model openai/<model-name>` ([15]).
- **Ollama:** `OLLAMA_API_BASE=http://127.0.0.1:11434`, `aider --model ollama_chat/<model>`. Ollama's default 2k context "silently discards context". Aider sizes `num_ctx` per request, or you can pin it in `.aider.model.settings.yml` with `extra_params.num_ctx` ([16]).
- **Non-interactive:** `--message`/`-m`, `--message-file`, `--yes-always`, `--no-auto-commits` ([17]).
- **Tools:** aider uses text "edit formats" rather than agent tool calling ([18]). No MCP support appears in the options reference.

### 4.3 Cline
- **Settings:** "OpenAI Compatible" provider with Base URL, API Key, Model ID, plus model configuration (Max Output Tokens, Context Window, Image Support) ([19]). The Anthropic provider has "Use custom base URL" ([21]).
- **Local:** Ollama defaults to `http://localhost:11434` and LM Studio to `http://localhost:1234`. Docs recommend enabling **"Use Compact Prompt"** for local models ([20]).
- **CLI headless:** `cline -y "task"` (YOLO, headless), `--json`, and piped stdin ([23]).
- **MCP:** native ([22]). Configuration is mostly done in the UI, so no file-based example is reproduced here.

### 4.4 Roo Code
- **Archived and shut down on 2026-05-15** ([24]). Exclude it from support. The repo suggests ZooCode (a community fork, not evaluated here) and Cline.

### 4.5 Continue
- **Config:** `~/.continue/config.yaml` (YAML; `config.json` is deprecated) ([25][26]).
- **Responses API:** Continue uses `/responses` by default for o-series and gpt-5 models. Set `useResponsesApi: false` to force `/chat/completions` ([25]).
- **Headless:** `cn -p "<prompt>"` (for example with `--allow "*"`) ([28]).

```yaml
# config.yaml (verbatim structure from docs.continue.dev, OpenAI-compatible section)
name: My Config
version: 0.0.1
schema: v1

models:
  - name: <OPENAI_API_COMPATIBLE_PROVIDER_MODEL>
    provider: openai
    model: <MODEL_NAME>
    apiBase: http://localhost:8000/v1
    apiKey: <YOUR_CUSTOM_API_KEY>
```

### 4.6 Goose (aaif-goose/goose, AAIF / Linux Foundation)
- **Environment variables:** `GOOSE_PROVIDER` and `GOOSE_MODEL`. OpenAI-compatible: `OPENAI_API_KEY`, `OPENAI_HOST`, and `OPENAI_BASE_PATH` (default `v1/chat/completions`). Anthropic: `ANTHROPIC_HOST`. Ollama: `OLLAMA_HOST` (default `localhost:11434`) ([29]).
- **Custom providers:** JSON files in `~/.config/goose/custom_providers/`. They "must use OpenAI, Anthropic, or Ollama compatible API formats".
- **Headless:** `goose run -t "<text>" --no-session --provider … --model … -q --output-format json|stream-json` ([30]).
- **Protocols:** ACP via `goose acp` / `goose serve`. A2A is not documented.

```json
// ~/.config/goose/custom_providers/local_vllm.json
// Field set verbatim from goose-docs.ai; values are local placeholders
{
  "name": "local_vllm",
  "engine": "openai",
  "display_name": "Local vLLM",
  "description": "Local OpenAI-compatible server",
  "api_key_env": "LOCAL_VLLM_API_KEY",
  "base_url": "http://127.0.0.1:8000/v1/chat/completions",
  "models": [ { "name": "my-model", "context_limit": 32768 } ],
  "supports_streaming": true,
  "requires_auth": true
}
```

### 4.7 OpenAI Codex CLI
- **Config:** `~/.codex/config.toml`. Custom provider keys: `name`, `base_url`, `env_key`, `wire_api`, `query_params`, `http_headers`, `env_http_headers`. The provider IDs `openai`, `ollama`, `lmstudio`, `amazon-bedrock`, `amazon-bedrock-runtime`, and `gcp` are reserved ([32]).
- **`wire_api`:** "`responses` is the only supported value, and it is the default when omitted" ([33]). **Chat Completions is no longer a selectable wire API**, so the backend must implement `/v1/responses`. llama.cpp documents `/v1/responses` ([8]), and Ollama's Codex integration uses `wire_api = "responses"` ([35]).
- **Local:** `codex --oss` uses `oss_provider = "ollama"` or `"lmstudio"`, or `--local-provider`. Without either, `codex exec` "exits with an error" ([32]). Ollama recommends a context window of at least 64k ([35]).
- **MCP:** `mcp_servers.<id>.command|args|env|url|bearer_token_env_var|enabled` ([33]).
- **Non-interactive:** `codex exec "<task>"`, which runs in a read-only sandbox by default; add `--sandbox workspace-write`. Also `--json` and `-o` ([36]).

```toml
# ~/.codex/config.toml (keys from config-advanced + Ollama Codex page)
model = "gpt-oss:120b"
model_provider = "local_ollama"

[model_providers.local_ollama]
name = "Ollama"
base_url = "http://localhost:11434/v1"
wire_api = "responses"
```

### 4.8 Gemini CLI
- **Custom endpoints:** only `GOOGLE_GEMINI_BASE_URL` (with `gemini-api-key` auth) and `GOOGLE_VERTEX_BASE_URL`. The URL must be HTTPS unless it is localhost ([37]). **No OpenAI or Anthropic provider is documented.** A local backend can work only if it speaks the Gemini API (for example, a translating gateway; not verified here).
- **Local models:** experimental Gemma *routing* model served by LiteRT-LM "accessed via the Gemini API" (`gemini gemma setup`). It makes routing decisions only; it is not the main agent model ([41]).
- **A2A:** "Gemini CLI supports connecting to remote subagents using the Agent-to-Agent (A2A) protocol" ([39]).
- **Headless:** `gemini -p "<prompt>" --output-format json|stream-json` ([40]).

### 4.9 Qwen Code
- **Environment variables:** `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` (alias `QWEN_MODEL`). Set `OPENAI_WIRE_API=responses` for the Responses API ([43]).
- **settings.json `modelProviders`:** keyed by auth type (`openai`, `anthropic`, `gemini`, `vertex-ai`). Each entry has `id`, `envKey`, `baseUrl`, `wireApi`, and `generationConfig.contextWindowSize`. A Qwen3 model served under a custom name (for example with `--served-model-name`) loses inferred thinking and context settings, so declare them explicitly ([44]).
- **Headless:** `qwen -p "<prompt>"`, `--output-format stream-json` ([47]).

```json
// ~/.qwen/settings.json (verbatim subset of the docs' "Local Self-Hosted Models" example)
{
  "env": { "VLLM_API_KEY": "not-needed" },
  "modelProviders": {
    "openai": [
      {
        "id": "llama-3.1-8b",
        "name": "Llama 3.1 8B (vLLM)",
        "envKey": "VLLM_API_KEY",
        "baseUrl": "http://localhost:8000/v1",
        "generationConfig": { "timeout": 120000, "maxRetries": 2, "contextWindowSize": 128000 }
      }
    ]
  }
}
```

### 4.10 Kilo Code
- **Config:** global `~/.config/kilo` (`kilo.jsonc`). Project-level `kilo.json` and `opencode.json` are also read. **`{env:VAR}` is ignored in project-level config**, a safeguard against secret exfiltration by malicious repos ([48][49]).
- **Local models:** set `limit.context` and `limit.output` to the model's real values; "Without them, automatic context management is disabled" ([48]).
- **Headless:** `kilo run --auto "<task>"` ([49]).

```jsonc
// ~/.config/kilo/kilo.jsonc (verbatim structure from kilo.ai custom-models; baseURL is a local placeholder)
{
  "$schema": "https://app.kilo.ai/config.json",
  "model": "openai-compatible/my-model",
  "provider": {
    "openai-compatible": {
      "options": { "apiKey": "{env:MY_PROVIDER_API_KEY}", "baseURL": "http://127.0.0.1:8000/v1" },
      "models": { "my-model": { "name": "My Custom Model", "tool_call": true, "limit": { "context": 128000, "output": 16384 } } }
    }
  }
}
```

### 4.11 Crush 1.0
- **Provider `type`:** `completions` (non-OpenAI OpenAI-compatible servers), `responses`, or `messages` (Anthropic-compatible). The legacy values `openai-compat` and `anthropic` are migrated automatically ([52]).
- **Local types with auto-discovery:** `ollama`, `llamacpp`, `lmstudio`, `litellm`, `omlx` ([53]).
- **Headless:** `crush run` ([55]).

```json
{ "providers": { "llamacpp": { "name": "llama.cpp", "type": "llamacpp", "base_url": "http://localhost:2222" } } }
```

### 4.12 Open WebUI
- **Connections:** in the UI, Admin Settings > Connections > "OpenAI-Compatible (Chat Completions)". Environment variables: `OPENAI_API_BASE_URL(S)`, `OLLAMA_BASE_URL`. These are **ConfigVars**: they are read once and then persisted, so set `RESET_CONFIG_ON_START=true` or `ENABLE_PERSISTENT_CONFIG=false` if environment values must keep winning ([57][58]).
- **MCP:** native since v0.6.31, Streamable HTTP only; use `mcpo` for stdio and SSE servers ([57][59]).
- **License:** see section 2. This matters for any redistribution done by `local-ai-infra`.

### 4.13 LobeHub (LobeChat)
- **Environment variables:** `OPENAI_PROXY_URL`, `OPENAI_MODEL_LIST`, `ENABLED_OLLAMA`, `OLLAMA_PROXY_URL`, `OLLAMA_MODEL_LIST`, `ANTHROPIC_PROXY_URL` ([61]). No vLLM or LM Studio variables were found on that page.

### 4.14 LibreChat

```yaml
# librechat.yaml (verbatim entries from librechat.ai custom endpoints guide)
version: 1.3.19
endpoints:
  custom:
    - name: 'Ollama'
      apiKey: 'ollama'
      baseURL: 'http://host.docker.internal:11434/v1/'
      models:
        default: ['llama3:latest', 'command-r', 'mixtral', 'phi3']
        fetch: true
      titleConvo: true
      titleModel: 'current_model'
```

Use `provider: 'anthropic'` "only for endpoints that speak the native Anthropic Messages API" ([64]). MCP servers are defined under `mcpServers`, and stdio servers must be declared in `librechat.yaml` ([65]).

### 4.15 AnythingLLM

```bash
# docker/.env (verbatim keys from .env.example; values are local placeholders)
LLM_PROVIDER='generic-openai'
GENERIC_OPEN_AI_BASE_PATH='http://127.0.0.1:8000/v1'
GENERIC_OPEN_AI_MODEL_PREF='my-model'
GENERIC_OPEN_AI_MODEL_TOKEN_LIMIT=4096
GENERIC_OPEN_AI_API_KEY=sk-123abc
```

Ollama uses `LLM_PROVIDER='ollama'`, `OLLAMA_BASE_PATH`, `OLLAMA_MODEL_PREF`, and `OLLAMA_MODEL_TOKEN_LIMIT` ([67]). MCP servers go in `anythingllm_mcp_servers.json` in the storage `plugins` directory, with stdio, SSE, or streamable transports ([68]).

---

## 5. Common limitations with local models

| Issue | Evidence | Mitigation |
|---|---|---|
| Small default context (Ollama 2k historically; Ollama docs call for 64k or more for Claude Code and Codex) | [5][16][35] | Set `OLLAMA_CONTEXT_LENGTH` or `num_ctx`, and declare the window client-side (`CLAUDE_CODE_MAX_CONTEXT_TOKENS`, `limit.context`, `contextWindowSize`, `context_limit`) |
| Claude Code assumes **1M tokens** for unknown model IDs | [2] | Always set `CLAUDE_CODE_MAX_CONTEXT_TOKENS` for local models |
| Tool-call parsing depends on the server (vLLM `--tool-call-parser`, llama.cpp `--jinja`) | [6][8] | Treat parser flags as part of the backend profile, and test with tool-call smoke tests |
| Clients disable tools when capabilities are unknown (OpenCode with vLLM; Continue; Kilo) | [12][26][48] | Declare tool capability per model |
| Anthropic-compat layers are partial (Ollama: no `count_tokens`, `tool_choice`, or caching) | [5b] | Expect Claude Code to fall back to estimated token counts |
| Beta fields rejected by non-Anthropic upstreams | [1c][2] | `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1`, and pin the Claude Code version |
| Model IDs containing `/` break Claude Code with vLLM | [6] | `--served-model-name` |

---

## 6. Test plan for clients (design only)

> **A generic API conformance test is not a client validation.** Passing `/v1/messages` or `/v1/chat/completions` probes proves only that the backend speaks the protocol subset under test. Each client sends its own headers, beta fields, tool schemas, and streaming expectations. A client is "validated" only by an end-to-end run of that client, at a pinned version, against the backend.

### 6.1 Layer A: backend API conformance (always runs, no client needed)

For each enabled protocol on the backend:

1. **OpenAI Chat Completions** (`POST /v1/chat/completions`): non-streaming; streaming (SSE `data:` chunks ending in `[DONE]`); a `tools` request that returns a `tool_calls` array with valid JSON `arguments`; a tool-result round trip; `GET /v1/models`.
2. **OpenAI Responses** (`POST /v1/responses`): needed for Codex CLI, for Crush `type: responses`, for Qwen `wireApi: "responses"`, and for Continue with certain models. Cover non-streaming, streaming events, and function calls.
3. **Anthropic Messages** (`POST /v1/messages` with `anthropic-version: 2023-06-01`): non-streaming; streaming with the **full event order** (`message_start` … `content_block_*` … `message_delta`, `message_stop`) and `ping` tolerance; a `tool_use` block followed by a `tool_result` round trip; `x-api-key` and Bearer auth both accepted; unknown `anthropic-beta` values tolerated; optional `POST /v1/messages/count_tokens` (record whether it is present).
4. **Negative tests:** `max_tokens: 1` (Claude Code uses it for warm-up; vLLM rejects `0`); 401 on a wrong token; HTML or proxy error detection.
5. **Context:** a prompt near the declared window must either succeed or return a recognizable "prompt too long" error, not silent truncation.

These tests produce a **backend capability profile**: which protocols are present, whether `count_tokens` exists, whether tool calls work, and whether streaming is correct. The profile gates which clients the tool offers to configure.

### 6.2 Layer B: client smoke tests (conditional on installation)

Each test is skipped (not failed) when `command -v <bin>` fails. All tests pin the client version, use a throwaway git repo, set timeouts, and capture exit codes and output.

| Client | Non-interactive entry point (official) | Wire API exercised | Suggested assertions |
|---|---|---|---|
| Claude Code | `claude --bare -p "<prompt>" --output-format json` ([10]) | Anthropic Messages | exit 0; `.result` non-empty; second prompt that forces a `Read` tool call with `--allowedTools "Read"` |
| OpenCode | `opencode run "<prompt>"` ([13c]) | OpenAI / Anthropic-compatible | exit 0; output non-empty |
| Aider | `aider --model openai/<m> --message "<prompt>" --yes-always --no-auto-commits` ([17]) | OpenAI Chat | file edited as requested |
| Codex CLI | `codex exec --json "<prompt>"` (add `--sandbox workspace-write` for edits) ([36]) | **Responses** | JSONL events parse; exit 0 |
| Gemini CLI | `gemini -p "<prompt>" --output-format json` ([40]) | Gemini API only; **skip unless a Gemini-compatible endpoint is configured** | `.response` present |
| Qwen Code | `qwen -p "<prompt>" --output-format stream-json` ([47]) | OpenAI / Anthropic / Responses | stream parses |
| Goose | `goose run -t "<prompt>" --no-session -q --output-format json` ([30]) | OpenAI / Anthropic / Ollama | exit 0 |
| Kilo Code | `kilo run --auto "<prompt>"` ([49]) | OpenAI-compatible | exit 0 |
| Crush | `crush run "<prompt>"` ([55]) | completions / responses / messages | exit 0 (exact flags unverified; check `crush run --help`) |
| Cline CLI | `cline -y "<prompt>"` or `cline --json "<prompt>"` ([23]) | OpenAI-compatible / Anthropic | `run_result` line present |
| Continue CLI | `cn -p "<prompt>"` ([28]) | OpenAI-compatible | exit 0 |

Minimum scenarios per client: (1) plain answer; (2) a forced single tool call, such as reading a file; (3) a multi-turn tool loop, such as editing a file and then running a test; (4) streaming observed (where the output format allows it); (5) a long-context prompt near the configured window.

### 6.3 Clients that can't be automated (IDE extensions and web UIs)

The Cline and Continue IDE extensions, Kilo IDE, Open WebUI, LobeHub, LibreChat, and AnythingLLM are covered by:

- **Layer A conformance** on exactly the protocol they use (Chat Completions for most; Anthropic for LibreChat `provider: anthropic`, LobeHub `ANTHROPIC_PROXY_URL`, and Cline's custom Anthropic base URL).
- **Config generation tests:** the files `local-ai-infra` writes (YAML, JSON, `.env`) parse and match the documented schema.
- **API-level tests for the web UIs** where they expose one (for example, Open WebUI's OpenAI-compatible API, if enabled). The specific endpoints were not verified here.
- **A documented manual checklist,** marked **"not client-validated"** in reports.

---

## 7. Open questions and unverified items

- OpenCode v2 npm `@opencode/cli` exact version and date (only the GitHub tag v2.5.1 was confirmed).
- Whether LiteLLM's Claude Code compatibility matrix covers non-Claude models routed to vLLM, Ollama, or llama.cpp upstreams.
- Exact tool-call format used by Cline (native versus prompt-based) with OpenAI-compatible local servers.
- Crush `run` flags (output format, auto-approve).
- Open WebUI's own Anthropic Messages endpoint, which is mentioned in its docs but not described.
- A2A support in every client except Gemini CLI.
- LibreChat "latest" release flag. v0.8.9 was read from the releases list.

---

## Sources

All sources accessed 2026-12-15.

| # | Org | Title | URL | Type | Date |
|---|---|---|---|---|---|
| 1 | Anthropic | Other LLM gateways | https://code.claude.com/docs/en/llm-gateway | Official docs | n/a |
| 1c | Anthropic | Connect Claude Code to an LLM gateway | https://code.claude.com/docs/en/llm-gateway-connect | Official docs | n/a |
| 2 | Anthropic | Claude Code gateway compatibility guide | https://code.claude.com/docs/en/llm-gateway-protocol | Official docs | n/a |
| 2-ev | Anthropic | Environment variables | https://code.claude.com/docs/en/env-vars | Official docs | n/a |
| 3 | Anthropic | MCP | https://code.claude.com/docs/en/mcp | Official docs | n/a |
| 4 | Anthropic | Model configuration | https://code.claude.com/docs/en/model-config | Official docs | n/a |
| 5 | Ollama | Claude Code integration | https://docs.ollama.com/integrations/claude-code | Official docs | n/a |
| 5b | Ollama | Anthropic compatibility | https://docs.ollama.com/api/anthropic-compatibility | Official docs | n/a |
| 6 | vLLM | Claude Code integration | https://docs.vllm.ai/en/latest/serving/integrations/claude_code.html | Official docs | n/a |
| 7 | LM Studio | Anthropic compatibility | https://lmstudio.ai/docs/developer/anthropic-compat | Official docs | n/a |
| 8 | ggml-org | llama.cpp server README | https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md | Official repo | main @ 2026-12-15 |
| 9 | BerriAI | LiteLLM: Claude Code tutorial | https://docs.litellm.ai/docs/tutorials/claude_responses_api | Official docs | n/a |
| 10 | Anthropic | Run Claude Code programmatically | https://code.claude.com/docs/en/headless | Official docs | n/a |
| 11 | Anthropic | claude-code repo / README / LICENSE.md | https://github.com/anthropics/claude-code | Official repo | v2.1.347, 2026-12-14 |
| 12 | Anomaly (OpenCode) | Providers | https://opencode.ai/docs/providers | Official docs | n/a |
| 13 | Anomaly (OpenCode) | MCP servers | https://opencode.ai/docs/mcp-servers | Official docs | n/a |
| 13b | Anomaly (OpenCode) | Config | https://opencode.ai/docs/config | Official docs | n/a |
| 13c | Anomaly (OpenCode) | CLI | https://opencode.ai/docs/cli | Official docs | n/a |
| 14 | Anomaly (OpenCode) | opencode repo | https://github.com/anomalyco/opencode | Official repo | v2.5.1, 2026-12-09 |
| 15 | Aider | OpenAI compatible APIs | https://aider.chat/docs/llms/openai-compat.html | Official docs | n/a |
| 16 | Aider | Ollama | https://aider.chat/docs/llms/ollama.html | Official docs | n/a |
| 17 | Aider | Scripting / options reference | https://aider.chat/docs/scripting.html ; https://github.com/Aider-AI/aider/blob/main/aider/website/docs/config/options.md | Official docs | n/a |
| 18 | Aider | Edit formats | https://aider.chat/docs/more/edit-formats.html | Official docs | n/a |
| 19 | Cline | OpenAI Compatible provider | https://docs.cline.bot/provider-config/openai-compatible | Official docs | n/a |
| 20 | Cline | Ollama / local models | https://docs.cline.bot/provider-config/ollama | Official docs | n/a |
| 21 | Cline | Anthropic provider | https://docs.cline.bot/provider-config/anthropic | Official docs | n/a |
| 22 | Cline | MCP overview | https://docs.cline.bot/mcp/mcp-overview | Official docs | n/a |
| 23 | Cline | CLI overview | https://docs.cline.bot/cli/overview | Official docs | n/a |
| 24 | Roo Code Inc. | Roo-Code repo (archived) | https://github.com/RooCodeInc/Roo-Code | Official repo | archived 2026-05-15 |
| 25 | Continue | OpenAI provider | https://docs.continue.dev/customize/model-providers/top-level/openai | Official docs | n/a |
| 26 | Continue | Ollama provider | https://docs.continue.dev/customize/model-providers/top-level/ollama | Official docs | n/a |
| 27 | Continue | MCP tools | https://docs.continue.dev/customize/mcp-tools | Official docs | n/a |
| 28 | Continue | CLI tool permissions / headless (docs source) | https://github.com/continuedev/continue/tree/main/docs/cli | Official repo | main @ 2026-12-15 |
| 29 | AAIF / goose | Supported LLM providers | https://goose-docs.ai/docs/getting-started/providers | Official docs | n/a |
| 30 | AAIF / goose | CLI commands | https://goose-docs.ai/docs/guides/goose-cli-commands | Official docs | n/a |
| 31 | AAIF / goose | Using extensions | https://goose-docs.ai/docs/getting-started/using-extensions | Official docs | n/a |
| 31b | AAIF / goose | goose repo | https://github.com/aaif-goose/goose | Official repo | v1.63.0, 2026-12-10 |
| 32 | OpenAI | Codex advanced configuration | https://learn.chatgpt.com/docs/config-file/config-advanced | Official docs | n/a |
| 33 | OpenAI | Codex configuration reference | https://learn.chatgpt.com/docs/config-file/config-reference | Official docs | n/a |
| 34 | OpenAI | codex repo README | https://github.com/openai/codex | Official repo | rust-v0.177.4, 2026-12-12 |
| 35 | Ollama | Codex integration | https://docs.ollama.com/integrations/codex | Official docs | n/a |
| 36 | OpenAI | Codex non-interactive mode | https://learn.chatgpt.com/docs/non-interactive-mode | Official docs | n/a |
| 37 | Google | Gemini CLI configuration reference | https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/configuration.md | Official repo docs | main @ 2026-12-15 |
| 38 | Google | Gemini CLI MCP servers | https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md | Official repo docs | main @ 2026-12-15 |
| 39 | Google | Gemini CLI remote subagents (A2A) | https://github.com/google-gemini/gemini-cli/blob/main/docs/core/remote-agents.md | Official repo docs | main @ 2026-12-15 |
| 40 | Google | Gemini CLI headless mode | https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md | Official repo docs | main @ 2026-12-15 |
| 41 | Google | Local model routing (experimental) | https://github.com/google-gemini/gemini-cli/blob/main/docs/core/local-model-routing.md | Official repo docs | main @ 2026-12-15 |
| 42 | Google | gemini-cli repo | https://github.com/google-gemini/gemini-cli | Official repo | v0.73.0, 2026-12-08 |
| 43 | Qwen (Alibaba) | Qwen Code auth | https://github.com/QwenLM/qwen-code/blob/main/docs/users/configuration/auth.md | Official repo docs | main @ 2026-12-15 |
| 44 | Qwen (Alibaba) | Model providers | https://qwenlm.github.io/qwen-code-docs/en/users/configuration/model-providers/ (source: docs/users/configuration/model-providers.md) | Official docs | n/a |
| 45 | Qwen (Alibaba) | Settings (mcpServers) | https://github.com/QwenLM/qwen-code/blob/main/docs/users/configuration/settings.md | Official repo docs | main @ 2026-12-15 |
| 46 | Qwen (Alibaba) | Agent communication design note (A2A) | https://github.com/QwenLM/qwen-code/blob/main/docs/design/2026-09-27-agent-communication-pr-split.zh-CN.md | Design doc | 2026-09-27 |
| 47 | Qwen (Alibaba) | Headless mode | https://github.com/QwenLM/qwen-code/blob/main/docs/users/features/headless.md | Official repo docs | main @ 2026-12-15 |
| 48 | Kilo Code | Custom models | https://kilo.ai/docs/code-with-ai/agents/custom-models | Official docs | n/a |
| 49 | Kilo Code | kilocode README | https://github.com/Kilo-Org/kilocode | Official repo | v7.8.40, 2026-11-27 |
| 50 | Kilo Code | Using local models | https://kilo.ai/docs/automate/extending/local-models | Official docs | n/a |
| 51 | Charmbracelet | crush README / LICENSE.md | https://github.com/charmbracelet/crush | Official repo | v1.0.0, 2026-12-10 |
| 52 | Charmbracelet | Custom providers | https://crush.charm.land/providers/custom | Official docs | n/a |
| 53 | Charmbracelet | Local models | https://crush.charm.land/providers/local | Official docs | n/a |
| 54 | Charmbracelet | MCPs | https://crush.charm.land/integrations/mcps | Official docs | n/a |
| 55 | Charmbracelet | CLI commands reference / getting started | https://crush.charm.land/reference/cli ; https://crush.charm.land/getting-started | Official docs | n/a |
| 56 | Charmbracelet | Configuration (crushrc) | https://crush.charm.land/configuration | Official docs | n/a |
| 57 | Open WebUI | Environment variable configuration | https://docs.openwebui.com/reference/env-configuration/ | Official docs | n/a |
| 58 | Open WebUI | Starting with OpenAI-compatible | https://docs.openwebui.com/getting-started/quick-start/connect-a-provider/starting-with-openai-compatible/ | Official docs | n/a |
| 59 | Open WebUI | MCP servers | https://docs.openwebui.com/features/tools/mcp/ | Official docs | n/a |
| 60 | Open WebUI | License | https://docs.openwebui.com/license | Official docs | license change v0.6.6, 2025-04-19 |
| 61 | LobeHub | Model provider environment variables | https://lobehub.com/docs/self-hosting/environment-variables/model-provider | Official docs | n/a |
| 62 | LobeHub | lobehub repo README / LICENSE | https://github.com/lobehub/lobehub | Official repo | v2.3.9, 2026-12-10 |
| 63 | LibreChat | LibreChat repo | https://github.com/LibreChat-AI/LibreChat | Official repo | v0.8.9, 2026-11-17 |
| 64 | LibreChat | Custom endpoints quick start | https://www.librechat.ai/docs/quick_start/custom_endpoints | Official docs | n/a |
| 65 | LibreChat | MCP | https://www.librechat.ai/docs/features/mcp | Official docs | n/a |
| 66 | Mintplex Labs | AnythingLLM local LLM setup (LM Studio) | https://docs.anythingllm.com/setup/llm-configuration/local/lmstudio | Official docs | n/a |
| 67 | Mintplex Labs | anything-llm docker/.env.example | https://github.com/Mintplex-Labs/anything-llm/blob/master/docker/.env.example | Official repo | v1.21.0, 2026-12-11 |
| 68 | Mintplex Labs | MCP compatibility overview | https://docs.anythingllm.com/mcp-compatibility/overview | Official docs | n/a |
| 69 | npm, Inc. | npm registry metadata (claude-code, opencode-ai, codex, gemini-cli, qwen-code, crush, kilocode cli, continuedev cli, cline) | https://registry.npmjs.org/ | Registry | read 2026-12-15 |
| 70 | PSF | PyPI JSON (aider-chat, open-webui) | https://pypi.org/pypi/aider-chat/json ; https://pypi.org/pypi/open-webui/json | Registry | read 2026-12-15 |
| 71 | GitHub | REST API repo/release metadata and 301 redirects | https://api.github.com/repos/ | Registry/API | read 2026-12-15 |
