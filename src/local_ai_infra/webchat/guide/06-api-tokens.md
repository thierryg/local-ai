<!-- if tokens -->
# Use your account from a CLI client

A **personal API token** lets a command-line or IDE client (OpenCode, Aider, Codex, Continue,
Zed...) use the models allowed to your account, through the server's OpenAI-compatible API.

1. Open [My account](/_auth/account), section **Personal API tokens**.
2. Give the token a label (for example `laptop opencode`) and a validity (the shortest
   useful one), confirm with your password and create it.
3. **Copy the token now**: it is shown once. The page also shows the API endpoint
   (`https://<server>:8443/v1`) and a ready-to-use setup:

```sh
mkdir -p ~/.config/local-ai
install -m 0600 /dev/null ~/.config/local-ai/token   # then paste the token in this file
export LOCAL_AI_API_KEY="$(cat ~/.config/local-ai/token)"
local-ai clients check-backend --url https://<server>:8443
local-ai clients configure opencode --model <model>
```

The token acts **as you**: keep it secret, never commit it. **Revoke** it when you stop
using it or if it may have leaked ("Revoke all my tokens" in one click). Tokens expire on
their own and stop working at once when your account is disabled.

If the server uses a private certificate authority, ask your administrator for its root
certificate and add it to your system trust store (or pass `--ca-file`).
<!-- endif -->
