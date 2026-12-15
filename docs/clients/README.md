# CLI, IDE and web clients with the local AI server

This guide covers how `local-ai-infra` connects coding agents and chat UIs (Claude Code,
OpenCode, Codex CLI, Aider, ...) to the local inference server, and how it tests them.

Every fact about a client (config keys, environment variables, protocols, non-interactive
flags) comes from [`docs/research/clients.md`](../research/clients.md), verified on
**2026-12-15**. Per-client details, generated from the code, are in
[`integrations/`](../../integrations/README.md).

## Honesty rules

1. **API conformance is not client validation.** `local-ai clients check-backend` proves
   only that the server speaks a protocol subset. A client counts as working only after
   `local-ai clients test` passes against a pinned client version. Even then the result is
   a **smoke test**, not a full validation (see "Test levels" below).
2. **OpenAI-compatible is not Anthropic-compatible.** A server that serves
   `/v1/chat/completions` does not automatically serve `/v1/messages` or `/v1/responses`.
   Compatibility is derived from what the probe *measured*, not from runtime labels.
3. **Support levels are reported as documented.** Claude Code with a local model is
   **EXPERIMENTAL**: Anthropic "doesn't support routing Claude Code to non-Claude models
   through any gateway". Gemini CLI is **NOT SUPPORTED**, so nothing is generated for it.
4. **Only verified config keys are written.** Anything not confirmed in the research is
   listed as **UNVERIFIED**. This list is printed by `clients configure`, shown in each
   `integrations/<client>/README.md`, and summarized below.
5. **Tokens are never written into dotfiles and never printed.** Configs reference the token
   through an environment variable (`LOCAL_AI_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, ...). The
   wrapper `~/.local/bin/<binary>-local` (mode 0700) reads the token file at run time and
   execs the client. `clients env` prints `$(cat FILE)`, never the value.

## Client matrix

`local-ai clients list` shows the same matrix with three extra columns: whether the client
is installed on this host, its version, and its compatibility with the last probed backend.

| Client | Protocol used by local-ai | Support level | Generated | Smoke test (`clients test`) |
|---|---|---|---|---|
| Claude Code | anthropic-messages | **experimental** | wrapper; `--scope project`: `.claude/settings.local.json` env block | `claude -p` |
| OpenCode v2 | openai-chat | native | `~/.config/opencode/opencode.json` (or project `opencode.json`), merged | `opencode run` |
| Aider | openai-chat | native | wrapper only (env: `OPENAI_API_BASE`) | `aider --message ... --yes-always` |
| Codex CLI | **openai-responses** | native | `~/.codex/config.toml` (`wire_api = "responses"`), merged | `codex exec --json` |
| Qwen Code | openai-chat | native | `~/.qwen/settings.json` `modelProviders`, merged | `qwen -p` |
| Goose | openai-chat | native | `~/.config/goose/custom_providers/local_ai.json` | `goose run -t` |
| Crush | openai-chat | native | provider **snippet** (file location unverified) | `crush run` |
| Cline CLI | openai-chat | native | nothing (UI configuration, manual steps) | `cline -y` |
| Continue (`cn`) | openai-chat | native | `~/.continue/config.yaml`, merged (apiKey by hand) | `cn -p` |
| Kilo Code CLI | openai-chat | native | `~/.config/kilo/kilo.jsonc`, merged | `kilo run --auto` |
| Open WebUI | openai-chat | native | env snippet | manual checklist |
| LibreChat | openai-chat | native | `endpoints.custom` snippet | manual checklist |
| Gemini CLI | none | **not supported** | nothing (Gemini API only); MCP *tools* possible | none |
| GitHub Copilot in VS Code (BYOK "Custom Endpoint") | openai-chat (also Responses / Messages) | native | `chatLanguageModels.json` **snippet** (path undocumented) | manual |
| Zed (Zed Agent) | openai-chat | native | `~/.config/zed/settings.json` `language_models.openai_compatible`, merged; `zed-local` wrapper (`LOCAL_AI_API_KEY`) | manual |
| JetBrains AI Assistant | openai-chat | native | nothing: UI only (Providers & API keys) | manual |
| LM Studio (as a client) | openai-chat | **experimental** (plugin, hard-coded model list) | nothing: plugin UI | manual |
| Cursor (now "Grok Build") | none | **not supported** (requests routed through vendor servers) | nothing | none |
| Windsurf (now "Devin Desktop") | none | **not supported** (no custom endpoint documented) | nothing | none |
| ChatGPT (web/desktop) | none | **not supported** (OpenAI models only); MCP *tools*: native (beta, Business/Enterprise/Edu, public HTTPS) | nothing | none |
| Gemini app | none | **not supported** (Google models only); MCP *tools*: native ("Custom apps", personal accounts, US/English) | nothing | none |
| Roo Code | none | archived on 2026-05-15 | nothing | none |

The last eight rows were researched on 2026-12-15 from official vendor documentation; their
sources are listed in each `integrations/<client>/README.md` and in the adapter classes
(they are not yet in `docs/research/clients.md`). Two products were renamed in 2026
according to their vendors' sites: Cursor redirects to "Grok Build" (docs.grok.com), and
Windsurf became "Devin Desktop" on 2026-06-02 (docs.devin.ai).

**MCP is not a model endpoint.** ChatGPT, the Gemini app and Gemini CLI can call *tools*
exposed by an MCP server. They still answer with their vendor's model. `local-ai` does not
ship an MCP server, so this applies only to an MCP server you expose yourself. ChatGPT
requires it to be reachable over public HTTPS.

Backend side (docs/research/runtimes.md §16):

- **`/v1/messages`** (Claude Code): served by llama.cpp, vLLM, SGLang, LMDeploy and Ollama
  0.14.0 or later. Ollama does not serve `count_tokens`.
- **`/v1/responses`** (Codex): documented by llama.cpp, vLLM, SGLang and TensorRT-LLM.

Run the probe rather than trusting these lists.

## End-to-end procedure

All `clients` commands run as **your user** (never with sudo). They write only under `$HOME`
or the project directory you give.

```bash
# 1. Token: store the API token issued for you by the server administrator (one line).
install -m 0600 /dev/null ~/.config/local-ai/token && $EDITOR ~/.config/local-ai/token
#    (or point LOCAL_AI_TOKEN_FILE / --token-file at another file)

# 2. Probe the backend: which protocols are served, streaming, tool calls, auth.
local-ai clients check-backend                 # --url https://host:8443 --ca-file ca.pem
#    -> prints the capability checks and a per-client table:
#       compatible / partial / not-compatible  ("API conformance only - not a client validation")
#    The result is cached in ~/.local/state/local-ai/clients/backend-capabilities.json.

# 3. Configure a client: review, then write (diff shown, confirmation asked).
local-ai clients configure opencode --model qwen3-coder --print
local-ai clients configure opencode --model qwen3-coder          # --scope project --project-dir .
eval "$(local-ai clients env aider --model qwen3-coder)"         # or use ~/.local/bin/aider-local

# 4. Smoke-test it (needs the client installed): PASS / FAIL / SKIP.
local-ai clients test opencode --model qwen3-coder

# 5. Revert: restore the backups and remove the generated files.
local-ai clients unconfigure opencode
```

`local-ai clients list` gives an overview at any time. `--json` turns any command into a
machine-readable result.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | OK |
| 3 | Unsupported client |
| 4 | Smoke test skipped (client not installed, or not scriptable) |
| 8 | Smoke test failed, or no protocol served |
| 13 | Conflict with an existing file |
| 14 | `check-backend` found a broken check on a served protocol, or auth not enforced |
| 15 | Confirmation declined |

### Default model and URL

- **Model:** `--model`, else `clients.default_model`, else the model discovered by the last
  `check-backend`.
- **URL:** `--url`, else `clients.base_url`, else `https://<server.bind_address>:<api_port>`.
  An unspecified bind address (`0.0.0.0`) becomes `127.0.0.1`.
- **Base URLs per protocol:** OpenAI clients get `<url>/v1`. Anthropic clients get `<url>`,
  because they append `/v1/messages` themselves.

### Conflict policy and backups

- **Existing JSON/YAML configs** (`opencode.json`, `kilo.jsonc`, `.qwen/settings.json`,
  `.continue/config.yaml`, `.claude/settings.local.json`): the `local-ai` provider or model
  block is **merged**. Other keys are preserved, and lists of objects are matched by
  `id`/`name`.
- **Codex `config.toml`:** the top-level `model`/`model_provider` keys and the
  `[model_providers.local_ai]` table are replaced. The file is then re-parsed to prove that
  nothing else changed.
- **Merge limits:** a file that cannot be parsed (for example JSONC with comments) is a
  **conflict** and is left untouched. `--force` replaces it, keeping a backup.
- **YAML comments** are lost by a merge. The backup keeps them.
- **Files `local-ai` owns** (wrappers, snippets) are replaced only if `local-ai` wrote them and
  nobody edited them since. Otherwise `--force` is required.
- **Safe writes:** writes are atomic, journaled and rolled back on failure. Backups and the
  journal live in `~/.local/state/local-ai/` (the user-scoped equivalent of
  `/var/backups/local-ai`). `clients unconfigure` restores the **original** pre-`local-ai`
  file, even after several `configure` runs, and refuses files edited since (`--force` to
  override).
- **Claude Code `--scope user`:** this writes only the `claude-local` wrapper, never
  `~/.claude/settings.json`. An `env` block there would redirect every Claude Code session,
  including cloud ones, to the local server. Use `--scope project`, which writes the
  uncommitted `.claude/settings.local.json`. The wrapper also unsets `ANTHROPIC_API_KEY`, so
  a cloud key is never sent to the local server.

### TLS

The API front uses TLS by default. A certificate from a private CA must be trusted by each
client's runtime. The usual generic variables are `NODE_EXTRA_CA_CERTS` for Node.js clients
and `SSL_CERT_FILE` for Python/OpenSSL clients. Their effect on each specific client is
**unverified**: prefer adding the CA to the system trust store. `check-backend` accepts
`--ca-file`. `--insecure` is for testing only.

## Test levels

| Level | Where | Marker | Needs | What it proves |
|---|---|---|---|---|
| Unit | `tests/unit/clients/` | none (default run) | nothing | Every adapter renders valid JSON/YAML/TOML/sh with the endpoint/model, never the token, and the right modes (0600 config, 0700 wrapper). Covers: merges keep unrelated keys and create backups; conflicts; `unconfigure` restores; Gemini CLI refused; compatibility derivation; the probe against an `httpx.MockTransport` fake server (OpenAI chat stream/non-stream, Anthropic SSE sequence, Responses, tool calls, 401); the CLI through `CliRunner` with tmp `HOME`/`LOCAL_AI_ROOT`; `integrations/` in sync with the code |
| API conformance | `tests/api_conformance/` | `integration` | `LOCAL_AI_TEST_URL`, `LOCAL_AI_TEST_TOKEN_FILE`, optional `LOCAL_AI_TEST_MODEL`, `LOCAL_AI_TEST_CA_FILE` | The real server speaks each protocol (protocols not served are skipped). **Not a client validation** |
| Client smoke | `tests/clients/` | `client` | the client binary on PATH + the variables above | Configured into a **temporary HOME**, the real client answers `LOCAL-AI-OK` in non-interactive mode. A smoke test only; the client version is recorded |

```bash
.venv/bin/python -m pytest tests/unit/clients -q
LOCAL_AI_TEST_URL=https://127.0.0.1:8443 LOCAL_AI_TEST_MODEL=qwen3-coder \
  .venv/bin/python -m pytest -m integration tests/api_conformance
LOCAL_AI_TEST_URL=https://127.0.0.1:8443 LOCAL_AI_TEST_MODEL=qwen3-coder \
  .venv/bin/python -m pytest -m client tests/clients            # make clients
```

Clients that are not installed are **skipped with a reason**, never failed. Nothing is
installed automatically, and the real `$HOME` is never modified by the tests.

Not automated yet (docs/research/clients.md §6.2, minimum scenarios 2 to 5): forced tool
calls through each client, multi-turn tool loops, streaming observation, and long-context
prompts. IDE extensions and web UIs (Open WebUI, LibreChat) are covered by API conformance,
config-generation tests and the manual checklist in their `integrations/` README. Report
them as **not client-validated**.

## Unverified points (2026-12-15)

- **OpenCode v2:** the shape of `providers.<id>.models.<model>`, and how to select the
  default model (no documented v2 key).
- **Crush 1.0:** which file holds the `providers` JSON block, the API-key field, whether
  `/v1` belongs in `base_url`, and the `crush run` flags.
- **Continue:** a documented env/secret reference for `apiKey` (not written: add it by
  hand), whether `cn` reads `~/.continue/config.yaml` by default, and the `capabilities`
  shape.
- **Qwen Code:** how a `modelProviders` entry is selected at start-up. The wrapper also
  exports the documented `OPENAI_*` variables.
- **Goose:** selecting a custom provider by name with `GOOSE_PROVIDER`/`--provider`.
- **Aider:** `--no-git` (used by the smoke test so that no repository is created).
- **Codex:** whether `codex exec` requires a git repository.
- **LibreChat:** `${VAR}` substitution in `apiKey`.
- **Open WebUI:** the API-key environment variable (enter the key in the UI).
- **Cline:** the tool-call format with OpenAI-compatible servers.
- **VS Code Copilot:** the location of `chatLanguageModels.json`, the exact field set
  (medium confidence), and the default of the organization BYOK policy.
- **Zed:** the Linux settings path `~/.config/zed/settings.json`, and pointing ACP agents at
  the local server.
- **JetBrains AI Assistant:** use without an AI subscription, and where the key is stored.
- **Cursor/Grok Build:** use with a publicly reachable endpoint.
- **ChatGPT:** developer mode on Plus/Pro and in the desktop apps, and static bearer auth for
  MCP servers.
- **Gemini app:** MCP transport, and whether public HTTPS is required.

## API for other front-ends (web console)

```python
from local_ai_infra.clients import list_clients, get_client, Endpoint
from local_ai_infra.clients.base import TokenRef

endpoint = Endpoint.from_url("https://127.0.0.1:8443", max_context_tokens=32768)
for client in list_clients():
    client.name, client.display_name, client.category, client.homepage
    client.support          # Mapping[Api, SupportLevel]: level per protocol
    client.support_level    # level for client.required_api
    client.mcp_support      # tools via MCP (None = not researched)
    client.setup_steps(endpoint, "my-model")                 # list[str], Markdown
    client.render(endpoint, "my-model", TokenRef(path))      # list[GeneratedFile], may be []
    client.no_settings_reason()                              # why render() is empty
    client.env(endpoint, "my-model"), client.limitations, client.unverified, client.sources
    client.smoke_argv("Reply with exactly: LOCAL-AI-OK")     # list[str] | None
```

- **Categories:** `cli-agent`, `ide-extension`, `desktop-app`, `web-ui`, `hosted-assistant`.
- **No I/O:** `render` and `setup_steps` read and write nothing.
- **Safe downloads:** `GeneratedFile.content` never contains the token value, so each file can
  be offered as a download (`relpath` is relative to `$HOME` or to the project, and `mode`
  is 0600, or 0700 for wrappers).

## Code map

| Module | Role |
|---|---|
| `src/local_ai_infra/clients/base.py` | `Api`, `SupportLevel`, `Endpoint`, `TokenRef`, `GeneratedFile`, `ClientAdapter` (Strategy), wrapper/env generation |
| `src/local_ai_infra/clients/adapters.py` | One class per client, with sources, limitations and unverified points |
| `src/local_ai_infra/clients/registry.py` | Factory and aliases (`claude`, `cn`, `qwen`, ...); refuses Roo Code |
| `src/local_ai_infra/clients/merge.py` | JSON/YAML deep merge, Codex TOML merge, diffs |
| `src/local_ai_infra/clients/probe.py` | `check-backend` probe, capability matrix, compatibility derivation |
| `src/local_ai_infra/clients/service.py` | User-scoped transaction (`UserPaths`), plan/apply/unconfigure, smoke tests |
| `src/local_ai_infra/clients/examples.py` | Generates `integrations/` (`python -m local_ai_infra.clients.examples integrations`) |
| `src/local_ai_infra/cli/clients.py` | `local-ai clients list / configure / env / test / unconfigure / check-backend` |
