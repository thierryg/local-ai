# Web chat ("prompt web")

The web chat gives end users a browser chat with the models served by local-ai, behind a
login. It is a separate site from the operator console: its own port, its own accounts
(chat users, not console administrators), its own session cookie.

```
browser ──HTTPS :443 (chat.public_port)──> Caddy (local-ai-caddy.service, TLS)
   builtin:     everything ─────────────> 127.0.0.1:8091 local-ai-chat.service (login + UI)
   openwebui /  /_auth/* ───────────────> 127.0.0.1:8091 local-ai-chat.service (login, account)
   librechat:   anything else ── forward_auth /_auth/verify ──> 127.0.0.1:8092 front end
local-ai-chat.service ──gateway token + X-Local-AI-User──> API front (127.0.0.1, /v1/*)
```

The design (requirements, decisions, sequences) is in
[architecture/web-chat.md](../architecture/web-chat.md). This page is the user and operator
guide.

## For users

The same guide is served by the chat itself at **`/_auth/guide`** (Help link in the header and
on the login page), adapted to the server's front end and options.

### First login and invitations

Your administrator either gives you a user name and a temporary password, or sends an
**invitation link** by e-mail (`https://<server>/_auth/link/<secret>`). The link opens a
"Welcome" page where you choose your password; it works **once** and expires after
`chat.link_ttl_hours` (48 h by default). A **password-reset** link works the same way.
Expired, used or mistyped links all show the same "This link is invalid or has expired"
page: ask your administrator for a new one.

Log in with your **user name or your e-mail address**. With a temporary password you are
sent to the password page first; nothing else works until you have chosen your own password
(at least 12 characters, not your user name).

### Sign in with SSO

When the administrator has configured single sign-on, the login page shows **Sign in with
<organization>**: you sign in at your organization's identity provider and come back signed
in. Your account is created at the first sign-in. You then have no chat password (change it
at your organization); your name, e-mail and groups come from the identity provider. **Log
out** can also end your session at the identity provider. See
[sso.md](sso.md) for the operator side.

### Changing your password

Use **Change password** in the header (or open `/_auth/password` directly, also with Open
WebUI and LibreChat). The current password is required. Changing it **logs out your other
sessions** (other browsers, other devices); the current one stays logged in.

### Two-factor authentication (2FA)

When the server allows it (`chat.mfa: optional`, the default), you can turn on a second
factor in **My account**: scan the QR code (or type the secret) in an authenticator app
(any TOTP app: FreeOTP, Aegis, Google Authenticator, 1Password...), then type the 6-digit
code. You then get **10 recovery codes, shown once**: keep them somewhere safe; each one
replaces a code from the app once.

When 2FA is required (by the server policy `chat.mfa: required`, by your account or by one of
your groups), you are asked to enroll at your next login, right after the password.

At each login, after the password, the chat asks for the 6-digit code (or a recovery code).
Until it is given, the session does **not** count as logged in: neither the chat nor the
front end behind it is reachable.

In **My account** you can regenerate recovery codes (the old ones stop working) and, when 2FA
is not required for you, disable it (password and a current code needed). Lost your phone
and your recovery codes? Ask the administrator to reset your 2FA
(`local-ai chat users reset-mfa <user>`).

### Chatting (built-in UI)

* Pick a model (the list is the models your account may use), type, **Send**; the answer
  streams in as the model writes it. **Stop** keeps the part already written (marked
  "stopped").
* Answers are shown as plain formatted text: code blocks, lists, headings, bold, inline code.
  HTML and links written by the model are shown as text, never executed or made clickable.
  Every code block and answer has a **Copy** button.
* The chat fills the whole window like a small desktop OS: top bar (logo, account links on
  wide screens, **notification bell**), the conversation area, and a **status bar** at the
  bottom (connection state, the model chosen with its health dot, language code, theme, clock,
  user name, full screen button). On screens up to 768 px wide the conversation list becomes
  a drawer opened by the menu button at the top left, and the account links move into the
  notification panel.
* The bell (or the language, theme or user item of the status bar) opens the
  **notification panel**, which slides down from the top: quick settings (theme **System**,
  **Light**, **Dark**, full screen, language, account links, **Log out**), then the
  notifications of your account: a second factor that is not enabled yet, a model service
  that does not answer. A new notice also shows as a toast at the top. Without script the
  bell is a link to **`/_auth/notifications`** with the same content.
* Least privilege: the chat status bar and notifications show only what concerns the
  account (the models it may use and whether the model service answers), never host
  numbers (CPU, memory, GPU) or administrator alerts. They come from `GET /_auth/shell`
  (session required, read-only; the model list is reused for 30 s per user), fetched every
  20 s while the tab is visible.
* The theme follows your system by default; the choice is saved in your account (and in a
  `theme` cookie for the login page). On the login page the language and theme forms stay
  in the top bar, and the status bar shows only the connection state and the clock.
* Every page shows the local-ai logo at the top left; the login card and the empty chat show
  the logo, the name and the tagline "Local AI, made simple." (translated), followed by the
  line "Sovereign AI: your data, models and conversations stay on your own servers."; the
  header shows a **Sovereign AI** badge next to the logo (hidden on narrow screens). The chat shares
  its look (Pico.css with the `lai-theme.css` identity, logo files in `webchat/static/`) with
  the administration console, see [Web console: look and theme](web-console.md#look-and-theme).

### Previous conversations (built-in UI)

The side bar lists your conversations, **newest first, grouped by day**. Each one shows when
it started and when it was last used, in your browser's local time (hover for UTC). A new
conversation is titled with its start time until you **rename** it. The search box finds
conversations by title or by message text. Opening a conversation shows its full history and
you can continue it: the model receives the earlier messages (up to about 120,000 characters
of recent context).

**Export** gives Markdown or JSON; **Delete** removes one conversation; **Delete all history**
(with confirmation) removes all of yours. Deletion is immediate and final.

### My account

`/_auth/account` (all front ends) shows your name and e-mail, 2FA, personal API tokens and
your **last 20 logins** (time, IP address, browser, whether 2FA was used, result). A login you
do not recognize: change your password and tell your administrator.

### Language

Every page has a language selector in its header (also on the login page, the invitation
link page and the guide). Signed in, your choice is saved in your account and also sets the
language of the e-mails you receive (invitation, password reset, notices); "My account"
lets you go back to **Automatic** (your browser's language, then the server default).
Before you sign in, the choice is kept in a `lang` cookie. The user guide is shown in your
language when it is translated; a page that is not shows in English with a notice.
Languages: English, Français, Español, Português, Italiano, Nederlands, Deutsch,
繁體中文, Русский, 日本語, 한국어, Bahasa Indonesia (translations not yet reviewed by native
speakers). Details: [i18n.md](i18n.md).

### Use your account from a CLI client

When `chat.personal_tokens` is on (default), **My account → Personal API tokens** creates a
token for coding assistants and other OpenAI-compatible clients (opencode, Codex CLI, Claude
Code through the API front, Continue, Aider...):

1. Give a label (for example `laptop opencode`) and a validity (at most
   `chat.personal_token_max_days`, 90 days by default; every token expires). Your password is
   asked again.
2. The secret is shown **once**, with a Copy button and a setup block:

   ```sh
   export LOCAL_AI_API_KEY='lai_...'                 # or save it in a 0600 file
   # endpoint: https://<server>:<server.api_port>/v1
   local-ai clients configure opencode --model <model>   # on a machine with local-ai
   ```

   With the internal CA (`web.tls_mode: internal`), the client machine must trust the
   server's CA certificate first (see [clients/README.md](../clients/README.md)).
3. The token acts **as you**: the same model restrictions, and its requests are counted for
   you. It stops working when it expires, when you revoke it, or when your account is
   disabled or deleted. Revoke a token you no longer use (or all of them) on the same page.

At most `chat.personal_token_max_per_user` active tokens (5 by default).

The complete end-user workflow (installing the `local-ai` tool on a workstation,
`local-ai clients login` with the CA fingerprint check, `local-ai clients install --all`,
`configure`, first prompts, token renewal, troubleshooting) is in
[`docs/users/cli-quickstart.md`](../users/cli-quickstart.md); the in-app guide chapter is
`webchat/guide/09-cli-clients.md`. For the internal CA, the chat service can publish the CA
certificate at `/_auth/ca.pem` and a setup summary at `/_auth/client-setup.json`
(`webchat/client_setup.py`): give users the CA SHA-256 fingerprint through a separate
channel (invitation e-mail, ticket) so they can check it at `login --fetch-ca`.

### Privacy and retention

* Conversations are stored on the server (SQLite) only with the built-in UI and when
  `chat.history` is on; each user only ever sees their own. They are deleted after
  `chat.history_retention_days` (90 by default; 0 keeps them), and the login history with
  them.
* With `chat.history: false` nothing is stored: the conversation lives in your browser tab
  and is lost when you close it (the earlier turns are sent back with each question).
* Open WebUI and LibreChat keep their own history in their own data directory.
* Administrators can see account data, the audit log and usage counters, not your
  conversations through the console; they are root on the server, so they could read the
  database file.

## For operators

### Installation and front ends

`local-ai install` installs the chat after the web console (it reuses the console's Caddy,
TLS names and TLS mode) and before the firewall. Afterwards:

```sh
sudo local-ai chat setup                          # enable, default front end (builtin)
sudo local-ai chat setup --frontend openwebui     # switch front end (old one removed, data kept)
sudo local-ai chat setup --port 8443 --dry-run    # show the plan only
local-ai chat status [--json]
sudo local-ai chat uninstall [--keep-data]
```

`setup` updates `config.yaml` (`chat.enabled`, `chat.frontend`, `chat.public_port`), shows
the plan, asks for confirmation and applies it in one transaction (rolled back on failure),
then checks: unit active, health endpoint, `/_auth/verify` answering 401 without a session,
the UI redirecting to the login page, and the front end's own checks.

What is installed:

| Item | Path | Notes |
|---|---|---|
| Unit | `/etc/systemd/system/local-ai-chat.service` | `User=local-ai`, loopback `chat.internal_port` (8091) |
| Caddy site | `/etc/local-ai/caddy/conf.d/chat.caddy` | reloaded with `local-ai-caddy.service` |
| Session key | `/etc/local-ai/chat/session.key` | 0600 `local-ai`; HMAC key of the chat cookies only |
| Gateway token | `/etc/local-ai/tokens/<client>.token` | one API front client per front end: `chat-gateway` (built-in, `X-Local-AI-User`, passed with `LoadCredential`), `chat-gateway-openwebui` (`X-OpenWebUI-User-Email`), `chat-gateway-librechat` (`X-Local-AI-User`); switching front ends revokes the previous one; `chat status` shows the active client |
| Accounts | `/etc/local-ai/chat/users.json`, `mfa.json` | shared with the console's `/admin/chat-users` |
| History | `/var/lib/local-ai/chat/history.db` (+ `-wal`, `-shm`) | 0600, SQLite WAL |
| Audit | `/var/log/local-ai/chat-audit.log` | JSON lines, actor `chat:<user>` |
| Marker | `/var/lib/local-ai/chat/deployed.json` | deployed front end and settings fingerprint |

Order of a first install: unit, Caddy site and Caddy reload, **then** the front end
(LibreChat trusts Caddy's internal CA and discovers the OpenID Connect provider through the
public chat URL, so both must exist before its container starts).

The service always runs **one uvicorn worker** (not configurable): sessions, lockouts,
stream counters and the OpenID Connect authorization codes of LibreChat live in its memory;
a restart logs everybody out.

With **LibreChat**, the chat service is also its OpenID Connect provider
(`/_auth/oidc/*`, registered only in that mode): a code is issued only for a complete
session (password changed, second factor passed or enrolled when required).

**Sign-out URL for third-party UIs:** `GET /_auth/logout` shows a confirmation page whose
form posts (with CSRF) to `/_auth/logout`; use it as the logout target of Open WebUI or
LibreChat.

`uninstall` removes the unit, the site, the gateway token and the front end; it keeps the
accounts. Without `--keep-data` it also deletes the history database and the session key.

### Accounts

Accounts are managed in the console (`/admin/chat-users`) or with
`local-ai chat users ...`: `list`, `add`, `show`, `passwd`, `invite`, `send-reset`,
`reset-mfa`, `disable`, `enable`, `set-models`, `set-groups`, `update`, `delete`, `tokens`,
`token-create`, `token-revoke`. Disabling, deleting, resetting the password or the 2FA of a
user ends their sessions at their next request (the session carries a stamp of the
account).

**Single sign-on** (OpenID Connect, Keycloak reference) is optional and off by default:
console page **Identity provider (SSO)**, `local-ai chat sso ...`, settings in
`/etc/local-ai/chat/sso.yaml` (over `chat.sso`). Local accounts keep working unless local
login is turned off, and break-glass accounts always do. Full guide: [sso.md](sso.md).

### Settings (`chat:` in `config.yaml`)

| Setting | Default | Effect |
|---|---|---|
| `frontend` | `builtin` | `builtin`, `openwebui` or `librechat` |
| `public_port` | 443 | HTTPS port of the chat site |
| `internal_port` / `frontend_port` | 8091 / 8092 | loopback ports (chat service / container) |
| `session_idle_minutes` / `session_absolute_hours` | 60 / 12 | session timeouts |
| `login_max_failures`, `lockout_base_seconds`, `lockout_max_seconds` | 5, 30, 900 | lockout per account and per IP, doubling |
| `history`, `history_retention_days` | true, 90 | server-side history (built-in) and its retention |
| `mfa` | `optional` | `off`, `optional`, `required` |
| `link_ttl_hours` | 48 | invitation and reset links |
| `personal_tokens`, `personal_token_max_per_user`, `personal_token_max_days` | true, 5, 90 | personal API tokens |
| `default_models` | `[]` | models of new users (empty: all) |
| `default_language` | `en` | language of users without a preference whose browser asks for no available language, and of e-mails to them ([i18n.md](i18n.md)); IaC: `localai_chat_default_language` |
| `sso` | disabled | single sign-on, see [sso.md](sso.md); overridden by `/etc/local-ai/chat/sso.yaml`, re-read without restart |

Restart with `sudo local-ai chat setup` after a change (the unit restarts only when the
settings fingerprint changed).

### Security notes

* **Cookie** `__Host-lai_chat`: `Secure`, `HttpOnly`, `Path=/`, no `Domain`,
  **`SameSite=Strict`**. Strict is possible because every redirect of the login flow
  (forward_auth → `/_auth/login` → back) stays on the same origin; its cost is that following
  a link to the chat from another site shows the login page once. It blocks cross-site
  requests carrying the session (CSRF defense in depth; forms also carry a CSRF token).
* With SSO, the pre-login cookie `__Host-lai_sso` (`SameSite=Lax`, `HttpOnly`, `Secure`,
  short-lived) only binds the sign-in to the browser; the session cookie stays Strict. ID
  tokens, codes and secrets never reach a cookie, a page, a log or the audit.
* Sessions are rotated at login, after the second factor and after a password change; they
  end on idle and absolute timeouts and with the account (disabled, deleted, password or 2FA
  reset).
* `/_auth/verify` answers **200 with `X-Local-AI-User`, `X-Local-AI-Email` (the real e-mail),
  `X-Local-AI-Name`** only for a complete session (password changed, second factor passed or
  enrolled when required). Otherwise 302 to the login page for a browser navigation, 401 for
  API and XHR calls.
* Caddy removes client-supplied identity headers (`X-Local-AI-*`, `Remote-User`,
  `X-Forwarded-User`, `X-Auth-Request-*`...) before anything else, and removes the console
  and chat cookies before proxying to Open WebUI or LibreChat.
* Pages are `no-store`, framed by nobody, under a CSP without inline scripts; unknown `Host`
  headers are refused. Invitation and reset pages also send `Referrer-Policy: no-referrer`;
  their secret is never logged (the service has no access log, errors are redacted).
* The service calls the API front with the **chat gateway token** and the user name in
  `X-Local-AI-User`; the API front applies the user's model list and records usage per user.
  The browser never sees that token.
* Limits (built-in): 32,000 characters per message, 200,000 per stored answer, 400 messages
  per conversation, 1,000 conversations per user, 2 simultaneous answers per user, 2 MiB per
  request.

### `ReadWritePaths` of the unit

`local-ai-chat.service` runs with `ProtectSystem=strict`. It writes to
`/etc/local-ai/chat` (accounts, 2FA, session key, `sso.yaml` is read only), `/etc/local-ai/tokens` (personal tokens),
`/var/lib/local-ai` (history, and the transaction journal used by every account change),
`/var/backups/local-ai` (pre-change backups) and `/var/log/local-ai` (audit). Remove
`/etc/local-ai/tokens` if you set `personal_tokens: false`.

### Troubleshooting

| Symptom | Check |
|---|---|
| "Models unavailable" | `systemctl status local-ai-api-front`, `local-ai chat status` (gateway token), `journalctl -u local-ai-chat` |
| Login loops back to the login page | browser blocking cookies; the URL must be `https://` with the configured name; clock skew |
| 502 from Caddy | `systemctl status local-ai-chat`; `curl -s http://127.0.0.1:8091/_auth/healthz` |
| Third-party UI shows 401 | the session expired or 2FA is pending: reload the page to log in |
| "This link is invalid or has expired" | create a new link: `local-ai chat users invite|send-reset <user>` |
| Locked out | wait (`Retry-After`), or reset: lockouts are in memory, `systemctl restart local-ai-chat` |
