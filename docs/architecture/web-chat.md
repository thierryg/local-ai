# Web chat ("prompt web") architecture

| | |
|---|---|
| Scope | Browser chat for end users of the local AI server, in three interchangeable front ends |
| Audience | SRE, platform, security engineers; developers of `local_ai_infra.webchat` |
| Ground truth | `src/local_ai_infra/webchat/`, `settings/chat.py`, `apifront/`, `webadmin/`, `systemd/local-ai-chat.service` |
| Status | Designed 2026-12-15 — see [PROGRESS.md](../../PROGRESS.md) |

> This page is the design contract the implementation follows. Sections marked
> *(implementation)* are completed by the code owners with what was actually built and tested.

## 1. Requirements

1. End users chat with the locally served models from a browser, over HTTPS.
2. Access is protected by **login / password**. Accounts are **chat users**, distinct from
   console admins, and are **managed from the admin web console** (create, reset password,
   enable/disable, delete, allowed models). A CLI mirrors the console.
3. The front end is **chosen in the installer**: `builtin` (default), `openwebui` or `librechat`.
4. Nothing reaches a runtime directly (D-02): every model call goes through the
   authenticated API front, which attributes usage to the chat user.
5. Everything is tested (unit, plus integration in disposable containers) and documented.

## 2. Decisions

| # | Decision | Reason |
|---|---|---|
| C-1 | **One account store for all front ends**: `/etc/local-ai/chat/users.json` (`ChatUserStore`), Argon2id hashes, same password policy as admins | Admins manage one list whatever the front end; switching front end keeps the accounts |
| C-2 | **`local-ai-chat.service` owns the login in every mode**. Third-party UIs sit behind Caddy `forward_auth` to it and receive the identity in trusted headers; their own sign-up and login forms are disabled | One audited login path, lockout and session policy; no password stored by third-party software |
| C-3 | Chat users are **not** console admins and the chat service is a **separate process** from the console (own session key, own cookie, no admin routes) | An end-user-facing process never holds admin capabilities |
| C-4 | Front ends call the API front with a **gateway token** (scope `chat-gateway`) plus `X-Local-AI-User`; the API front accepts that header **only** with a gateway token, checks the user is enabled and applies the user's allowed models; usage is labelled `chat:<user>` | Per-user attribution and model policy without per-user API secrets in the browser |
| C-5 | Identity headers coming from the client are **stripped by Caddy** before `forward_auth` and replaced with the chat service's answer | Header spoofing is the classic hole of trusted-header auth |
| C-6 | Third-party front ends run as **digest-pinned containers** (podman, else docker) under systemd, bound to loopback, with persistent data under `/var/lib/local-ai/chat/<frontend>` | Same supply-chain rule as the monitoring containers |
| C-7 | The built-in UI keeps conversations server-side in SQLite (`/var/lib/local-ai/chat/history.db`), per user, with retention (`chat.history_retention_days`) and user-side deletion; `chat.history: false` keeps nothing | Privacy by default with a bounded footprint |
| C-8 | Admin changes are pushed to the active front end with `sync_user` (best effort, audited); a disabled or deleted user is refused at the next request anyway (forward-auth and API front both re-read the store) | Revocation never depends on the third-party UI |
| C-9 | **Personal API tokens** bound to a chat account (`extra.owner`), for CLI/IDE clients (OpenCode, Aider, Codex…): created by the user on `/_auth/account` (re-authentication required) or by an admin; every personal token expires (`chat.personal_token_max_days`, max `chat.personal_token_max_per_user` per user). The API front re-checks the owner on every request (enabled, allowed models) and labels usage `chat:<user>`; deleting the user revokes them | One identity per person for browser and CLI; disabling an account cuts every access path at once |
| C-10 | **One credentials page** in the console (`/admin/credentials`) inventories every credential (admins, chat users, personal and client tokens, gateway and bootstrap tokens, third-party secrets such as the Hugging Face token or NVD API key) with create / rotate / revoke actions; secrets are write-only and shown once at creation | Central, audited credential management |
| C-11 | **Account = first name, last name, username, e-mail (key: unique, case-insensitive, immutable), password, groups.** Login with username or e-mail. Groups carry an allowed-model list and a 2FA requirement; a user-level model list overrides the groups' union | Matches the organization's directory model; groups scale policy |
| C-12 | **E-mail via an SMTP relay configured in the console** (`/admin/smtp`, password write-only): invitation and password-reset **links** (one-time, SHA-256 digest stored, `chat.link_ttl_hours`), never a password in an e-mail | Communicating access without leaking credentials |
| C-13 | **Second factor (TOTP, RFC 6238) activated from the console**: policy `chat.mfa` (off / optional / required), plus per group and per user; console admins have their own policy `web.admin_mfa`. Replay-protected codes, single-use recovery codes, admin reset for lost devices. Enforced by `local-ai-chat.service` before `/_auth/verify`, so third-party UIs inherit it | Stronger authentication without a third-party IdP |
| C-14 | **Previous conversations identified by timestamp** (start and last activity, UTC stored, local time shown), reopenable and continuable; login history on "My account" | User requirement; auditability for the user |
| C-15 | **Built-in guides**: user guide in the chat (`/_auth/guide`), admin guide in the console (`/admin/guide`), rendered from Markdown shipped in the package with one shared escaping-first renderer | Help where users are, offline |
| C-16 | **Everything is deployable with Ansible** (collection `localai.infra`), idempotently, by driving the tool (config files + `local-ai` CLI): front end, ports, users, groups, SMTP, 2FA policies, admins, runtime parameters, presets, routing, limits. No console-only state. Keys declared in the inventory are authoritative (re-applied; `--check --diff` shows console drift); the console marks IaC-managed values and warns before editing them; every change, whatever its source, is recorded in the configuration history with its actor | Reproducible servers; the console and IaC never silently fight |
| C-17 | **Every IaC credential lives in Ansible Vault** (`vault_*` variables in encrypted files or `!vault` inline values): admin and initial chat passwords, SMTP, Hugging Face token, NVD key, provided TLS key. Enforced by a preflight assertion, a static test that fails on any plaintext secret or unencrypted vault file, and `no_log` on every secret task; secrets reach the host only as 0600 files passed with `--*-file`. Secrets generated on the host (gateway tokens, OIDC keys, front-end secrets, TOTP) never leave it | No credential in clear in the repository, the inventory, the logs or the process list |
| C-18 | **SSO optional, local management by default**: `chat.sso` (OpenID Connect, Keycloak reference) is off by default; when on, the IdP feeds the local store (JIT, optional pull sync) and local login stays available unless turned off, with break-glass accounts always kept | Organizations with an IAM get central identity and lifecycle; others, and IdP outages, keep a working local login |
| C-19 | **Per-user UI language**: every console admin and chat user chooses the language of the web UI and of the e-mails they receive (`Admin.language`, `ChatUser.language`, additive fields; empty = automatic). Resolution: user preference, then the `lang` cookie (anonymous pages), then `Accept-Language`, then `web.default_language` / `chat.default_language` (installer, IaC). English is the source language (gettext-style keys, JSON catalogs per language under `i18n/locales/`, own loader, no new dependency); the CLI, the JSON API, logs and stored records stay English | Each person reads the UI in their language; one code path, catalogs checked for completeness by tests ([i18n](../administration/i18n.md)) |

## 3. Components

```mermaid
flowchart LR
  subgraph Browser
    U[Chat user]
    A[Admin]
  end
  subgraph Caddy["Caddy (TLS)"]
    CS["chat site :chat.public_port"]
    WS["console site :web.public_port"]
    AS["API site :server.api_port"]
  end
  subgraph Host["Server (loopback only)"]
    CHAT["local-ai-chat.service\nlogin · sessions · forward-auth · built-in UI"]
    FE["Open WebUI or LibreChat\n(container, chat.frontend_port)"]
    WEB["local-ai-web.service\nconsole: /admin/chat-users"]
    API["local-ai-api.service\nAPI front: tokens, routing, usage"]
    RT["Runtimes\nllama.cpp · vLLM · Ollama"]
    STORE[("/etc/local-ai/chat/users.json")]
    HIST[("/var/lib/local-ai/chat/")]
  end
  U --> CS
  A --> WS --> WEB
  CS -- "builtin: reverse_proxy" --> CHAT
  CS -- "third-party: forward_auth" --> CHAT
  CS -- "after auth" --> FE
  CHAT -- "gateway token + X-Local-AI-User" --> API
  FE -- "gateway token + identity" --> API
  API --> RT
  WEB -- "create / reset / disable" --> STORE
  CHAT -- read --> STORE
  API -- "read (user enabled, models)" --> STORE
  CHAT --> HIST
  FE --> HIST
```

### 3.1 Two ways in: browser and CLI

| | Browser (chat) | CLI / IDE clients |
|---|---|---|
| Endpoint | `https://<host>:<chat.public_port>/` | `https://<host>:<server.api_port>/v1` |
| Credential | login + password (session cookie) | personal token `lai_…` (`Authorization: Bearer` or `x-api-key`) |
| Checked by | `local-ai-chat.service` (forward-auth) | API front (owner enabled, allowed models, expiry) |
| Managed in | console `/admin/chat-users`, `/admin/credentials` | user `/_auth/account`, console `/admin/credentials` |

The gateway token never leaves the server; `X-Local-AI-User` is trusted only with it.

## 4. Settings (`chat:` section, `settings/chat.py`)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Set by the installer / `local-ai chat setup` |
| `frontend` | `builtin` | `builtin`, `openwebui`, `librechat` |
| `bind` | `127.0.0.1` | Loopback only (validator) |
| `internal_port` | `8091` | `local-ai-chat.service` |
| `frontend_port` | `8092` | Open WebUI / LibreChat container |
| `public_port` | `443` | Caddy HTTPS port; must differ from `server.api_port`, `web.public_port`, `web.http_port` |
| `session_idle_minutes` / `session_absolute_hours` | `60` / `12` | Session lifetime |
| `login_max_failures`, `lockout_base_seconds`, `lockout_max_seconds` | `5`, `30`, `900` | Exponential lockout per user and per source IP |
| `history`, `history_retention_days` | `true`, `90` | Built-in UI history |
| `default_models` | `()` | Allowed models of new users (empty = all) |
| `personal_tokens`, `personal_token_max_per_user`, `personal_token_max_days` | `true`, `5`, `90` | Personal API tokens of chat users |
| `container_engine` | `auto` | podman, then docker |

## 5. Account store (`webchat/users.py`)

`ChatUser`: `username`, `email` (key), `first_name`, `last_name`, `password_hash` (Argon2id;
empty while an invitation is pending), `disabled`, `must_change_password`, `groups`,
`allowed_models`, `mfa_required`, `mfa_enabled`, `created`, `created_by`, `updated`,
`password_changed`, `extra`. `ChatGroup`: `name`, `description`, `allowed_models`,
`mfa_required`. Files: `users.json` (0640, users and groups), `links.json` (0600, link
digests), `mfa.json` (0600, TOTP secrets, last accepted step, recovery-code digests), one
lock `chat.lock`.

Writers (console, CLI, the chat service's self-service password change) take an `fcntl`
lock and write through a transaction (atomic replace, backup, journal). File mode `0640`,
owner `local-ai`.

## 6. Sequences

### 6.1 Login and first password change (all modes)

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant C as Caddy (chat site)
  participant S as local-ai-chat
  participant St as users.json
  B->>C: GET / (no session)
  C->>S: forward_auth /_auth/verify (client X-Local-AI-* stripped)
  S-->>C: 302 /_auth/login?next=/
  C-->>B: 302
  B->>C: POST /_auth/login (user, password, CSRF)
  C->>S: proxy
  S->>St: authenticate (Argon2id, dummy hash for unknown users)
  alt locked out or wrong password
    S-->>B: 401 generic message, failure counted
  else must_change_password
    S-->>B: 303 /_auth/password (session restricted to that page)
    B->>S: POST new password
    S->>St: set_password(must_change=False) under lock + transaction
  end
  S-->>B: 303 next, session cookie (Secure, HttpOnly, SameSite=Strict, Path=/)
```

### 6.2 Third-party front end request (Open WebUI / LibreChat)

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant C as Caddy
  participant S as local-ai-chat
  participant F as Front end (container)
  participant A as API front
  B->>C: GET /c/123 (session cookie)
  C->>C: request_header -X-Local-AI-* (strip)
  C->>S: forward_auth /_auth/verify
  S->>S: session valid? user still enabled?
  S-->>C: 200 + X-Local-AI-User / Email / Name
  C->>F: proxy with copied identity headers
  F->>A: POST /v1/chat/completions (gateway token, identity)
  A->>A: gateway scope + user enabled + allowed model
  A-->>F: SSE stream
  F-->>B: answer
```

### 6.3 Admin creates a user

```mermaid
sequenceDiagram
  autonumber
  participant A as Admin browser
  participant W as Console (/admin/chat-users)
  participant St as users.json
  participant F as Active front end
  A->>W: POST create (user, temporary password, models, CSRF)
  W->>St: create() under lock + transaction
  W->>W: audit "chat-user.create"
  W->>F: sync_user (best effort, audited on failure)
  W-->>A: created, the user must change the password at first login
```

## 7. Front ends *(implementation)*

### 7.1 Built-in (`builtin`)

The built-in front end is `local-ai-chat.service` itself: server-rendered Jinja2 pages, one
script of our own (`webchat/static/chat.js`; nothing vendored, no CDN, no inline script) and one CSS file.
Caddy proxies the whole site to it (`reverse_proxy` with `flush_interval -1` so streamed
answers are not buffered).

```mermaid
flowchart LR
  B[Browser<br/>chat.js] -- HTTPS --> C[Caddy<br/>chat.caddy]
  C -- "strip X-Local-AI-*, Remote-*" --> S
  subgraph S[local-ai-chat.service - FastAPI, 1 worker, User=local-ai]
    L[login.py<br/>login, logout, password,<br/>2FA, invitation links]
    A[account.py<br/>profile, 2FA, personal tokens,<br/>login history]
    G[guide.py<br/>/_auth/guide]
    U[app.py<br/>verify, pages, /api/chat SSE,<br/>rename, delete, export]
    AU[auth.py<br/>sessions HMAC, stages,<br/>UserDirectory]
    UP[upstream.py<br/>ApiFrontClient httpx]
  end
  AU --> US[(users.json, groups,<br/>mfa.json)]
  U --> H[(history.db<br/>SQLite WAL)]
  A --> H
  L --> H
  A --> T[(tokens/api-tokens.json)]
  U --> UP
  UP -- "Bearer gateway token<br/>X-Local-AI-User" --> API[API front<br/>127.0.0.1 /v1]
  S --> AL[(chat-audit.log)]
```

| Module | Role |
|---|---|
| `webchat/auth.py` | cookie `__Host-lai_chat`, `ChatSessionManager` (stamp of the account, `mfa_ok`), `resolve()` → identity stage `mfa` / `password` / `enroll` / `ok`, `safe_next` |
| `webchat/login.py` | `/_auth/login`, `/_auth/logout`, `/_auth/password`, `/_auth/mfa`, `/_auth/mfa/enroll`, `/_auth/link/<secret>` |
| `webchat/account.py` | `/_auth/account`: 2FA on/off, recovery codes, personal tokens, last 20 logins |
| `webchat/guide.py` | `/_auth/guide` from `webchat/guide/*.md`, filtered by front end and options, rendered by `core/markdown.py` |
| `webchat/app.py` | app factory, `/_auth/verify`, `/_auth/healthz`, built-in pages and `/api/chat` |
| `webchat/history.py` | SQLite store; every query filters on the user name; retention purge at start then daily |
| `webchat/render.py` | escaping-first Markdown subset for model output (no links, no HTML) |
| `webchat/upstream.py` | `ApiFrontClient`: `/v1/models`, streamed `/v1/chat/completions` |
| `webchat/caddy.py`, `webchat/deploy.py`, `cli/chat.py` | site rendering, plan/install/verify/uninstall/status, CLI |

**Identity stages.** A session is complete (`ok`) only when the password is not temporary,
the second factor was passed in this session if the user has one, and the user is enrolled
when 2FA is required (policy, user flag or group). The other stages only reach their own page
(plus logout and the guide); `/_auth/verify` answers 401/302 for them, so a half-logged-in
browser never reaches a third-party front end.

**Streaming.** `POST /api/chat` (JSON, CSRF header) returns `text/event-stream`: `meta`
(conversation id, title, creation time), `delta` (text), `error`, `done` (server-rendered
HTML of the answer). The browser reads it with `fetch` and a `ReadableStream` (not
`EventSource`, which cannot POST); **Stop** aborts the fetch, the server sees the disconnect,
closes the upstream request and stores the partial answer marked `stopped`.

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser (chat.js)
  participant C as Caddy
  participant S as local-ai-chat
  participant H as history.db
  participant A as API front
  B->>C: POST /api/chat {content, model, conversation_id} + X-CSRF-Token
  C->>S: proxy (flush_interval -1)
  S->>S: session stage ok? CSRF? limits (size, 2 streams/user)
  S->>H: create conversation (if new), add user message (owner checked)
  S-->>B: event: meta {conversation_id, created, title}
  S->>A: POST /v1/chat/completions stream=true<br/>Bearer gateway token, X-Local-AI-User: alice
  A->>A: allowed models of alice, usage per user
  loop tokens
    A-->>S: data: {choices[0].delta.content}
    S-->>B: event: delta {text}
  end
  alt browser presses Stop
    B--xS: fetch aborted
    S->>A: close upstream
    S->>H: add assistant message (partial, stopped)
  else finished
    S->>H: add assistant message
    S-->>B: event: done {html}
  end
```

**Personal token creation and use.**

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant S as local-ai-chat
  participant T as api-tokens.json
  participant K as CLI client
  participant A as API front
  B->>S: POST /_auth/account/tokens {label, days, current password, CSRF}
  S->>S: complete session? password re-checked (Argon2id)
  S->>T: create_personal_token (owner=alice, scope inference, expiry ≤ max) in a transaction
  S->>S: audit chat.token.create, actor chat:alice
  S-->>B: 200 page with the secret once + client setup block (no-store)
  Note over B,K: user copies the secret into LOCAL_AI_API_KEY or a 0600 token file
  K->>A: POST /v1/chat/completions, Authorization: Bearer lai_...
  A->>T: digest lookup (constant time), active, not expired, owner enabled
  A->>A: owner's allowed models, usage counted for alice
  A-->>K: answer
```

**Invitation (and password reset) link.**

```mermaid
sequenceDiagram
  autonumber
  participant Ad as Admin (console or CLI)
  participant St as users.json
  participant M as Mail
  participant B as Browser
  participant S as local-ai-chat
  Ad->>St: create user without password (invitation pending) + link (digest, expiry)
  Ad->>M: e-mail https://<chat>/_auth/link/<secret>
  B->>S: GET /_auth/link/<secret>
  S->>St: peek_link (digest, unused, unexpired)
  alt invalid, used or expired
    S-->>B: 404 generic page
  else valid
    S-->>B: "Welcome" (invite) or "Reset your password" form<br/>no-store, Referrer-Policy no-referrer
    B->>S: POST new password + CSRF
    S->>St: consume_link (single use) sets the password, under lock + transaction
    S->>S: end the user's existing sessions, audit (path never logged)
    S-->>B: login page "You can log in now"
  end
```

**Login with a second factor.**

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant S as local-ai-chat
  participant St as users.json / mfa.json
  participant H as history.db
  B->>S: POST /_auth/login (user name or e-mail, password, CSRF)
  S->>St: authenticate (throttled per account and IP)
  S->>S: new session (rotated), mfa_ok = false
  alt user enrolled and 2FA needed
    S-->>B: 303 /_auth/mfa
    Note over B,S: /_auth/verify answers 401/302 for this session
    B->>S: POST code (TOTP or recovery code), throttled
    S->>St: verify_second_factor (step reuse refused, recovery code consumed)
    S->>S: rotate session, mfa_ok = true
  else 2FA required but not enrolled
    S-->>B: 303 /_auth/mfa/enroll (QR + secret)
    B->>S: POST first code
    S->>St: enroll_mfa
    S-->>B: recovery codes, shown once
  end
  S->>H: record login (time, IP, user agent, 2FA, result)
  S-->>B: 303 next
```

**History limits.** 32,000 characters per message, 200,000 per stored answer (truncated),
400 messages per conversation, 1,000 conversations per user, ~120,000 characters of context
sent back to the model (oldest turns dropped first), 2 concurrent streams per user, 2 MiB per
request (Caddy: 4 MB). With `chat.history: false` nothing is written: the browser keeps the
turns of the open tab and sends them back with each question (`history` field, same limits).

### 7.2 Open WebUI (`openwebui`)

Open WebUI 0.14.0 (`-slim` image, pinned by digest in `config/chat-frontends.toml`),
module `webchat/frontends/openwebui.py`; operator guide
[chat-frontends.md](../administration/chat-frontends.md), sources
[research/chat-frontends.md](../research/chat-frontends.md).

**Login: trusted headers (C-2).** Open WebUI natively trusts an e-mail header
(`WEBUI_AUTH_TRUSTED_EMAIL_HEADER=X-Local-AI-Email`, name from `X-Local-AI-Name`): the
browser's sign-in call carries the headers Caddy copied from `/_auth/verify`, Open WebUI
finds or creates the account by **real e-mail** (the store's immutable key, C-11) and
issues its own session. It re-compares the header with the session's e-mail on every
request (`User mismatch` → 401), so a token left behind by another local-ai session is
useless. Its sign-up and login form are off; `ENABLE_PASSWORD_AUTH` keeps its default (the
trusted-header branch lives in the same endpoint). A random **service admin**
(`admin-<hex>@openwebui-admin.local-ai.invalid`, password in a 0600 file) is created at
first start through `WEBUI_ADMIN_EMAIL` so that no chat user becomes admin as Open WebUI's
"first account"; new users get role `user`. Two-factor authentication is inherited (C-13).

```mermaid
flowchart LR
  subgraph Caddy["Caddy :chat.public_port"]
    R["strip X-Local-AI-* → forward_auth → copy headers"]
  end
  subgraph Units["systemd (root)"]
    CH["local-ai-chat.service\n127.0.0.1:8091"]
    OW["local-ai-openwebui.service\npodman or docker run --network host --pull never\nghcr.io/open-webui/open-webui@sha256:a1f5…"]
  end
  AF["API front\n127.0.0.1:8081"]
  ENV[["/etc/local-ai/chat/openwebui/openwebui.env 0600\n(WEBUI_SECRET_KEY, admin, gateway token)"]]
  DATA[("/var/lib/local-ai/chat/openwebui\nwebui.db, uploads")]
  R -- "/_auth/*" --> CH
  R -- "verify" --> CH
  R -- "everything else + X-Local-AI-Email/Name" --> OW
  OW -- "Bearer chat-gateway-openwebui\n+ X-OpenWebUI-User-Email" --> AF
  ENV -. "--env-file" .-> OW
  DATA -. "volume" .- OW
```

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant C as Caddy
  participant S as local-ai-chat
  participant O as Open WebUI
  participant A as API front
  B->>C: GET / (no Open WebUI token)
  C->>S: /_auth/verify
  S-->>C: 200 X-Local-AI-Email, X-Local-AI-Name (after password + TOTP)
  C->>O: GET / + identity headers
  O-->>B: SPA
  B->>C: POST /api/v1/auths/signin
  C->>O: + identity headers
  O->>O: find or create user by e-mail (role user)
  O-->>B: Open WebUI token
  B->>C: chat request (token)
  C->>O: + identity headers (re-checked: mismatch → 401)
  O->>A: /v1/chat/completions, gateway token, X-OpenWebUI-User-Email
  A->>A: user by e-mail (ChatUserStore.find): enabled? allowed model?
```

**Container.** Host network namespace (the API front and the chat service are loopback
only), `HOST=127.0.0.1`, `PORT=chat.frontend_port`; `--cap-drop ALL`,
`--security-opt no-new-privileges`; every setting and secret in a 0600 `--env-file`
(`ENABLE_PERSISTENT_CONFIG=false`: the file wins at each start). Ollama API, telemetry, web
search, image generation, code execution, API keys, admin access to users' chats are off;
`OFFLINE_MODE=true`. One OpenAI connection: `http://127.0.0.1:<api_front>/v1` with the
gateway token of client `chat-gateway-openwebui`; Open WebUI forwards the user's e-mail
(`X-OpenWebUI-User-Email`) on every call including `/models`, so the API front lists and
allows only the user's models (`BYPASS_MODEL_ACCESS_CONTROL=true` leaves model policy to
the API front).

**Account links.** A banner (`WEBUI_BANNERS`) links to `/_auth/account` and
`/_auth/guide`; "Sign out" (`WEBUI_AUTH_SIGNOUT_REDIRECT_URL`) redirects to
`/_auth/logout`, the chat service's sign-out confirmation page, whose form POSTs with the
session's CSRF token and ends the local-ai session.

**`sync_user` (C-8).** Signs in as the service admin through the trusted header and uses
the admin API: disable → role `pending` + sessions revoked (enable → `user`); name changes
→ `name`; group membership → Open WebUI groups tagged "Mirrored from the local-ai chat
groups" (hand-made groups never touched); delete → every Open WebUI account whose e-mail is
no longer in the store is deleted (reconciliation, so a missed deletion is caught later).
Failures are warnings.

**Verify.** Container running; `/health`; `/api/config` (trusted header on, sign-up and
login form off); login gate (session-less request to the chat site redirected to
`/_auth/login`); `/v1/models` with the gateway token as the first enabled user.

### 7.3 LibreChat (`librechat`)

LibreChat 0.8.9 (`ghcr.io/librechat-ai/librechat`) with MongoDB 8.0.20, module
`webchat/frontends/librechat.py`, OpenID provider `webchat/oidc.py`.

**Login: OpenID Connect against `local-ai-chat` (C-2).** LibreChat has **no trusted-header
mode** (its methods: e-mail, LDAP, social OAuth, OpenID Connect, SAML, passkeys). Creating
LibreChat passwords would break C-2, and injecting LibreChat's internal session cookie is an
undocumented hack. The chat service therefore exposes a **minimal OpenID provider** under
`/_auth/oidc` (authorization code + PKCE S256, RS256 ID tokens, one confidential client
`librechat`, codes valid 60 s and single use, tokens 5 min, signing key 0600). Its
`authorize` endpoint uses the **local-ai session**: no session → `/_auth/login?next=…`
(password, then TOTP: C-13 inherited); disabled user → `access_denied`. LibreChat runs with
`ALLOW_EMAIL_LOGIN=false`, `ALLOW_REGISTRATION=false`, `OPENID_AUTO_REDIRECT=true`: the
user never sees a LibreChat form. Claims: `preferred_username` (username), `email`, `name`
(display name); `sub` = hash of username and creation time, so a recreated username gets a
new subject and LibreChat refuses to attach it to the old account.

LibreChat's OpenID library requires an **https issuer**: the issuer is the public chat URL
(`https://<name>[:port]/_auth/oidc`). The container resolves that name to 127.0.0.1
(`--add-host`) and trusts Caddy's internal root (`NODE_EXTRA_CA_CERTS`, copied at install;
`extra-ca.pem` for a private CA), so back-channel calls go through Caddy on loopback.
Caddy's `/_auth/*` route already reaches the chat service without `forward_auth`.

```mermaid
flowchart LR
  subgraph Caddy["Caddy :chat.public_port"]
    R["/_auth/* → chat service\nelse forward_auth → LibreChat"]
  end
  subgraph Units["systemd (root)"]
    CH["local-ai-chat.service :8091\n+ OIDC provider /_auth/oidc"]
    LC["local-ai-librechat.service\n--network host --add-host name:127.0.0.1\nghcr.io/librechat-ai/librechat@sha256:4a39…"]
    MG["local-ai-librechat-mongodb.service\nbridge, published 127.0.0.1:8093\nmongo@sha256:0988…"]
  end
  AF["API front :8081"]
  CFG[["/etc/local-ai/chat/librechat/\nlibrechat.env 0600, mongodb.env 0600,\nlibrechat.yaml 0644, secrets/ 0600"]]
  OIDCF[["/etc/local-ai/chat/oidc/\nprovider.json 0640, signing-key.pem 0600"]]
  R --> CH
  R --> LC
  LC -- "Requires=, After=" --> MG
  LC -- "back channel: https://name/_auth/oidc (via Caddy)" --> R
  LC -- "Bearer chat-gateway-librechat\n+ X-Local-AI-User: {{LIBRECHAT_USER_USERNAME}}" --> AF
  CFG -. "--env-file / ro volume" .-> LC
  OIDCF -. "read" .-> CH
```

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant C as Caddy
  participant L as LibreChat
  participant S as local-ai-chat (OIDC)
  B->>C: GET / (local-ai session)
  C->>S: /_auth/verify → 200
  C->>L: GET / → SPA redirects to /oauth/openid
  L-->>B: 302 https://name/_auth/oidc/authorize (state, nonce, PKCE)
  B->>C: GET /_auth/oidc/authorize (no forward_auth on /_auth/*)
  C->>S: authorize
  alt no session or 2FA pending
    S-->>B: 303 /_auth/login?next=… (password, TOTP)
  end
  S-->>B: 303 /oauth/openid/callback?code=…
  B->>C: callback (forward_auth OK)
  C->>L: callback
  L->>C: POST /_auth/oidc/token (client secret, code_verifier) via loopback + Caddy CA
  C->>S: token
  S-->>L: ID token (RS256), access token
  L->>S: userinfo (through Caddy)
  L->>L: find user by sub, else create (role USER)
  L-->>B: LibreChat session, logout → /_auth/oidc/logout → /_auth/logout (confirm)
```

**Containers.** LibreChat: host network, `HOST=127.0.0.1`, `PORT=chat.frontend_port`, runs
as uid 1000 (image default) with `--cap-drop ALL`; config file and CA mounted read-only;
uploads, images and logs under `/var/lib/local-ai/chat/librechat`. MongoDB: own network
namespace published on `127.0.0.1:<frontend_port + 1>`, root user `localai` with a
generated password (`mongodb.env`), data in `.../librechat/mongodb`. Every secret (JWT
pair, `CREDS_KEY`/`CREDS_IV`, MongoDB password, OpenID client and session secrets, gateway
token) is generated at install and passed through the 0600 env files; `librechat.yaml`
references the gateway token as `${LOCAL_AI_GATEWAY_TOKEN}`. One custom endpoint
`local-ai` (`fetch: true`) with header `X-Local-AI-User: {{LIBRECHAT_USER_USERNAME}}`, sent
also on `/models`; built-in providers, search (Meilisearch), RAG, balance, sharing links,
password reset, account deletion and passkeys are off. Footer links to `/_auth/account` and
`/_auth/guide`; logout uses the provider's end-session endpoint, which always redirects to
the `/_auth/logout` confirmation page (never to a caller-supplied URL).

**`sync_user` (C-8).** Nothing is pushed: LibreChat has no admin API, `ban-user` cannot be
undone, and `delete-user` needs LibreChat stopped. Revocation still holds (forward-auth,
OpenID `authorize`/`token`/`userinfo` and the API front all re-read the store); names are
refreshed from the claims at the next login; groups only matter at the API front. The
operator guide gives the manual purge procedure.

**Verify.** Both containers running; `/health`; `/api/config` (e-mail login and
registration off, OpenID with auto-redirect); discovery document of the chat service's
provider with the expected issuer; login gate; `/v1/models` with the gateway token as the
first enabled user.

**Constraints.** One chat-service worker (codes in memory); Caddy and its CA must exist
before LibreChat signs anyone in; MongoDB needs AVX on x86-64.

## 8. Installer, operations and IaC *(implementation)*

### 8.1 Installer stage

`local-ai install` installs the chat **after the web console** (the chat needs Caddy, the
console's TLS settings and its users page) and **before the firewall** (the firewall opens the
chat port only once the chat is planned). Everything runs in the installation transaction: a
failure in the console, the chat or a later stage rolls the chat back with the rest.

| Option | Effect |
|---|---|
| `--chat builtin\|openwebui\|librechat` | Install this front end (explicit: an error when the console is not installed). |
| `--no-chat` | No chat; an installed chat is left as it is (`local-ai uninstall --component chat` removes it). |
| `--chat-port N` | Public HTTPS port (default 443; must differ from the API port, the console port and port 80). |
| `--chat-mfa off\|optional\|required` | `chat.mfa` (TOTP policy of the chat users). |
| `--admin-mfa off\|optional\|required` | Two-factor policy of the console administrators (`web.admin_mfa`). |
| `--smtp-host`, `--smtp-port`, `--smtp-security`, `--smtp-user`, `--smtp-password-file`, `--smtp-from` | Console outgoing mail (invitations, resets): `/etc/local-ai/smtp.yaml` and `secrets/smtp.password` (0600) through `notify.settings`. |

Choice of the front end, in order: the option; the configured front end (`chat.enabled: true`,
so a re-run keeps it); an interactive question (with the branding license note of Open WebUI
and the container requirement of the third-party front ends); `builtin` in non-interactive
mode. Without the console (`--no-web`, no console installed), the chat is skipped with a
message; an explicit `--chat` is then a usage error (exit 2). When `webchat.deploy` cannot be
imported (partial installation of the tool) the stage is skipped with a warning (exit 13).

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operator
    participant I as local-ai install
    participant D as webchat.deploy
    participant N as notify.settings
    participant FW as firewall
    participant S as systemd / Caddy
    Op->>I: install [--chat X] [--chat-port N] [--smtp-*]
    I->>I: questions: console settings (web), then chat front end / port
    alt no console
        I-->>Op: skip "the web chat needs the web console"
    else console present or planned
        I->>D: plan_chat(ctx, chat, web)
        D-->>I: ChatPlan (steps, units, images, data_dirs)
        I->>N: load / parse SMTP settings (optional)
        I->>FW: plan_firewall(..., chat_settings)
        I-->>Op: plan (category chat: front end + steps, smtp, firewall rule)
        Op->>I: confirm
        rect rgb(240,240,240)
        note over I,S: one transaction (rollback on failure)
        I->>I: config.yaml (chat.enabled, frontend, public_port, mfa)
        I->>S: web console
        I->>D: install_chat: session key, gateway token, local-ai-chat.service, front end, Caddy site
        I->>N: save_smtp_settings, set_smtp_password (0600, service account)
        I->>FW: apply (chat port open to allowed_sources)
        end
        I->>D: verify_chat (/_auth/healthz, /_auth/verify = 401)
        D-->>I: checks (failure = warning, no rollback)
        I-->>Op: summary: chat URL, "create chat users in the console: <console>/chat-users"
    end
```

### 8.2 Deployment per front end

| | `builtin` | `openwebui` | `librechat` |
|---|---|---|---|
| Units | `local-ai-chat.service` | `local-ai-chat.service`, `local-ai-openwebui.service` | `local-ai-chat.service`, `local-ai-librechat.service`, `local-ai-librechat-mongodb.service` |
| Loopback ports | `chat.internal_port` 8091 | 8091, `chat.frontend_port` 8092 | 8091, 8092, MongoDB 8093 (`frontend_port + 1`) |
| Public port | `chat.public_port` 443 (Caddy, TLS) | same | same |
| Unix users | `local-ai` | `local-ai`; container run by the engine (rootful podman or docker) | same as Open WebUI |
| Configuration | `/etc/local-ai/chat/` (users.json 0640, links.json / mfa.json 0600, session key), `/etc/local-ai/caddy/conf.d/chat.caddy` | + `/etc/local-ai/chat/openwebui/` | + `/etc/local-ai/chat/librechat/` (librechat.yaml, env files, mongodb.env 0600) |
| Data | `/var/lib/local-ai/chat/history.db` (SQLite, WAL), `deployed.json` | + `/var/lib/local-ai/chat/openwebui/` | + `/var/lib/local-ai/chat/librechat/` (MongoDB files) |
| Tokens | `/etc/local-ai/tokens/chat-gateway.token`, personal tokens in `api-tokens.json` | same | same |
| Prerequisites | none | podman or docker; image pinned by digest (`config/chat-frontends.toml`) | podman or docker; two pinned images |

`/etc/local-ai/tokens` is 0750 `local-ai:local-ai` after the console installation
(`api-tokens.json` and its lock `api-tokens.json.lock` are written by the console and by
`local-ai-chat.service`, which runs as `local-ai` and has `/etc/local-ai/tokens` in its
`ReadWritePaths`). The firewall blocks every loopback port above from outside and opens the
public port like the console port (`firewall.expose_chat`, restricted to `allowed_sources`).

### 8.3 Operations

| Command | Chat behavior |
|---|---|
| `local-ai doctor` | Sections `chat` (service, health, Caddy site, configured vs deployed front end, container, gateway token, users file mode, user count, personal tokens and orphaned tokens, 2FA enrollment) and `smtp` (configuration, password file mode, TCP connect + EHLO only: no login, no mail). |
| `local-ai self-test` | Test `chat`: login page served on loopback, `/_auth/verify` refused without a session (401/302). |
| `local-ai backup create` | Category `chat`: configuration, units, Caddy site, history (SQLite online backup, consistent while running), front-end data. The third-party units are stopped during the archive and restarted afterwards; `local-ai-chat.service` keeps running. `users.json`, `links.json`, `mfa.json`, `admins-mfa.json` and `secrets/smtp.password` are secrets (`--exclude-secrets`). |
| `local-ai backup restore` | `users.json` and `api-tokens.json` are restored **together** (personal tokens reference their owner), secrets 0600 (`users.json` 0640), service-owned files returned to `local-ai`. |
| `local-ai uninstall --component chat [--keep-data]` | Removes the front end, units, Caddy site (reload), the gateway token; `--keep-data` keeps the history and the session key. `users.json` is kept. `chat.enabled: false` is written to `config.yaml` in the same transaction (line edited in place; an operator-edited file is left alone unless `--force`), so a later `install` does not reinstall the chat. Part of the full uninstall (first after the firewall). |
| `local-ai install` (upgrade) | Re-plans the configured front end; images are re-pulled only when the pinned digest changes. |

### 8.4 Ansible

Role `localai.infra.chat` (playbook `chat.yml`, imported by `site.yml` after `deploy.yml`).
The front end itself is installed by `local-ai install` (role `server`) from
`localai_chat_enabled`, `localai_chat_frontend`, `localai_chat_port`, `localai_chat_mfa`; role
`config` renders the `chat:` section (`localai_chat_settings`). The role creates the missing
groups (`localai_chat_groups`, `local-ai chat groups add`) and accounts (`localai_chat_users`,
`local-ai chat users add`): with a vaulted password passed by a 0600 file removed right after,
otherwise `--invite` (e-mail, needs `localai_smtp_*`). Existing groups and accounts are never
modified. **Personal API tokens are never managed by Ansible**: they belong to the user, are
shown once and are created in the console (`/admin/credentials`).

## 9. Security analysis *(implementation)*

### 9.1 Identity, accounts and credentials

Chat front ends reach the API front only with a per-front-end *chat gateway token* (scope
`chat-gateway`; clients `chat-gateway`, `chat-gateway-openwebui`, `chat-gateway-librechat`;
file `/etc/local-ai/tokens/<client>.token`, 0600), created by `webchat/gateway.py` and never
creatable from the console token UI. Such a token is accepted only together with the identity
header recorded with it (`X-Local-AI-User` = username for the built-in chat and LibreChat,
`X-OpenWebUI-User-Email` = the user's real e-mail for Open WebUI). The API front resolves it
with `ChatUserStore.find`, refuses a missing, repeated, malformed, unknown or disabled identity
and any model outside `effective_models(user, groups)` with a 403 in the client's dialect,
filters `/v1/models`, attributes usage and rate limits to `chat:<username>`, ignores identity
headers on every other token and strips them before forwarding: the header cannot be spoofed
without the server-side gateway secret.

Accounts (names, e-mail, groups, model lists, 2FA requirement) and groups are managed from
`/admin/chat-users` and `/admin/chat-groups`, their JSON API and `local-ai chat users|groups`,
all writing the same locked store through transactions, audited without secrets, and pushed
best effort to the active front end from the console process (failures shown and audited,
never rolled back). Accounts are created with a temporary or generated password (shown once)
or with an e-mailed one-time invitation link; reset links, 2FA resets and notices go through
the standard-library SMTP sender (`notify/`, `/admin/smtp`, password write-only in
`/etc/local-ai/secrets/smtp.password`). No e-mail ever carries a password or a token, and a
failed send is reported to the administrator (link shown once) and audited.

*Personal API tokens* (scope `inference`, client `user:<name>/<label>`, `extra.owner`, at most
`chat.personal_token_max_per_user`, expiring within `chat.personal_token_max_days`) are bound to
their owner on every request (disabled or deleted owner, or expiry: refused) and revoked in the
same transaction when the account is deleted. `/admin/credentials` inventories every secret
(administrators and their TOTP status, chat users with their tokens, client and service tokens
with rotation jobs for the bootstrap and built-in gateway tokens, write-only integration
secrets, status-only front-end secrets, link to TLS) without ever displaying a value. Console
administrators can enforce TOTP 2FA (`web.admin_mfa`). Open WebUI and LibreChat gateway tokens
and front-end secrets are rotated with `local-ai chat setup` as root (documented), because the
front ends copy them into their env files.

### 9.2 Threats and controls

| Threat | Control |
|---|---|
| Spoofed identity header from the browser | Caddy strips `X-Local-AI-*` before `forward_auth`; API front trusts the header only with a gateway token |
| Password guessing | Argon2id, per-user and per-IP exponential lockout, uniform errors, dummy hash for unknown users |
| Stolen password | TOTP 2FA (policy, group, user), replay-protected; recovery codes single-use |
| Leaked personal token | Mandatory expiry, owner re-check per request, user and admin revocation, usage attributed |
| Invitation / reset link interception | One-time, SHA-256 digest at rest, `chat.link_ttl_hours`, no-store, no-referrer, never logged |
| Third-party UI flaw | Loopback only, behind forward-auth, no own login, no runtime access without the gateway token |
| Admin capability exposure to end users | Separate process, key, cookie and routes for chat vs console (C-3) |
| Secrets in logs / audit / HTML | Scrubbed audit, write-only secret fields, tests asserting absence |

## 10. Tests *(implementation)*

| Level | Files | Needs | Covers |
|---|---|---|---|
| Unit | `tests/unit/webchat/test_app_auth.py` | fastapi, argon2 | login (user name or e-mail), uniform errors, lockout per account (user name and e-mail counted together), CSRF, `safe_next`, Host allow-list, cookie attributes, CSP and headers, logout; sessions ended by disable/delete/admin reset; forced and self-service password change (other sessions ended); 2FA: forced enrollment, verify refused until the code, recovery codes single use, throttling, policy `off`, regenerate/disable, refusal when required; invitation and reset links (single use, generic error, `no-store`, `no-referrer`); audit and login history |
| Unit | `test_verify.py` | fastapi, argon2 | 302 for navigations with a safe `next`, 401 for API/XHR, identity headers with the real e-mail and percent-encoded name, spoofed headers ignored, forged and console cookies refused, idle timeout, third-party mode serves no chat UI; OIDC (LibreChat): no authorization code for anonymous, 2FA-pending or password-change-pending sessions |
| Unit | `test_history.py` | none | per-user isolation of every operation, newest-first listing, search with literal `%`/`_`, titles, limits, retention purge (logins too), `history: false` writes nothing, login history size and sanitizing, WAL, 0600 |
| Unit | `test_chat_ui.py` | fastapi, argon2 | pages and model list through the gateway token (`httpx.MockTransport` fake API front), SSE events, history continued, model output escaped (XSS), upstream errors as events, missing gateway token, request validation and limits, **cross-user access refused** (read, export, rename, delete, search, continue), rename/search/export/delete/delete all, client-side turns without history, context bound, renderer subset, guide filtering and links |
| Unit | `test_caddy.py` | optional Caddy | site per front end, header stripping first, forward_auth → cookie strip → proxy order, TLS modes, port clashes; `caddy adapt` with a real binary (`LOCAL_AI_TEST_CADDY` or `caddy` on PATH) |
| Unit | `test_deploy.py` | none (FakeRunner, fake root) | plan (console required), install (unit, site, key 0600, gateway token, marker, chown, systemctl), Caddy site and reload before the front end (LibreChat first install), gateway client per front end (switch revokes, status reports it), `LoadCredential` for built-in only, idempotence, restart on settings change, front-end switch, rollback, verify, uninstall with/without data, status without secrets, unit hardening |
| Integration | `tests/integration/test_webchat_live.py` (`-m integration`) | uvicorn; optional Caddy | real loopback servers: fake API front (slow SSE, real token store), chat service; login, forced password change, streaming proven incremental, history persisted, verify semantics, personal token created on the account page then accepted by the API front, logout. With Caddy (`tls internal`): built-in streaming through `reverse_proxy`, and the Open WebUI forward-auth chain in front of an echo upstream proving that spoofed identity headers and the console cookie never reach the front end |
| Unit | `test_sso_jose.py`, `test_sso_rp.py` | cryptography | JWS parsing and verification (RS/PS/ES, `none`/HS*/`crit`/weak keys refused), settings validation, `sso.yaml` overlay, discovery checks, JWKS rotation and rate limit, every ID token refusal, PKCE URL, code exchange, logout token rules, mapping and MFA modes (fake IdP with local keys) |
| Unit | `test_sso_store.py`, `test_sso_login.py`, `test_sso_sync.py`, `test_sso_cli.py`, `webadmin/test_sso_view.py`, `apifront/test_sso_revocation.py` | fastapi, argon2, cryptography | JIT create/update, linking rules and conflicts, groups recomputed, password paths refused; full browser flow (cookies, replay, binding, throttling, no token in audit or pages), local-login policy and break-glass, MFA delegation, RP-initiated and back-channel logout, re-authentication, unlink/link ending sessions, settings reload; pull sync (disable, re-enable, safety stop, errors change nothing) and personal token refused by the API front; console page, JSON API, write-only secret, link/unlink; CLI parity |
| Integration | `tests/integration/test_sso_keycloak.py` (`-m integration`) | docker or podman, network once | Keycloak 26.8.3 (digest-pinned) with an imported realm; real chat service: PKCE login through the Keycloak form, JIT provisioning, group and role mapping, `/_auth/verify` headers, RP-initiated logout, back-channel logout sent by Keycloak, sync errors harmless, user disabled in Keycloak then disabled locally and re-enabled |

Run: `.venv/bin/python -m pytest -q tests/unit/webchat` and
`LOCAL_AI_TEST_CADDY=/path/to/caddy .venv/bin/python -m pytest -q -m integration tests/integration/test_webchat_live.py`.

## 11. Single sign-on (SSO / IAM) *(implementation)*

> **Status: implemented** (chat users). Keycloak is the reference IdP, tested end to end
> against Keycloak 26.8.3 (`tests/integration/test_sso_keycloak.py`). Other OpenID Connect
> providers are expected to work but are not tested. Console admins keep local accounts only
> (SSO for the console is not implemented). Operator guide:
> [docs/administration/sso.md](../administration/sso.md).

### 11.1 Goal and principles

Organizations can manage chat users in their IdP (Keycloak, or any OpenID Connect provider,
possibly federating LDAP / AD) **without giving up local management** (decision C-18). SSO is
off by default. When it is on, the local store (C-1) stays the runtime source of truth that
`/_auth/verify`, the API front (C-4) and personal tokens (C-9) already check on every
request; the IdP **feeds** it. Front ends see no difference (C-2).

### 11.2 Components

| Module | Role |
|---|---|
| `settings/chat.py` (`SsoSettings`, `chat.sso`) | Validated settings: https only (except `allow_insecure_loopback`), claim and group name formats, coherence rules (break-glass required when local login is off; `jit+pull` needs an adapter) |
| `webchat/sso_config.py` | `/etc/local-ai/chat/sso.yaml` overlay (key-by-key over `chat.sso`), secret files (0600, write-only), sync report |
| `webchat/jose.py` | Minimal JWS verification on `cryptography` (no new dependency): RS/PS/ES 256–512, `none`/HS* refused, RSA ≥ 2048 bits, `crit` refused |
| `webchat/sso.py` | Relying party: discovery and JWKS caches, PKCE, code exchange, ID token and logout token validation, claim mapping, MFA decision, in-memory pending logins, `jti` replay cache, logout handles; `SsoService` reloads settings on file change |
| `webchat/sso_routes.py` | `/_auth/sso/start`, `/callback`, `/backchannel-logout`, `/logout` |
| `webchat/sso_sync.py` | Pull sync: `SyncAdapter` protocol, `KeycloakAdapter`, `run_sync` with safety stop, loop in the service lifespan |
| `webchat/users.py` | `ChatUser.source/external_id/last_sso_login/last_sync/idp_disabled`; `sso_upsert`, `sso_link`, `sso_unlink`, `sso_apply_remote`; password paths refused for SSO accounts |
| `webadmin/sso_view.py` | Console page **Identity provider (SSO)** and JSON API; link/unlink on the chat user page |
| `cli/chat_sso.py` | `local-ai chat sso status|test|set|sync|link|unlink|preview` |

### 11.3 Login: authorization code + PKCE, JIT provisioning

```mermaid
sequenceDiagram
  participant B as Browser
  participant S as local-ai-chat.service
  participant K as IdP (Keycloak)
  participant U as users.json
  B->>S: GET /_auth/sso/start?next=/c/…
  S->>S: state, nonce, PKCE verifier, binding secret (pending login, TTL)
  S-->>B: 303 to authorization_endpoint (S256 challenge) + Set-Cookie __Host-lai_sso (Lax, binding)
  B->>K: authenticate (password, IdP MFA)
  K-->>B: 302 /_auth/sso/callback?code&state
  B->>S: GET callback (binding cookie)
  S->>S: pop pending(state), check binding digest (single use)
  S->>K: POST token_endpoint (code, verifier, client auth)
  K-->>S: id_token (+ access_token)
  S->>S: verify JWS (JWKS, refresh once on unknown kid), iss/aud/azp/exp/iat/nonce/at_hash
  S->>S: map claims → username, e-mail, groups, MFA decision
  S->>U: sso_upsert: match (iss,sub) → update | first login → create (or conflict)
  S->>S: login_user (new session id, auth_time, sid, id_token server-side)
  S-->>B: 200 page with meta refresh to next + Set-Cookie session (Strict)
```

- The pre-login cookie is `SameSite=Lax` (it must come back on the cross-site redirect). It
  only carries a random binding secret; the server stores its SHA-256. The session cookie
  stays `Strict`. The callback therefore answers with a same-site meta refresh rather than a
  redirect, so the Strict cookie is sent on the next navigation.
- `next` goes through the same `safe_next` as the local login (no open redirect).
- Linking rules: (issuer, `sub`) match first; a first SSO login whose e-mail belongs to a
  local account is refused (`email-local`), unless `link_existing_by_email` and the IdP says
  the e-mail is verified. Linking clears the local password and pending links.
- Groups: every mapping target plus `default_groups` is "managed" and recomputed; other
  groups (added locally) are kept. A local **disable** always wins over the IdP.
- Throttling: callback failures count per client address (`sso-ip:<ip>`) in the same lockout
  as the password login.

### 11.4 Second factor delegation

`mfa: idp-or-local` skips the local TOTP step when `acr ∈ required_acr` or
`amr ∩ mfa_amr ≠ ∅`; otherwise the local policy (C-13) runs after the IdP. `idp` always
skips it (and refuses tokens without a required `acr`); `local` never skips it. In every
mode the user enters at most one second factor per IdP-backed login, unless the
administrator chose `local`. Sensitive account actions need `auth_time` newer than
`reauth_max_age_seconds`, or a forced re-authentication (`prompt=login`, `max_age=0`,
`auth_time` checked against the pending login).

### 11.5 Logout

```mermaid
sequenceDiagram
  participant B as Browser
  participant S as local-ai-chat.service
  participant K as IdP
  Note over B,S: RP-initiated
  B->>S: POST /_auth/logout (CSRF)
  S->>S: destroy session, keep id_token under a one-time handle (120 s)
  S-->>B: 200 meta refresh → /_auth/sso/logout?h=…
  B->>S: GET /_auth/sso/logout?h=…
  S-->>B: 303 end_session_endpoint?id_token_hint&post_logout_redirect_uri=/_auth/login
  Note over K,S: Back-channel (OIDC Back-Channel Logout 1.0)
  K->>S: POST /_auth/sso/backchannel-logout logout_token=JWT
  S->>S: verify JWS, iss/aud/iat, events, no nonce, jti not replayed
  S->>S: destroy sessions with this (issuer, sid) — or all of (issuer, sub)
  S-->>K: 200 (400 invalid_request on any failure)
```

The CSP `form-action 'self'` forbids a form POST that redirects to the IdP, hence the
one-time handle. Sessions and their SSO index live **in memory** (as before): a restart ends
every session, so nothing can be missed by a back-channel logout received during a restart.
The ID token is kept in the server-side session only when RP-initiated logout is on.

### 11.6 Pull synchronization

```mermaid
sequenceDiagram
  participant T as sync loop (service lifespan) / CLI / console
  participant K as Keycloak admin API
  participant U as users.json
  T->>K: client_credentials (local-ai-sync)
  loop every SSO account of this issuer
    T->>K: GET /users/{sub}, /users/{sub}/groups, role mappings
  end
  T->>T: safety stop if disables > max(5, ratio × accounts)
  T->>U: sso_apply_remote (one transaction): disable / re-enable / update
  T->>T: audit each change, write sso-sync.json
```

A deleted (404) or disabled user is disabled locally with `idp_disabled`. That cuts the
browser session at the next request, the gateway identity and the personal tokens, because
every path re-reads the store (C-8). Errors never disable anyone. The loop runs inside
`local-ai-chat.service`, which already holds the IdP settings and the store lock, instead of
a separate timer unit. The interval is checked every minute.

### 11.7 Configuration, IaC and audit

`sso.yaml` and the two secret files (§2 of the operator guide) are the only state. The
console, the CLI and Ansible write the same files, so there is no console-only state (C-16),
and the secrets come from Ansible Vault (C-17). The console page and the credentials page
show whether a secret is set, never its value. Every settings change (the changed keys and
the secret actions `replaced`/`kept`/`cleared`), every SSO login or refusal (with a reason
code), link, unlink, back-channel logout and sync change is audited. Tokens, codes and
secrets are never logged, audited or rendered.

### 11.8 Risks and mitigations

| Risk | Mitigation |
|---|---|
| Account takeover through an IdP e-mail | Match on (issuer, `sub`); e-mail linking only when explicitly enabled and `email_verified`; conflicts refused and audited |
| Token substitution, replay, CSRF on the callback | PKCE S256, single-use `state` bound to the browser, `nonce`, `at_hash`, `azp`, short `iat` window |
| Algorithm confusion | Allow-list of asymmetric algorithms, key type checked against `alg`, no `none`/HS*, `crit` refused |
| Key rotation | JWKS refreshed on unknown `kid`, rate-limited (a forged `kid` cannot make the server hammer the IdP) |
| IdP outage | Existing sessions continue; local login (or break-glass accounts) still works; documented break-glass procedure |
| Locked out by configuration | Invalid `sso.yaml` disables SSO only; `allow_local_login: false` requires a break-glass user; the CLI can always switch back |
| User removed at the IdP keeps access | `jit+pull` bounds the delay (default 15 min); without it, documented: the IdP refuses new sign-ins, but personal tokens remain until an admin acts |
| Mass disable by a misconfigured sync | Safety stop; IdP errors change nothing |
| Back-channel logout lost | Sessions are in memory and bounded by idle and absolute timeouts |
| Tokens leaking | Never in cookies, pages, logs or audit; the ID token is held server-side only for RP-initiated logout |
| Third-party front ends bypassing policy | They keep trusting the chat service only (C-2); pointing them at the IdP directly remains rejected |

Not implemented: SCIM push, SSO for console admins, a pull adapter other than Keycloak,
persistence of sessions across restarts.
