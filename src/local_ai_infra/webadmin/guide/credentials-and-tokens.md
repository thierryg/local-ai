# Credentials and tokens

**Credentials** (`/admin/credentials`) lists every credential local-ai stores or reads,
with its storage path and the available actions. Secret values are never displayed back:
a new token is shown once at creation, file-based secrets are write-only.

| Credential | Where | Actions |
|---|---|---|
| Console administrators | `/etc/local-ai/web/admins.json` (Argon2id) | create, change password, reset second factor, delete (never the last one) |
| Chat users | `/etc/local-ai/chat/users.json` | see [Chat users and groups](/admin/guide/chat-users-and-groups) |
| Personal API tokens | `/etc/local-ai/tokens/api-tokens.json` (SHA-256 digests) | create for a user, revoke, revoke all |
| Client API tokens | same file | create, revoke |
| Chat gateway token | `/etc/local-ai/tokens/chat-gateway.token` | rotate (restarts the chat service) |
| Bootstrap token | `/etc/local-ai/tokens/api.token` | rotate (restarts the API front and runtimes) |
| Hugging Face token, NVD API key, GitHub token, SMTP password | files under `/etc/local-ai/` | replace, clear |
| TLS private keys | never shown | see **Certificates** |

## Personal API tokens

A chat user can hold personal tokens for command-line and IDE clients. Each token expires
(`chat.personal_token_max_days`, 90 days by default) and a user holds at most
`chat.personal_token_max_per_user` active tokens. The API front checks on every request
that the owner still exists and is enabled, and applies the owner's allowed models. Usage
appears as `chat:<username>`.

## Client API tokens

For shared tools and automation. Prefer one token per client and per workstation, so one
can be revoked without disturbing the others. Admin-scope tokens authorize the
`/admin/api` automation API.

## Rotation

Rotate a secret when a person with access leaves, when it may have leaked, and
periodically. Rotating a service token runs as a job: follow it on **Jobs**.

Long form: `docs/administration/credentials.md`.
