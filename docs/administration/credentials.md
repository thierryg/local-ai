# Credentials inventory

| | |
|---|---|
| Scope | Every password, token, key and secret local-ai stores; the console page `/admin/credentials` |
| Audience | Administrators, auditors |
| Ground truth | `src/local_ai_infra/webadmin/credentials_view.py`, `webadmin/stores.py`, `webchat/gateway.py`, `webchat/personal_tokens.py` |

The **Credentials** page (`/admin/credentials`, JSON `GET /admin/api/credentials`) lists
every credential with its state (set or not, mode, owner, last change). It never shows a
secret value, a hash or a digest: write-only fields replace a value, and newly generated
secrets (tokens, temporary passwords) are shown once at creation. Every action requires an
admin session and CSRF token (or an `admin`-scope API token and `"confirm": true`) and is
audited (`admin.*`, `secret.replace`, `secret.clear`, `credential.rotate`), without values.

## Inventory

| Credential | Path | Mode / owner | Used by | Rotation | Impact of rotation |
|---|---|---|---|---|---|
| Console administrators | `/etc/local-ai/web/admins.json` (Argon2id) | 0600 local-ai | `local-ai-web` | Credentials page (create, password, delete; the last admin cannot be deleted), `local-ai web set-password` | The changed admin's sessions end |
| Console admin 2FA | `/etc/local-ai/web/admins-mfa.json` | 0600 local-ai | `local-ai-web` | Each admin in Settings; another admin resets a lost device | See [admin-2fa.md](admin-2fa.md) |
| Console session key | `/etc/local-ai/web/session.key` | 0600 local-ai | `local-ai-web` | Status only: delete as root, `local-ai web setup`, restart | Every admin is signed out |
| Chat users | `/etc/local-ai/chat/users.json` (Argon2id) | 0640 local-ai | chat, API front | [Chat users](chat-users.md) | Per user |
| Chat links / 2FA | `/etc/local-ai/chat/links.json`, `mfa.json` | 0600 local-ai | chat | Reset link, reset 2FA | Per user |
| Chat session key | `/etc/local-ai/chat/session.key` | 0600 local-ai | `local-ai-chat` | Delete, restart the chat | Every chat user is signed out |
| Client API tokens | `/etc/local-ai/tokens/api-tokens.json` (SHA-256) | 0640 local-ai | API front | "Tokens & clients": create a new one, revoke the old one | The client must be reconfigured |
| Personal API tokens | same file, client `user:<name>/<label>` | same | API front | User or admin revokes; expire after ≤ `chat.personal_token_max_days` | The user's scripts |
| Chat gateway token (built-in chat) | `/etc/local-ai/tokens/chat-gateway.token` + digest in `api-tokens.json` | 0600 local-ai | `local-ai-chat` → API front | **Rotate** (job): new token, old one revoked, chat units restarted | Chat unavailable a few seconds |
| Chat gateway tokens of Open WebUI / LibreChat | `/etc/local-ai/tokens/chat-gateway-openwebui.token`, `chat-gateway-librechat.token` | 0600 local-ai | the front end (copied into its env file) → API front | Status only: as root, delete the token file, then `local-ai chat setup` (new token, old one revoked, env file rewritten, front end restarted) | Front end unavailable a few seconds |
| Installer bootstrap token | `/etc/local-ai/tokens/api.token` | 0600 root | API front (label `bootstrap`) **and** runtimes (their API key) | **Rotate** (job): new value, `local-ai-api` and active runtimes restarted | Clients using it must be updated; in-flight requests are cut |
| Open WebUI `WEBUI_SECRET_KEY` | `/etc/local-ai/chat/openwebui/secrets/webui-secret-key` | 0600 | Open WebUI | Status only (see below) | Every Open WebUI session ends |
| Open WebUI service admin password | `/etc/local-ai/chat/openwebui/secrets/admin-password` | 0600 | Open WebUI user sync from the console | Status only | None for chat users |
| LibreChat `JWT_SECRET`, `JWT_REFRESH_SECRET` | `/etc/local-ai/chat/librechat/secrets/jwt-secret`, `jwt-refresh-secret` | 0600 | LibreChat | Status only | Every LibreChat session ends |
| LibreChat `CREDS_KEY`, `CREDS_IV` | `/etc/local-ai/chat/librechat/secrets/creds-key`, `creds-iv` | 0600 | LibreChat | Status only | Stored user credentials encrypted with them become unreadable |
| LibreChat MongoDB password | `/etc/local-ai/chat/librechat/secrets/mongodb-password` | 0600 | LibreChat and its MongoDB | Status only; prefer reinstalling the front end (the MongoDB user must change too) | LibreChat restarts |
| OIDC client and session secrets (LibreChat) | `/etc/local-ai/chat/librechat/secrets/openid-client-secret`, `openid-session-secret` | 0600 | LibreChat, the chat's OIDC provider | Status only | Users sign in again |
| OIDC signing key | `/etc/local-ai/chat/oidc/signing-key.pem` | 0600 | the chat's OIDC provider | Status only | Users of OIDC front ends sign in again |
| Chat SSO client secret | `sso.client_secret_file` (default `/etc/local-ai/secrets/chat-sso-client-secret`) | 0600 local-ai | `local-ai-chat` (code exchange with the IdP) | Replace / clear (write-only) here, on **Identity provider (SSO)**, or `local-ai chat sso set --client-secret-file`; Ansible: from Vault | Next SSO sign-in uses it (read at each use) |
| Chat SSO sync secret | `sso.sync.client_secret_file` (default `/etc/local-ai/secrets/chat-sso-sync-secret`) | 0600 local-ai | `local-ai-chat` pull sync (IdP admin API) | Same, `--sync-secret-file` | Next sync run |
| Hugging Face token | `/etc/local-ai/tokens/hf_token` | 0600 | `local-ai models install` | Replace / clear (write-only) | Gated downloads |
| NVD API key | `security.yaml` `nvd.api_key_file` (default `/etc/local-ai/security/nvd-api-key`) | 0600 | `local-ai security scan` | Replace / clear | Scan speed |
| GitHub token | `security.yaml` `ghsa.token_file` (default `/etc/local-ai/security/github-token`) | 0600 | `local-ai security scan` | Replace / clear | Advisory rate limit |
| SMTP password | `/etc/local-ai/secrets/smtp.password` | 0600 local-ai | console (e-mails) | `/admin/smtp` or Credentials (write-only) | Next e-mail |
| Grafana admin password | `/etc/local-ai/tokens/grafana-admin` | 0600 | Grafana | Status only (change it in Grafana) | — |
| TLS private keys | `/etc/local-ai/tls/` | 0600 | Caddy | [Certificates](web-console.md) page | Clients must trust the new certificate |

Environment variables (`HF_TOKEN`, `NVD_API_KEY`, `GITHUB_TOKEN`) override the files for
CLI commands and are never stored.

Front-end secrets appear in a "Chat front-end secrets" section only when the front end is
installed. The front-end modules expose no rotation function, so the console does not offer
one. To rotate a front-end secret, run as root: delete the file, run `local-ai chat setup`
(it generates a missing secret and rewrites the env file), and restart the front end unit.

## Rules

* Replacing a secret keeps the file's mode and owner; values must be one line of at most
  4096 characters. "Clear" deletes the file (confirmation page).
* Rotation of service tokens runs as a background job (`/admin/jobs`); the new value is never
  shown, logged or put in the job output.
* Personal and chat-gateway tokens cannot be created from "Tokens & clients": they are
  managed by local-ai itself (`TokenStore` refuses them).
* Orphan personal tokens (owner deleted outside local-ai) are listed separately so they can
  be revoked.

## Permissions caveat

The console runs as `local-ai`. `local-ai install` creates `/etc/local-ai/secrets` and
`/etc/local-ai/security` as 0750 `local-ai:local-ai` (an existing directory with another mode
is upgraded, journaled); the Ansible role `config` does the same. Each secret file in them is
0600. `local-ai backup restore` writes them back 0600 and owned by `local-ai`. Writing a
secret in a directory the console does not own fails with an explicit error and a hint to
write the file as root instead.
Rotating the bootstrap token needs `systemctl restart` through the
console's polkit rule (`local-ai-*.service`).
