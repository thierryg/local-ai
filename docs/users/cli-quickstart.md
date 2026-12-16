# Use the local AI from the command line (CLI clients)

This guide is for **end users** (developers, analysts) who want to use the organization's
local AI server from a terminal: coding agents such as OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue (`cn`) or, experimentally, Claude Code.

It walks you from the invitation e-mail to a first prompt, then covers day-to-day use,
troubleshooting and security. You need **no administrator rights** on your workstation: every
command below runs as your own user and writes only in your home directory.

Administrators: the server side is described in
[`docs/administration/web-chat.md`](../administration/web-chat.md) and
[`docs/clients/README.md`](../clients/README.md).

## Contents

- [Overview](#overview)
- [Step 1: your account](#step-1-your-account)
- [Step 2: first sign-in, password, two-factor authentication](#step-2-first-sign-in-password-two-factor-authentication)
- [Step 3: create a personal API token](#step-3-create-a-personal-api-token)
- [Step 4: install the `local-ai` tool on your workstation](#step-4-install-the-local-ai-tool-on-your-workstation)
- [Step 5: `local-ai clients login`](#step-5-local-ai-clients-login)
- [Step 6: install the CLI clients](#step-6-install-the-cli-clients)
- [Step 7: configure the clients](#step-7-configure-the-clients)
- [Step 8: run a client and send a first prompt](#step-8-run-a-client-and-send-a-first-prompt)
- [Step 9: test](#step-9-test)
- [All in one: `local-ai clients setup`](#all-in-one-local-ai-clients-setup)
- [Day-to-day use](#day-to-day-use)
- [Troubleshooting](#troubleshooting)
- [Security rules](#security-rules)
- [Command reference](#command-reference)

## Overview

Two doors lead to the same models:

| | Browser | Command line (this guide) |
|---|---|---|
| Address | `https://<server>/` (the chat) | `https://<server>:8443/v1` (the **API front**; the port may differ, see "My account") |
| Credential | your user name and password (+ 2FA) | a **personal API token** (`lai_...`) that you create yourself |
| Models | the models allowed to your account | the same models, the same limits |

The token is checked by the API front on every request: it must be active and not expired,
your account must be enabled, and the model you ask for must be allowed for you. Your requests
are counted for you, exactly as in the browser.

```mermaid
sequenceDiagram
  autonumber
  actor U as You
  participant B as Browser (chat)
  participant W as Workstation (local-ai tool)
  participant A as API front :8443
  participant C as CLI client (e.g. opencode)
  U->>B: open the invitation link, set password (+2FA)
  U->>B: My account > Personal API tokens > Create
  B-->>U: token lai_... (shown once) + server address + CA fingerprint
  U->>W: local-ai clients login --server https://host [--fetch-ca]
  W->>A: GET /_auth/ca.pem (internal CA only, then you confirm the fingerprint)
  W->>A: GET /v1/models (Authorization: Bearer token)
  A-->>W: models allowed to your account
  W->>W: write ~/.config/local-ai/{client.toml,token,ca.pem} (0600)
  U->>W: local-ai clients install --all
  W->>W: npm / uv / pipx / vendor script (your user, no sudo)
  U->>W: local-ai clients configure opencode --model M
  W->>W: write opencode.json + ~/.local/bin/opencode-local (backup kept)
  U->>C: opencode-local
  C->>A: POST /v1/chat/completions (token read from the file at run time)
  A-->>C: answer from the local model
```

```mermaid
flowchart TD
  A[Invitation e-mail] --> B[First sign-in in the browser<br/>password, 2FA]
  B --> C[My account: create a personal API token<br/>one per workstation]
  C --> D{local-ai tool installed<br/>on the workstation?}
  D -- no --> E[uv tool install local-ai-infra<br/>or pipx install]
  D -- yes --> F
  E --> F[local-ai clients login]
  F --> G{Server TLS mode}
  G -- public certificate --> H[token checked: GET /v1/models]
  G -- internal CA --> I[--fetch-ca: compare the SHA-256 fingerprint<br/>or --ca-file from your admin]
  I --> H
  H -- 401/403 --> C
  H -- OK --> J[local-ai clients install --all<br/>or a selection]
  J --> K{prerequisites present?<br/>Node.js, uv/pipx, curl}
  K -- no --> L[install them from the official links shown]
  L --> J
  K -- yes --> M[local-ai clients configure NAME --model M]
  M --> N[local-ai clients test NAME]
  N --> O[run NAME-local]
```

Shortcut: steps 5 to 9 can be done in one guided command, `local-ai clients setup`
([below](#all-in-one-local-ai-clients-setup)).

## Step 1: your account

Your administrator creates your chat account (console `/admin/chat-users`, or
`local-ai chat users add`). You receive **either**:

- an **invitation e-mail** with a link `https://<server>/_auth/link/...`. The link works once
  and expires (48 hours by default); ask for a new one if it has expired;
- **or** a temporary password, given to you by the administrator.

With single sign-on (SSO), you sign in with your organization's account instead and your chat
account is created at the first sign-in.

Ask your administrator for, and keep:

- the **chat address** (for example `https://ai.example.org`);
- the **API address** if it is not the default (`https://ai.example.org:8443`);
- if the server uses a private certificate authority, its **SHA-256 fingerprint** (out of
  band: e-mail, ticket, phone). It lets you check the CA in step 5.

## Step 2: first sign-in, password, two-factor authentication

1. Open the invitation link (or the chat address) in your browser.
2. Choose your password (or replace the temporary one: the chat asks first).
3. If your account requires a second factor (2FA), scan the QR code with an authenticator
   app (TOTP: Aegis, FreeOTP, Google Authenticator, 1Password...), type the 6-digit code and
   **store the recovery codes** somewhere safe.

The chat's own guide (`/_auth/guide`) details these pages. The browser is needed only for
this step and for managing your tokens; everything else happens in the terminal.

## Step 3: create a personal API token

1. In the chat, open **My account** (`/_auth/account`), section **Personal API tokens**.
2. Fill in:
   - **Label**: name the machine and the use, for example `laptop-dev cli`. One token per
     workstation is recommended: you can then revoke one machine without touching the others.
   - **Validity**: the shortest useful duration. Every token expires (at most 90 days by
     default, `chat.personal_token_max_days`). You can have at most 5 active tokens by
     default.
   - Your **password** (asked again: creating a token is a sensitive action).
3. Click **Create**. The token (`lai_...`) is shown **once**: copy it now. If you lose it,
   revoke it and create another one.

The page also shows the API address and, when the server uses a private CA, the commands to
use in step 5. Do not paste the token anywhere else than the `local-ai clients login` prompt.

## Step 4: install the `local-ai` tool on your workstation

The `local-ai` command is the same program the server uses; on a workstation it needs only its
base dependencies (no server extras, no GPU library, no root). Python 3.11 or later is
required.

**Linux and macOS** (pick one):

```bash
# uv (https://docs.astral.sh/uv/getting-started/installation/)
uv tool install local-ai-infra

# pipx (https://pipx.pypa.io/stable/)
pipx install local-ai-infra
```

If your organization does not publish the package on a Python index, your administrator gives
you a wheel file or a source directory; install it the same way:

```bash
uv tool install ./local_ai_infra-<version>-py3-none-any.whl     # or a source directory
```

Then check: `local-ai --version` and `local-ai clients --help`. If the shell does not find
`local-ai`, add `~/.local/bin` to your `PATH` (`uv tool update-shell` or `pipx ensurepath`
does it for you) and open a new terminal.

**Windows**: use **WSL2** (Windows Subsystem for Linux,
<https://learn.microsoft.com/en-us/windows/wsl/install>) and follow the Linux instructions
inside your WSL distribution. Native Windows is **not supported** by `local-ai`: the wrappers
are POSIX shell scripts and the file permissions model differs. On native Windows, configure
each client by hand from its page in [`integrations/`](../../integrations/README.md): base
URL `https://<server>:8443/v1`, API key = your token, model = a model allowed to you, and add
the server CA to the Windows certificate store if it is private.

## Step 5: `local-ai clients login`

```bash
local-ai clients login --server https://ai.example.org
```

- `--server` is the API front. `https://` and port `8443` are added when you omit them; give
  the port when your administrator uses another one (`https://ai.example.org:9443`).
- The command asks for the token with a **hidden prompt**: paste it and press Enter. Nothing
  is echoed and the token never appears in the command line or the shell history.
- In scripts, use `--token-file FILE` (the file stays where it is and must be mode 0600) or
  `--token-stdin` (`local-ai clients login -s ... --token-stdin < FILE`).

What `login` does:

1. Checks the token with `GET /v1/models` and lists **the models your account may use**.
   Nothing is written if the server refuses the token.
2. Stores, readable by you only (directory 0700, files 0600):

   | File | Content |
   |---|---|
   | `~/.config/local-ai/client.toml` | server URL, token file path, CA paths and fingerprint, default model (no secret) |
   | `~/.config/local-ai/token` | the token (not created when you use `--token-file`) |
   | `~/.config/local-ai/ca.pem` | the server's private CA (only with `--fetch-ca` / `--ca-file`) |
   | `~/.config/local-ai/ca-bundle.pem` | your system's CA roots plus that CA (for clients that need one bundle) |

3. Every later `local-ai clients` command uses these values by default (`--url`,
   `--token-file`, `--ca-file`, `--model` still override them).

`local-ai clients status` re-checks the token and shows the profile at any time.

### Private certificate authority (TLS mode `internal`)

When the server is not reachable under a public name, it uses its own certificate authority
(CA). Your system does not trust it, so `login` fails with a TLS error until you trust that CA.
Two ways:

- `--ca-file FILE`: your administrator gave you the CA file (`root.crt`/`ca.pem`).
- `--fetch-ca`: `login` downloads the CA from the chat site (`https://<host>/_auth/ca.pem`;
  `--chat-url` if the chat is not on port 443), shows its **SHA-256 fingerprint** and asks
  you to confirm it:

  ```text
  Certificate authority of the server (trust on first use)
  [INFO] SHA-256 fingerprint: 3A:91:...:C4
  [INFO] Compare it with the fingerprint shown on the chat 'My account' page ...
  ? Does it match exactly? Type 'yes' to trust it:
  ```

  This is **trust on first use**: the download itself cannot be verified (that is the point
  of the CA), so the check is only as good as the fingerprint you compare it with. Use a value
  you got through another trusted channel: the administrator's e-mail or ticket, or the
  "My account" page **if your browser already trusts the server** (a certificate warning you
  clicked through does not count). If the values differ, answer no and contact your
  administrator: someone may be intercepting the connection.

  Non-interactive: `--ca-fingerprint SHA256` compares automatically and refuses on mismatch.
  `--yes` alone is never accepted for this question.

Only paths are stored: the CA is used by `local-ai` itself, by the wrappers (`*-local`) and by
`clients env` / `clients test` through the variables each client runtime reads (see
[TLS errors](#tls-errors-per-runtime)). Your system trust store is not modified.

## Step 6: install the CLI clients

```bash
local-ai clients install --all --dry-run     # preview: what, how, which version
local-ai clients install --all               # install every supported terminal client
local-ai clients install opencode aider      # or a selection
local-ai clients install                     # or pick from a numbered menu
```

Rules:

- **Your user only, never sudo.** npm packages go to your npm prefix when it is writable
  (nvm, fnm, Homebrew Node), otherwise to `~/.local` (`npm install -g --prefix ~/.local`);
  `uv tool`, `pipx` and the vendor scripts install under your home directory. Running the
  command as root is refused.
- **Official methods only**, as documented by each vendor, in this order of preference:

  | Client | Method used by `install` | Version installed | Fallbacks |
  |---|---|---|---|
  | Claude Code (experimental) | vendor script `claude.ai/install.sh` | 2.1.347 | - |
  | OpenCode | vendor script `opencode.ai/v2/install --version` | 2.5.1 | npm `@opencode/cli`; Homebrew (macOS) |
  | Aider | `uv tool install --python python3.12 aider-chat==0.86.2` | 0.86.2 | `pipx install aider-chat==0.86.2` |
  | Codex CLI | `npm install -g @openai/codex@0.177.4` | 0.177.4 | vendor script `--release`; Homebrew cask (macOS) |
  | Qwen Code | `npm install -g @qwen-code/qwen-code@0.30.1` (Node.js >= 22) | 0.30.1 | - |
  | Goose | vendor script `download_cli.sh` (`GOOSE_VERSION`, `CONFIGURE=false`) | 1.63.0 | - |
  | Crush | `npm install -g @charmland/crush@1.0.0` | 1.0.0 | Homebrew (macOS) |
  | Cline CLI | `npm install -g cline@3.0.76` | 3.0.76 | - |
  | Continue (`cn`) | `npm install -g @continuedev/cli@1.5.47` | 1.5.47 | - |
  | Kilo Code CLI | `npm install -g @kilocode/cli@7.8.40` | 7.8.40 | Homebrew (macOS) |

  Versions are the ones recorded and checked on 2026-12-15; Homebrew routes install the
  latest release (reported as such). `--all` skips IDE extensions, desktop and web
  applications (VS Code Copilot, Zed, JetBrains, LM Studio, Open WebUI, LibreChat: install them
  from the vendor and follow their page in [`integrations/`](../../integrations/README.md)) and
  the clients that cannot use the local server (Gemini CLI, Cursor, Windsurf, ChatGPT, the
  Gemini app). Each skipped client is listed with the reason.
- **Prerequisites first.** Missing tools are listed with their official installation link,
  and nothing is installed for you: Node.js and npm (<https://nodejs.org/en/download>; Qwen Code
  needs Node.js 22 or later), uv (<https://docs.astral.sh/uv/getting-started/installation/>) or
  pipx (<https://pipx.pypa.io/stable/>), bash and curl for vendor scripts, Homebrew on macOS
  (<https://brew.sh>).
- **No blind `curl | sh`.** A vendor script is downloaded to a private temporary file; its
  source URL, final URL and SHA-256 are shown, and it runs only after you confirm (or with
  `--yes`). Compare with the vendor's page if your security policy requires it.
- **Idempotent.** An installed client is left alone and its version is shown. Run it again at
  any time.
- The final table shows, per client: version, result (`installed`, `already installed`,
  `installed, not on PATH`, `missing prerequisites`, `skipped`, `failed`, `declined`) and
  details. Exit code 0 when everything requested is installed, 4 when a prerequisite is missing,
  1 when an installation failed.

`--configure --model M` chains step 7 for the installed clients.
`local-ai clients uninstall NAME` removes a client installed with npm, uv, pipx or Homebrew; for
vendor scripts it prints the vendor's removal steps (no uninstall command exists).

## Step 7: configure the clients

```bash
local-ai clients configure opencode --model qwen3-coder --print   # review: nothing written
local-ai clients configure opencode --model qwen3-coder           # write (diff + confirmation)
```

- **Model**: one of the models `login` listed. The choice is remembered in `client.toml`, so
  `--model` can be omitted afterwards.
- **What is written** depends on the client (details in each
  [`integrations/<client>/README.md`](../../integrations/README.md)):
  a provider entry in the client's own settings file (`~/.config/opencode/opencode.json`,
  `~/.codex/config.toml`, `~/.qwen/settings.json`, `~/.config/goose/custom_providers/...`,
  `~/.config/kilo/kilo.jsonc`, `~/.continue/config.yaml`) and a **wrapper**
  `~/.local/bin/<binary>-local` (mode 0700). Aider and Claude Code get the wrapper only.
- **The token is never written into those files.** Settings refer to an environment variable
  (`LOCAL_AI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_AUTH_TOKEN`...); the wrapper reads the
  token file when you start the client, exports the variable and runs the client.
- **Backups**: existing files are merged (your other settings are kept) after you saw the
  diff and confirmed; a backup is kept under `~/.local/state/local-ai/backups/`, and
  `local-ai clients unconfigure NAME` restores the original file.
- `--scope project --project-dir DIR` writes project-level settings where the client supports
  them (OpenCode, Claude Code).

## Step 8: run a client and send a first prompt

Always start the clients through their **`-local` wrapper**: it injects the token, the
endpoint, the model and the CA variables. Running the plain binary keeps its usual (cloud)
configuration. Add `~/.local/bin` to `PATH` to type the wrapper name alone.

| Family | Start | First prompt (one-shot form) |
|---|---|---|
| OpenCode | `opencode-local` (choose the `local-ai` model with `/model`) | `opencode-local run "Summarize what this repository does"` |
| Codex CLI | `codex-local` | `codex-local exec "List the TODO comments in this project"` |
| Aider | `aider-local file.py` then type your request | `aider-local --message "Add docstrings to file.py" file.py` |
| Qwen Code | `qwen-local` | `qwen-local -p "Explain the Makefile"` |
| Goose | `goose-local session` | `goose-local run -t "Write a shell one-liner counting lines in *.py"` |
| Crush | `crush-local` (first merge the provider snippet: see its page) | `crush-local run "Explain main.go"` |
| Kilo Code | `kilo-local` | `kilo-local run "Explain the build scripts"` |
| Claude Code (**experimental**) | `claude-local` | `claude-local -p "Explain src/main.py"` |
| Continue (`cn`) | `cn` (add `apiKey` by hand: see its page) | `cn -p "Explain this function"` |
| Cline CLI | `cline` (configure the provider in its UI: see its page) | - |

Notes:

- **Claude Code is experimental** with local models: its vendor does not support non-Claude
  models behind a gateway. It needs a model with reliable tool calling and the Anthropic
  Messages API on the server.
- Agents (OpenCode, Codex, Goose, Kilo, Qwen Code, Claude Code) need a model with **tool
  calling**. Aider works with plain chat models.
- Clients may still try to reach their vendor for updates or telemetry; that traffic does not
  carry your prompts to the local server and is governed by each client's own settings.

## Step 9: test

```bash
local-ai clients test opencode                 # PASS / FAIL / SKIP
local-ai clients check-backend                 # what the server speaks (API conformance)
```

`clients test` runs the client non-interactively with the prompt
`Reply with exactly: LOCAL-AI-OK` and passes when the answer contains `LOCAL-AI-OK`. A PASS is
a **smoke test**, not a full validation of the client. Clients that cannot be scripted are
reported as SKIP with a manual checklist.

## All in one: `local-ai clients setup`

For non-experts, one guided command runs steps 5 to 9:

```bash
local-ai clients setup --server https://ai.example.org
```

1. **Sign in** (reuses a working login; asks for the token otherwise; `--fetch-ca` for an
   internal CA);
2. **choose the clients** (menu; or `--client NAME` repeated, or `--all`);
3. **install** them (official methods, confirmation for vendor scripts);
4. **choose the model** among those allowed to you (automatic when only one);
5. **configure** each client (files, wrappers, backups);
6. **smoke-test** each client (`--no-test` to skip);
7. print a summary: how to run each client (`<binary>-local`), which files were written, where
   the token and the backups are.

Non-interactive form (scripts, provisioning):

```bash
local-ai clients setup -s https://ai.example.org --token-file ~/.config/local-ai/token \
    --client opencode --client aider --model qwen3-coder --yes
```

## Day-to-day use

### Switching model

```bash
local-ai clients login                      # lists the models allowed to you (re-checks the token)
local-ai clients configure opencode --model other-model
```

Some clients also let you choose the model interactively (`/model` in OpenCode). A model not
allowed to your account is refused by the server with 403.

### Token expiry and renewal

Tokens expire (see the validity you chose). Before or after expiry:

1. create a new token on **My account** (same label plus a date, for example
   `laptop-dev cli 2027-03`);
2. `local-ai clients login` and paste it (the server, CA and model are kept);
3. revoke the old token on **My account**.

The generated client files do not change: they reference the token file, not the token.

### Revoking a lost or leaked token

Open **My account** and click **Revoke** on the token (or **Revoke all my tokens**). It stops
working at once. Then `local-ai clients logout` on the machines that used it. If you cannot
sign in any more, ask your administrator to revoke it (`/admin/credentials`).
`local-ai clients logout` alone only deletes the local copy: **the token stays valid on the
server until it expires or is revoked**.

### Several workstations

Create **one token per workstation** (labels such as `laptop`, `desktop`, `ci-runner`) and run
`local-ai clients login` on each. Never copy `~/.config/local-ai/token` from one machine to
another.

### Scripts and CI

- Store the token in the CI secret store; write it to a file with mode 0600 at job start, or
  pass it on standard input; never put it on a command line.
- `local-ai clients login -s https://ai.example.org --token-stdin < "$TOKEN_FILE"`, then use
  the wrappers or `eval "$(local-ai clients env aider)"` (the exported value is
  `$(cat FILE)`, never the token itself).
- Without the `local-ai` tool, any OpenAI-compatible client works with
  `OPENAI_BASE_URL=https://ai.example.org:8443/v1` and the token as API key:

  ```bash
  curl -sS https://ai.example.org:8443/v1/models \
       -H "Authorization: Bearer $(cat "$TOKEN_FILE")" --cacert ca.pem
  ```

- `--json` on any command gives a machine-readable result; exit codes are documented in
  [`docs/clients/README.md`](../clients/README.md).
- Use a dedicated token with a short validity for CI, and revoke it when the pipeline is
  retired.

### Proxies

The `local-ai` tool honors `HTTPS_PROXY` / `HTTP_PROXY` / `NO_PROXY`. On a LAN, the local AI
server is usually reached directly: add it to `NO_PROXY`
(`export NO_PROXY="$NO_PROXY,ai.example.org"`). Each client has its own proxy handling (see its
vendor documentation); a corporate TLS-inspecting proxy also requires its CA, like an internal
server CA.

## Troubleshooting

| Symptom | Cause | What to do |
|---|---|---|
| `401` "unknown, expired or revoked" at `login`, `status` or in a client | the token expired, was revoked, or was mistyped | create a new token on **My account**, `local-ai clients login` |
| `403` "account disabled, or no model allowed" | your account is disabled, or no model is allowed for you | ask your administrator |
| `403` "may not use model 'X'" in a client | the model configured is not allowed for you | `local-ai clients login` (lists your models), then `configure NAME --model <allowed>` |
| `404` "model 'X' is not served here" | the model was removed or renamed on the server | same as above |
| `429` "rate limit exceeded" / "too many concurrent streams" | your token's request or stream limit | wait the `Retry-After` seconds shown; ask your administrator if the limit is too low |
| `TLS verification failed ... self-signed certificate` / `CERTIFICATE_VERIFY_FAILED` | the server uses a private CA you do not trust yet | `local-ai clients login --fetch-ca` (check the fingerprint) or `--ca-file` |
| `Hostname mismatch` / "not valid for" | you used an address the certificate does not cover (IP instead of name, or the reverse) | use exactly the address shown on **My account** |
| TLS error after it worked before | the server CA was rotated | `local-ai clients login --fetch-ca` again, check the new fingerprint with your administrator |
| `cannot connect` / timeout at `login` | wrong host or port, VPN off, firewall, proxy | check the address and port (8443 by default), `NO_PROXY`, your VPN |
| a client times out on long answers | large model, long context, busy server | raise the client's timeout (see its documentation); use a smaller model; `clients test --timeout 600` |
| the agent answers but never edits files / "tool calling not supported" | the model does not support tool calling (or the runtime has it off) | choose a model with tool calling; Aider works without it |
| `installed, not on PATH` | the install directory is not on `PATH` | add the directory shown (often `~/.local/bin`) to `PATH`, open a new terminal |
| `missing prerequisites` | Node.js too old, no uv/pipx, no curl | install the tool from the link shown, rerun `local-ai clients install` |
| `refusing to overwrite ...` during `configure` | the file was not created by local-ai or was edited since | review it; `--force` replaces it (a backup is kept) |
| the plain client still talks to the cloud | started without the wrapper | start `<binary>-local`, or `eval "$(local-ai clients env NAME)"` |

### TLS errors per runtime

Clients use different TLS stacks; each reads its own variable to trust a private CA. The
wrappers set them for you from `login`; if you start a client another way, set them yourself:

| Runtime | Clients | Variable | Value | Status |
|---|---|---|---|---|
| Node.js / Bun | OpenCode, Claude Code, Qwen Code, Kilo, Cline, Continue (`cn`) | `NODE_EXTRA_CA_CERTS` (adds to the bundled roots) | `~/.config/local-ai/ca.pem` | documented by OpenCode (`opencode.ai/docs/network`) and Claude Code (`code.claude.com/docs/en/network-config`); for the others it is the Node.js runtime behavior, **unverified** per client |
| Python | Aider (and `local-ai` itself) | `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE` (replace the roots) | `~/.config/local-ai/ca-bundle.pem` | **unverified** for Aider (runtime behavior) |
| Go | Crush | `SSL_CERT_FILE` (Linux; macOS uses the keychain) | `~/.config/local-ai/ca-bundle.pem` | **unverified** for Crush (Go standard library behavior) |
| Rust | Codex CLI, Goose | `SSL_CERT_FILE` | `~/.config/local-ai/ca-bundle.pem` | **unverified** (depends on the TLS library each client uses) |

If a client still fails, add the CA to your system trust store (Debian/Ubuntu:
`sudo cp ca.pem /usr/local/share/ca-certificates/local-ai.crt && sudo update-ca-certificates`;
Fedora/RHEL: `/etc/pki/ca-trust/source/anchors/` + `sudo update-ca-trust`; macOS: Keychain
Access, System keychain, "Always Trust"). This needs administrator rights on your workstation
and is outside `local-ai`.

## Security rules

1. **Your token is you.** Anyone holding it uses the models in your name, and the usage is
   counted for you.
2. **Never paste the token** into a chat (including the AI chat), a ticket, an e-mail, a
   screenshot or a repository. Never put it on a command line (`--token-file`, `--token-stdin`
   or the hidden prompt exist for that).
3. **File mode 0600**: `local-ai` creates `~/.config/local-ai/token` that way; keep any other
   token file the same (`chmod 600 FILE`). `login` warns about a file readable by others.
4. **One token per machine**, with a label naming it, and the shortest useful validity.
5. **Revoke on loss** (laptop lost or stolen, token pasted by mistake, colleague left): My
   account, **Revoke**; then `local-ai clients logout` where it was used.
6. **Check the CA fingerprint** through a channel you trust before answering `yes`.
7. Generated client files contain no secret and can be shared; the token file must not.

## Command reference

| Command | Purpose |
|---|---|
| `local-ai clients login [--server URL] [--token-file F \| --token-stdin] [--fetch-ca [--ca-fingerprint FP] [--chat-url URL] \| --ca-file F] [--no-verify]` | store server, token and CA; verify with `GET /v1/models` |
| `local-ai clients status` | show the profile, re-check the token, list your models |
| `local-ai clients logout [--forget]` | delete the stored token (`--forget`: also client.toml and CA files) |
| `local-ai clients install [NAME ...] [--all] [--dry-run] [--yes] [--configure --model M]` | install CLI clients (official methods, your user) |
| `local-ai clients uninstall NAME` | uninstall (npm, uv, pipx, Homebrew routes) |
| `local-ai clients configure NAME [--model M] [--print] [--scope project]` | write the client settings and wrapper |
| `local-ai clients env NAME` | print `export` lines (token as `$(cat FILE)`) |
| `local-ai clients test NAME` | smoke test |
| `local-ai clients unconfigure NAME` | restore backups, remove generated files |
| `local-ai clients setup [...]` | guided login, install, configure, test |
| `local-ai clients list` | known clients, installed or not, support level |
| `local-ai clients check-backend` | which APIs the server speaks (conformance probe) |

Global options go **before** `clients`: `local-ai --json clients status`,
`local-ai --dry-run clients configure ...`. `install`, `uninstall` and `setup` also accept
`--dry-run` / `--yes` after the command name.
