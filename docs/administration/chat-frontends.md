# Chat front ends: Open WebUI and LibreChat

| | |
|---|---|
| Audience | Operators of the web chat |
| Applies to | `chat.frontend: openwebui` or `chat.frontend: librechat` |
| Design | [web-chat.md](../architecture/web-chat.md) §7.2, §7.3 |
| Research | [chat-frontends.md](../research/chat-frontends.md) (versions, digests, sources) |
| Verified | 2026-12-15 (Open WebUI 0.14.0, LibreChat 0.8.9, MongoDB 8.0.20) |

Both front ends are optional alternatives to the built-in chat UI. Whichever you choose,
**accounts, passwords, two-factor authentication and sessions stay in local-ai**: users sign
in on the chat service's page (`/_auth/login`), and Caddy asks the chat service
(`forward_auth`) before any request reaches the front end. The front end never sees a
password. Two-factor authentication (TOTP) is enforced by `local-ai-chat.service` before it
lets a request through, so it applies to Open WebUI and LibreChat with nothing to configure.

## 1. What is installed

| | Open WebUI | LibreChat |
|---|---|---|
| Units | `local-ai-openwebui.service` | `local-ai-librechat-mongodb.service`, `local-ai-librechat.service` (requires MongoDB) |
| Containers | `local-ai-openwebui` | `local-ai-librechat-mongodb`, `local-ai-librechat` |
| Images (by digest) | `ghcr.io/open-webui/open-webui` v0.14.0-slim | `ghcr.io/librechat-ai/librechat` v0.8.9, `docker.io/library/mongo` 8.0.20 |
| Listens on | `chat.bind:chat.frontend_port` (127.0.0.1:8092) | LibreChat 127.0.0.1:8092; MongoDB 127.0.0.1:8093 (`frontend_port + 1`) |
| Network | host namespace (reaches the loopback-only API front) | LibreChat: host namespace; MongoDB: its own bridge namespace, published on loopback |
| Configuration | `/etc/local-ai/chat/openwebui/openwebui.env` (0600) | `/etc/local-ai/chat/librechat/{librechat.env,mongodb.env}` (0600), `librechat.yaml` (0644, no secret) |
| Secrets | `/etc/local-ai/chat/openwebui/secrets/` (0600) | `/etc/local-ai/chat/librechat/secrets/` (0600) |
| Data | `/var/lib/local-ai/chat/openwebui/` (SQLite, uploads) | `/var/lib/local-ai/chat/librechat/{mongodb,uploads,images,logs,ca}` |
| Gateway token | client `chat-gateway-openwebui`, header `X-OpenWebUI-User-Email` | client `chat-gateway-librechat`, header `X-Local-AI-User` |
| Login | trusted headers from the chat service | OpenID Connect against the chat service (`/_auth/oidc`) |

The container engine is podman, else docker (`chat.container_engine`). Images are pulled
**by digest** during the install; the units run with `--pull never`, so nothing is ever
pulled implicitly. Every secret is generated at install (`secrets.token_hex`) and reaches the
container through `--env-file`: it never appears on a command line, in `systemctl status`
or in the install log.

The pinned images, the versions and their verification date live in
`config/chat-frontends.toml`.

## 2. Install, verify, remove

The front end is chosen in the installer (`--chat openwebui|librechat`) or with
`local-ai chat setup --frontend openwebui|librechat`. The plan shows the images, ports and files before anything changes;
every step is transactional (a failure rolls back files, units, the pulled images and the
gateway token).

`verify` (run at the end of the setup, or by `local-ai doctor`) checks:

1. the containers are running;
2. the front end's health endpoint on loopback (`/health`);
3. its own login is disabled (Open WebUI `/api/config`: trusted header on, sign-up and login
   form off; LibreChat `/api/config`: e-mail login and registration off, OpenID with auto
   redirect);
4. LibreChat only: the chat service publishes the OpenID provider with the expected issuer;
5. the **login gate**: a session-less request to the chat site (Caddy, loopback, chat TLS
   name) is redirected to `/_auth/login`;
6. the model list through the gateway token, as the first enabled chat user (a WARN when no
   user exists yet).

Removal (`local-ai chat uninstall [--keep-data]`; switching to another front end with
`chat setup --frontend` removes the old one with its data kept) stops and deletes the
units and containers, removes the images **this tool pulled** (an image that was already on
the host is left alone), revokes the gateway token and, for LibreChat, unregisters the
OpenID client. With `--keep-data` the data directories and the secrets are kept, so a later
reinstall finds the same conversations.

## 3. Accounts: what is mirrored

The console and `local-ai chat users` change the account store; the active front end is
then told (`sync_user`, best effort: an unreachable front end only produces a warning).

| Change | Open WebUI | LibreChat |
|---|---|---|
| New user | Created at first sign-in, role `user` | Created at first sign-in, role `USER` |
| Display name | Updated through the admin API | Refreshed from our `name` claim at the next sign-in |
| Disable | Role set to `pending` and sessions revoked; enable restores `user` | Not pushed (LibreChat's `ban-user` cannot be undone) |
| Delete | The Open WebUI account (and its chats) is deleted; every Open WebUI account whose e-mail is no longer in the store is deleted (reconciliation) | Not pushed (see below) |
| Groups | Mirrored as Open WebUI groups whose description is "Mirrored from the local-ai chat groups..." (created on demand, membership only; a group you created by hand in Open WebUI is never touched) | Not mirrored |

**Why what is not mirrored is still safe:** every browser request goes through Caddy's
`forward_auth`, and the chat service re-reads the account store at every request: a
disabled or deleted user has no way in, whatever the front end still believes. Every model
call goes through the API front, which also re-reads the store (C-8). For LibreChat, the
OpenID provider refuses disabled and unknown users too, and a deleted-then-recreated
username gets a new OpenID subject, which LibreChat refuses to attach to the old account
(the new user cannot sign in until the old account is purged, rather than inheriting its
history).

**Purging a deleted user's LibreChat data** (LibreChat requires every LibreChat process to
be stopped for this when Redis is not used):

```bash
sudo systemctl stop local-ai-librechat.service
sudo podman run --rm -it --network host --env-file /etc/local-ai/chat/librechat/librechat.env \
  --entrypoint npm "$(awk '/^ExecStart=/{print $NF}' /etc/systemd/system/local-ai-librechat.service)" \
  run delete-user -- user@example.org
sudo systemctl start local-ai-librechat.service
```

(Use `docker` instead of `podman` if that is your engine. The script asks for confirmation.)

## 4. Users' links: account page and guide

The chat service serves the users' own pages on the same host: `/_auth/account` (password,
two-factor authentication, personal API tokens, sign-out) and `/_auth/guide`.

* Open WebUI shows a dismissible banner with both links (`WEBUI_BANNERS`), and its
  "Sign out" lands on `/_auth/logout`, the chat service's sign-out confirmation page: its
  **Sign out** button ends the local-ai session (the sign-out itself is a POST with a CSRF
  token, so a link cannot log anyone out).
* LibreChat shows both links in its footer (`CUSTOM_FOOTER`); its logout goes through the
  OpenID end-session endpoint, which also lands on the `/_auth/logout` confirmation page.

## 5. Upgrades: bumping a pinned digest

1. Read the new release notes (breaking changes in authentication, environment variables,
   database migrations). Check the release date and the license (Open WebUI's branding
   clause).
2. Read the digest of the new tag from the registry (the index digest, not a
   platform-specific one), for example:
   `skopeo inspect --format '{{.Digest}}' docker://ghcr.io/open-webui/open-webui:v0.14.1-slim`
   or `docker buildx imagetools inspect ghcr.io/librechat-ai/librechat:v0.9.0`.
3. Update `image`/`tag`/`version`/`digest`/`source`/`verified` in
   `config/chat-frontends.toml`, and the research notes if a behavior changed.
4. Re-check the names this deployment relies on in the new source (Open WebUI `env.py`,
   `config.py`; LibreChat `.env.example`, `openidStrategy.js`): see
   [the research](../research/chat-frontends.md).
5. Run the unit tests and `pytest -m integration tests/integration/test_chat_frontends.py`
   (pulls the new images and proves login, gate and gateway again).
6. Back up (§6), then `local-ai chat setup` on the server (after updating the installed
   package): the new image is pulled, the unit
   is rewritten and the service restarted. Front ends migrate their own database at start.
   Rolling back = pin the previous digest and re-run the setup, **after restoring the
   backup** if the new version migrated the database.

## 6. Backup and restore

Stop the front end for a consistent copy, then back up its data directory and its
`/etc/local-ai/chat/<frontend>/` directory (the secrets are needed: LibreChat encrypts
stored credentials with `CREDS_KEY`/`CREDS_IV`).

```bash
sudo systemctl stop local-ai-openwebui.service          # or local-ai-librechat*.service
sudo tar -C / -czf chat-frontend-$(date +%F).tgz \
  var/lib/local-ai/chat/openwebui etc/local-ai/chat/openwebui
sudo systemctl start local-ai-openwebui.service
```

For LibreChat, `mongodump` through the MongoDB container is an alternative that does not
need a stop. The account store (`/etc/local-ai/chat/users.json`) is backed up with the rest
of `/etc/local-ai` by `local-ai backup`.

## 7. License notes

* **Open WebUI**: Open WebUI License, i.e. BSD-3-Clause plus a branding clause (since v0.6.6).
  You may not remove or alter the "Open WebUI" name, logo or other branding unless the
  deployment has **50 or fewer end users in any rolling 30-day window**, you have written
  permission, or an enterprise license. local-ai does not alter the branding (the banner is
  an Open WebUI feature, not a rebranding). Not an OSI-approved license: check it with your
  legal team for commercial use.
* **LibreChat**: MIT.
* **MongoDB Community Server**: SSPL-1.0. Running it unmodified as LibreChat's database is
  fine; offering MongoDB itself as a service to third parties is what the SSPL targets.

## 8. Limitations

* **Loopback is trusted.** The front ends listen on 127.0.0.1 and believe the identity
  headers (Open WebUI) they receive. A local process on the server can therefore reach them
  directly and claim any identity, including Open WebUI's service admin if it knows its
  random address (`/etc/local-ai/chat/openwebui/admin-email`, readable only by the service
  user). Treat shell access to the server as administrative access. The API front still
  applies each user's model policy, and the gateway token is readable only by root and the
  service user.
* **LibreChat needs Caddy to sign in.** Its OpenID client refuses plain-HTTP issuers, so its
  server-side calls go through Caddy on loopback with the chat's TLS name. In `internal` TLS
  mode the installer copies Caddy's root certificate for the container; if Caddy had not
  started yet, re-run `local-ai chat setup` once it has. With a `provided` certificate from a
  private CA, put the CA bundle in `/etc/local-ai/chat/librechat/extra-ca.pem` and re-run the
  setup.
* **One LibreChat process.** The OpenID provider keeps codes in memory and LibreChat runs
  without Redis (`SCHEDULES_SINGLE_PROCESS=true`); neither can be scaled out as is.
* LibreChat conversation search (Meilisearch) and file search (RAG API) are not installed.
  Open WebUI's slim image has no local embedding model: document upload works, retrieval
  over documents needs an embedding endpoint (not configured).
* A user's Open WebUI or LibreChat session cookie outlives a local-ai sign-out, but it is
  useless without a valid local-ai session (`forward_auth`), and Open WebUI additionally
  refuses a session whose e-mail differs from the forwarded one.
