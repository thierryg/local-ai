<!-- if tokens -->
# Install and connect CLI clients

The `local-ai` tool sets up command-line AI clients (OpenCode, Codex CLI, Aider, Qwen Code,
Goose, Crush, Kilo Code, Cline, Continue; Claude Code experimentally) on your own computer
in a few commands. It needs no administrator rights: everything goes into your home
directory.

**1. Create a personal API token** on [My account](/_auth/account): one token per computer,
with a short validity. Copy it: it is shown once.

**2. Install the tool** (Linux or macOS; on Windows, use WSL2). Your administrator tells you
which package source to use if it is not published.

```sh
uv tool install local-ai-infra        # or: pipx install local-ai-infra
```

**3. Sign in** from a terminal and paste the token when asked (the input is hidden). The tool
then lists the models your account may use.

```sh
local-ai clients login --server https://<server>
```

If the server uses a private certificate authority, add `--fetch-ca`: the tool shows the
authority's SHA-256 fingerprint. Type `yes` only if it matches the one your administrator
gave you (or the one on My account, when your browser already trusts this site).

**4. Install the clients** for your user only, with each vendor's official method. Missing
tools (Node.js, uv, curl...) are listed with their official download page. Vendor install
scripts run only after you confirm.

```sh
local-ai clients install --all --dry-run    # preview
local-ai clients install --all             # or: local-ai clients install opencode aider
```

**5. Configure** a client with a model allowed to you, then **test** it.

```sh
local-ai clients configure opencode --model <model>
local-ai clients test opencode
```

**6. Run** it through its wrapper, which reads your token at start-up: `opencode-local`,
`codex-local`, `aider-local`, `qwen-local`, `goose-local`...

Steps 3 to 5 in one guided command: `local-ai clients setup --server https://<server>`.

**Good practice.** Never paste the token in a chat, a ticket or a repository, and never type
it on a command line. When it expires, create a new one and run `local-ai clients login`
again. If a computer is lost, **revoke** its token on My account: `local-ai clients logout`
only deletes the local copy.

**Common errors.** *401*: the token expired or was revoked (create a new one). *403*: the
model is not allowed for your account, or the account is disabled. *429*: too many requests,
wait a moment. *Certificate (TLS) error*: run `local-ai clients login --fetch-ca`.

Your administrator has the complete guide (`docs/users/cli-quickstart.md` in the local-ai
documentation): every client, troubleshooting, scripts and CI.
<!-- endif -->
