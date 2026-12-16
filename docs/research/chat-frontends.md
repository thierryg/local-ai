# Third-party chat front ends (Open WebUI, LibreChat): research for the web chat

**Status:** research for the web chat feature (`docs/architecture/web-chat.md` §7.2, §7.3).
**Accessed / verified:** 2026-12-15.
**Scope:** the two third-party browser UIs the installer can deploy behind the chat service:
release, image and digest, license, and above all **how each one can be made to trust our
login** (decision C-2: `local-ai-chat.service` owns the login; Caddy `forward_auth`).

**Method.** Release tags and dates come from the GitHub REST API (`/releases`); image
digests from the registries' manifest API (`docker-content-digest` of the tag, read
anonymously); configuration names from the projects' **source at the pinned tag**
(`raw.githubusercontent.com/<repo>/<tag>/...`), cross-checked with the official docs. Every
behavior the deployment depends on was then **exercised** with the pinned images in
disposable containers (`tests/integration/test_chat_frontends.py`, 2026-12-15, docker 25.0.3).

**Confidence:** **H** read in a primary source *and* exercised; **M** read in a primary
source only; **L** secondary or inferred. Anything not confirmed is marked **unverified**.

---

## 1. Summary

| | Open WebUI | LibreChat |
|---|---|---|
| Pinned release | v0.14.0 (2026-12-07T23:23:39Z) [H] | v0.8.9 (2026-11-17T14:25:11Z; every release is flagged *pre-release*, `releases/latest` is 404) [H] |
| Image | `ghcr.io/open-webui/open-webui:v0.14.0-slim` | `ghcr.io/librechat-ai/librechat:v0.8.9` (+ `docker.io/library/mongo:8.0.20`) |
| Digest (OCI index, amd64 + arm64) | `sha256:a1f53f3eef2c36ea9881940691eeed6a99fea48288485b78a8d3eba860814a1e` [H] | `sha256:4a3967a47031c1fdba8302a6a341be7671101e40b617f7934ba25aac69fcea2b`; mongo `sha256:098862b1339f031900ca66cf8fef799e616d6324fa41b9a263f2ec899552c1ef` [H] |
| Size (pulled, amd64) | 668 MB (0.22 GB compressed; full image 1.5 GB compressed) | 2.72 GB + MongoDB 953 MB |
| License | Open WebUI License = BSD-3-Clause + **branding clause** (since v0.6.6) [H] | MIT (GitHub API `spdx_id`) [H]; MongoDB: SSPL-1.0 |
| Our login, how | **Trusted headers** (`WEBUI_AUTH_TRUSTED_EMAIL_HEADER`) [H] | **No trusted-header mode** [H]. **OpenID Connect** against a minimal provider in `local-ai-chat.service` [H] |
| Sign-up / login form off | `ENABLE_SIGNUP=false`, `ENABLE_LOGIN_FORM=false` [H] | `ALLOW_EMAIL_LOGIN=false`, `ALLOW_REGISTRATION=false`, `OPENID_AUTO_REDIRECT=true` [H] |
| New user role | `DEFAULT_USER_ROLE=user` (default `pending`) [H] | `USER` (OpenID-provisioned users) [H] |
| Identity to the API front | `ENABLE_FORWARD_USER_INFO_HEADERS=true` → `X-OpenWebUI-User-Email` [H] | custom endpoint `headers: {X-Local-AI-User: "{{LIBRECHAT_USER_USERNAME}}"}` [H] |
| Identity also on `GET /models` | yes [H] | yes [H] |

## 2. Open WebUI

### 2.1 Release, image, license

* v0.14.0 is the latest release (GitHub API, published 2026-12-07T23:23:39Z). Tags
  `v0.14.0` and `v0.14.0-slim` exist on ghcr.io; the digests above are OCI image indexes
  with `linux/amd64` and `linux/arm64` [H].
* **Slim variant chosen.** `Dockerfile` (`USE_SLIM=true`) installs `requirements-slim.lock`,
  skips the bundled sentence-transformers / Whisper models and the build toolchain
  ("Keep the slim runtime free of local document/audio processing tools"). The web chat
  reaches models only through the API front, so the local runtimes of the full image are
  unused attack surface. Consequence: no local embedding model (RAG over uploaded documents
  needs an embedding endpoint; not configured) [H].
* The container runs as root by default (`ARG UID=0`) and listens on `PORT` (8080) / `HOST`
  (`0.0.0.0`) from `backend/start.sh`; healthcheck `GET /health` → `{"status": true}` [H].
  It starts with `--cap-drop ALL --security-opt no-new-privileges` [H, exercised].
* License (`LICENSE` at v0.14.0, clause 4): branding ("Open WebUI" name, logo...) may not be
  altered or removed, except for deployments with **≤ 50 end users in any rolling 30-day
  window**, with written permission, or with an enterprise license. Not OSI-approved
  (`docs/research/clients.md` row "Open WebUI") [H]. We do not alter the branding.

### 2.2 Trusted-header login (source: `backend/open_webui/env.py`, `routers/auths.py`, `utils/auth.py`)

* `WEBUI_AUTH_TRUSTED_EMAIL_HEADER`, `WEBUI_AUTH_TRUSTED_NAME_HEADER` (also `..._GROUPS_HEADER`,
  `..._ROLE_HEADER`, unused here) [H].
* `POST /api/v1/auths/signin` with the e-mail header: the user is looked up by e-mail and,
  if missing, created through `signup_handler` (which does **not** check `ENABLE_SIGNUP`)
  with role `ui.default_user_role`. Without the header: HTTP 400 [H].
* **Every authenticated request** compares the session's user e-mail with the trusted
  header and answers 401 `User mismatch` when they differ (`get_current_user`) [H]. A
  browser that keeps an Open WebUI token after our session changed hands cannot use it.
* `ENABLE_PASSWORD_AUTH=false` must **not** be set: `signin` returns 403 before the
  trusted-header branch. With the header set, the password branch is never reached [H].
* `ENABLE_SIGNUP=false`, `ENABLE_LOGIN_FORM=false` (`/api/config` reports
  `auth_trusted_header: true`, `enable_signup: false`, `enable_login_form: false`) [H].
* **First admin.** `signup_handler` promotes the account to admin when it is the first one.
  `WEBUI_ADMIN_EMAIL` / `WEBUI_ADMIN_PASSWORD` create an admin at startup when no user
  exists (`main.py` lifespan) [H]. We create a service admin with a random address in a
  reserved domain (`admin-<random>@openwebui-admin.local-ai.invalid`), so a chat user can
  never be the first account; exercised: first chat user has role `user` [H].
* `WEBUI_AUTH_SIGNOUT_REDIRECT_URL`: where "Sign out" lands [H]. Set to `/_auth/logout`
  (the chat service's sign-out confirmation page; the sign-out itself is POST + CSRF).
* `WEBUI_BANNERS` (JSON list, `config.py` `BannerModel`) shows a dismissible banner with the
  links to `/_auth/account` and `/_auth/guide` [M: rendered content not inspected].
* `ENABLE_PERSISTENT_CONFIG=false`: environment values win at every start; settings edited
  in the admin UI do not persist [M].

### 2.3 Models and identity forwarding

* `ENABLE_OLLAMA_API=false`, `ENABLE_OPENAI_API=true`, `OPENAI_API_BASE_URL`,
  `OPENAI_API_KEY` (`config.py`) [H].
* `ENABLE_FORWARD_USER_INFO_HEADERS=true` sends `X-OpenWebUI-User-Name`, `-User-Id`,
  `-User-Email`, `-User-Role` (names configurable via `FORWARD_USER_INFO_HEADER_USER_*`) [H].
  Exercised: both `GET /models` and `POST /chat/completions` carry `X-OpenWebUI-User-Email`
  and the gateway token [H].
* `BYPASS_MODEL_ACCESS_CONTROL=true`: every user sees the connection's models; the per-user
  policy is enforced by the API front (C-4) [M].
* No user-level "direct connections" environment switch exists in v0.14.0 `config.py`
  (**unverified** whether users can add their own connections; the API front only accepts
  our gateway token anyway).

### 2.4 Offline, telemetry, data

* `OFFLINE_MODE=true` sets `HF_HUB_OFFLINE=1` and disables the version check (`env.py`) [H].
* The image already sets `SCARF_NO_ANALYTICS=true`, `DO_NOT_TRACK=true`,
  `ANONYMIZED_TELEMETRY=false` (Dockerfile); we set them again [H].
* Data: `DATA_DIR` (default `/app/backend/data`: SQLite `webui.db`, uploads, cache) [H].

### 2.5 Admin API used by `sync_user` (`routers/users.py`, `routers/groups.py`)

`GET /api/v1/users/all`, `POST /api/v1/users/{id}/update` (`role`, `name`),
`POST /api/v1/users/{id}/sessions/revoke`, `DELETE /api/v1/users/{id}`,
`GET /api/v1/groups/`, `POST /api/v1/groups/create`, `POST /api/v1/groups/id/{id}/users/add|remove`.
All admin-only; the primary admin cannot be modified by others [H, exercised].

## 3. LibreChat

### 3.1 Release, images, license

* v0.8.9 (2026-11-17T14:25:11Z). All LibreChat releases are flagged pre-release, so
  `/releases/latest` is 404; the version is the newest entry of `/releases` [H].
* Images: `docker-compose.yml` at v0.8.9 uses `registry.librechat.ai/librechat-ai/librechat-dev:latest`;
  `registry.librechat.ai` answers with ghcr.io's token realm for `librechat-ai/*`. The
  versioned tag `v0.8.9` exists on `ghcr.io/librechat-ai/librechat` (same digest as
  `latest` on 2026-12-15) [H]. The legacy `ghcr.io/danny-avila/*` repositories have no
  `v0.8.9` tag [H].
* Image: Node 24 alpine, `USER node` (uid 1000), `EXPOSE 3080`, `CMD npm run backend`;
  serves the built web client itself (no nginx needed) [H].
* MongoDB is required (`MONGO_URI`); the compose file pins `mongo:8.0.20` (AVX required on
  x86-64, LibreChat docs). Meilisearch (`SEARCH=false`) and the RAG API (no `RAG_API_URL`)
  are optional and not installed [H].
* License: MIT (GitHub API). MongoDB Community: SSPL-1.0 (used unmodified, not offered as a
  service) [H].

### 3.2 Authentication options (the decision)

Documented methods (librechat.ai "Authentication", `.env.example` v0.8.9): e-mail/password,
LDAP (through the e-mail form), OAuth2 social logins, **OpenID Connect**, SAML, passkeys.
There is **no trusted-header / reverse-proxy / remote-user authentication** (none in the docs
page, none in `.env.example`; the only "trusted header" is `TRUST_TENANT_HEADER`, for tenancy)
[H].

| Option | Keeps C-2? | Assessment |
|---|---|---|
| Trusted header | — | Does not exist |
| Accounts provisioned with `npm run create-user`, user types a LibreChat password | **No**: a second login and a second password store | Rejected |
| Server-side login on the user's behalf, injecting LibreChat's refresh cookie | Yes | **Undocumented hack** (internal cookie and token formats): rejected |
| **OpenID Connect against our own provider** | **Yes** | Documented path. `OPENID_AUTO_REDIRECT=true` "bypass[es] the login form completely"; e-mail login and registration off. Chosen |
| SAML against our own provider | Yes | Heavier (XML signatures) for no gain |

Constraints of the chosen option, read in `api/strategies/openidStrategy.js` and
`packages/api/src/auth/openid.ts` at v0.8.9 [H]:

* The client is `openid-client` 6.x without `allowInsecureRequests`: **the issuer must be
  https** and reachable from the container (discovery, token, userinfo, JWKS). Our issuer is
  `https://<chat name>[:port]/_auth/oidc` through Caddy; the container maps the name to
  127.0.0.1 (`--add-host`) and trusts Caddy's internal CA (`NODE_EXTRA_CA_CERTS`) [H].
* Code flow; `OPENID_USE_PKCE=true` adds S256 PKCE; with a client secret the token endpoint
  auth is the library default (`client_secret_basic`) [H].
* Users are found by `openidId` (= `sub`), then by e-mail; an e-mail match whose stored
  `openidId` differs is **refused** ("Rejected email fallback"). OpenID-provisioned users get
  role `USER` [H]. Our `sub` is derived from username **and** creation time, so a recreated
  username cannot inherit an old account.
* `OPENID_USERNAME_CLAIM`, `OPENID_NAME_CLAIM`, `OPENID_EMAIL_CLAIM` select claims; the
  profile is refreshed at each login [M].
* `OPENID_USE_END_SESSION_ENDPOINT=true`: logout goes to the provider's
  `end_session_endpoint` (ours redirects to the `/_auth/logout` confirmation page) [M].

### 3.3 Models and identity forwarding

* `librechat.yaml` `endpoints.custom[]`: `apiKey` supports `${ENV}`; `headers` support
  `{{LIBRECHAT_USER_*}}` placeholders for `id, name, username, email, ...`
  (`packages/api/src/utils/env.ts` `ALLOWED_USER_FIELDS`) [H]. `models.default` needs at
  least one entry (`config.ts` zod schema); `fetch: true` lists `/models` [H].
* Exercised: `GET /models` and the chat completion both carry `Authorization: Bearer
  <gateway token>` and `X-Local-AI-User: alice` [H].
* `ENDPOINTS=custom` hides the built-in providers [M].

### 3.4 Other findings

* Chat routes refuse non-browser `User-Agent`s with `Illegal request` (`uaParser`
  middleware) [H]. Irrelevant for browsers; scripts must send a browser UA.
* Without Redis the scheduler refuses to arm unless `SCHEDULES_SINGLE_PROCESS=true`
  (startup error otherwise) [H]. We run one process: set.
* `CHECK_BALANCE` is deprecated in favor of `balance:` in `librechat.yaml` [H].
* `/health` → 200 `OK`; `/api/config` exposes `emailLoginEnabled`, `registrationEnabled`,
  `openidLoginEnabled`, `openidAutoRedirect` (`api/server/routes/config.js`) [H].
* User management scripts: `create-user`, `ban-user <email> <minutes>`, `delete-user`
  (interactive; **requires every LibreChat process stopped** when Redis is not used),
  `list-users` (`package.json`, `config/*.js`) [H]. No "unban" script [M].

## 4. Open questions and unverified items

* Open WebUI: whether users can add personal "direct connections" in v0.14.0 without an
  environment switch (**unverified**; harmless for model access, which needs our token).
* Open WebUI banner markdown rendering (**unverified** visually).
* LibreChat behind Caddy with a **provided** certificate from a private CA: the operator must
  drop the CA bundle at `/etc/local-ai/chat/librechat/extra-ca.pem` (not exercised).
* Neither UI was driven with a real browser (pages, websockets); the integration tests use
  their HTTP APIs.

## Sources

| # | Publisher | Title | URL | Type | Date / version |
|---|---|---|---|---|---|
| 1 | GitHub API | open-webui/open-webui releases | https://api.github.com/repos/open-webui/open-webui/releases | API | v0.14.0, 2026-12-07 |
| 2 | GitHub | Open WebUI `env.py` | https://github.com/open-webui/open-webui/blob/v0.14.0/backend/open_webui/env.py | Source | v0.14.0 |
| 3 | GitHub | Open WebUI `config.py` | https://github.com/open-webui/open-webui/blob/v0.14.0/backend/open_webui/config.py | Source | v0.14.0 |
| 4 | GitHub | Open WebUI `routers/auths.py` | https://github.com/open-webui/open-webui/blob/v0.14.0/backend/open_webui/routers/auths.py | Source | v0.14.0 |
| 5 | GitHub | Open WebUI `utils/auth.py` | https://github.com/open-webui/open-webui/blob/v0.14.0/backend/open_webui/utils/auth.py | Source | v0.14.0 |
| 6 | GitHub | Open WebUI `routers/users.py`, `routers/groups.py` | https://github.com/open-webui/open-webui/tree/v0.14.0/backend/open_webui/routers | Source | v0.14.0 |
| 7 | GitHub | Open WebUI `Dockerfile`, `backend/start.sh` | https://github.com/open-webui/open-webui/blob/v0.14.0/Dockerfile | Source | v0.14.0 |
| 8 | GitHub | Open WebUI `LICENSE` | https://github.com/open-webui/open-webui/blob/v0.14.0/LICENSE | License | v0.14.0 |
| 9 | Open WebUI | Environment variable configuration | https://docs.openwebui.com/reference/env-configuration/ | Official docs | n/a |
| 10 | ghcr.io | open-webui/open-webui manifests `v0.14.0-slim` | https://ghcr.io/v2/open-webui/open-webui/manifests/v0.14.0-slim | Registry API | 2026-12-15 |
| 11 | GitHub API | LibreChat-AI/LibreChat releases, license | https://api.github.com/repos/LibreChat-AI/LibreChat/releases | API | v0.8.9, 2026-11-17 |
| 12 | GitHub | LibreChat `.env.example` | https://github.com/LibreChat-AI/LibreChat/blob/v0.8.9/.env.example | Source | v0.8.9 |
| 13 | GitHub | LibreChat `librechat.example.yaml` | https://github.com/LibreChat-AI/LibreChat/blob/v0.8.9/librechat.example.yaml | Source | v0.8.9 |
| 14 | GitHub | LibreChat `docker-compose.yml`, `Dockerfile` | https://github.com/LibreChat-AI/LibreChat/blob/v0.8.9/docker-compose.yml | Source | v0.8.9 |
| 15 | GitHub | LibreChat `api/strategies/openidStrategy.js` | https://github.com/LibreChat-AI/LibreChat/blob/v0.8.9/api/strategies/openidStrategy.js | Source | v0.8.9 |
| 16 | GitHub | LibreChat `packages/api/src/auth/openid.ts` | https://github.com/LibreChat-AI/LibreChat/blob/v0.8.9/packages/api/src/auth/openid.ts | Source | v0.8.9 |
| 17 | GitHub | LibreChat `packages/api/src/utils/env.ts` (header placeholders) | https://github.com/LibreChat-AI/LibreChat/blob/v0.8.9/packages/api/src/utils/env.ts | Source | v0.8.9 |
| 18 | GitHub | LibreChat `api/server/routes/config.js`, `api/server/index.js` | https://github.com/LibreChat-AI/LibreChat/blob/v0.8.9/api/server/routes/config.js | Source | v0.8.9 |
| 19 | GitHub | LibreChat `config/delete-user.js`, `config/ban-user.js` | https://github.com/LibreChat-AI/LibreChat/tree/v0.8.9/config | Source | v0.8.9 |
| 20 | LibreChat | Authentication | https://www.librechat.ai/docs/configuration/authentication | Official docs | accessed 2026-12-15 |
| 21 | LibreChat | OAuth2 and OpenID Connect | https://www.librechat.ai/docs/configuration/authentication/OAuth2-OIDC | Official docs | accessed 2026-12-15 |
| 22 | LibreChat | Docker | https://www.librechat.ai/docs/local/docker | Official docs | accessed 2026-12-15 |
| 23 | ghcr.io | librechat-ai/librechat manifests `v0.8.9` | https://ghcr.io/v2/librechat-ai/librechat/manifests/v0.8.9 | Registry API | 2026-12-15 |
| 24 | Docker Hub | library/mongo manifests `8.0.20` | https://registry-1.docker.io/v2/library/mongo/manifests/8.0.20 | Registry API | 2026-12-15 |
| 25 | local-ai | Integration test run (pinned images, docker 25.0.3) | `tests/integration/test_chat_frontends.py` | Test | 2026-12-15, 2 passed |
