# Single sign-on for chat users (OpenID Connect, Keycloak)

`local-ai-chat.service` can sign chat users in through an external OpenID Connect identity
provider (IdP). Keycloak is the reference IdP and is tested end to end
(`tests/integration/test_sso_keycloak.py`, Keycloak 26.8.3). Other providers are expected to
work when they follow OpenID Connect Core and Discovery. Facts about them below are marked
*unverified*.

**Defaults:** SSO is **off**, and local accounts stay the default. Turning SSO on adds a
**Sign in with ...** button. The local form stays available unless
`allow_local_login: false`, and even then the **break-glass** accounts still work. Design
and threat analysis: [architecture §11](../architecture/web-chat.md#11-single-sign-on-sso--iam-implementation).

## 1. What it does

| Feature | Behavior |
|---|---|
| Login | Authorization code flow with PKCE S256. `state` and `nonce` are single-use and bound to the browser by a short-lived pre-login cookie. Callback: `/_auth/sso/callback` |
| ID token checks | Signature RS/PS/ES 256/384/512 only (`none` and HS* always refused; RSA keys of at least 2048 bits). Checks `iss`, `aud`, `azp`, `exp`, `iat` (at most 10 minutes old), `nonce` and `at_hash`, with `clock_skew_seconds`. JWKS cached and refreshed once on an unknown `kid` (at most once a minute) |
| Accounts | Just-in-time creation and update, matched on (issuer, `sub`) and stored as `external_id = "<issuer>#<sub>"`. An SSO account has no local password |
| Existing local account with the same e-mail | Refused and audited (`email-local`), unless `link_existing_by_email: true` (verified e-mail only). An administrator can link explicitly from the console or the CLI |
| Groups | `group_mapping` turns IdP groups (leading `/` ignored) and roles (`role:<name>`) into local groups. Mapped groups are recomputed at each sign-in; groups added by hand are kept. Unmapped users are refused unless `allow_unmapped` or `default_groups` is set |
| 2FA | `mfa: idp-or-local` (default), `idp` or `local`. The second factor is never asked twice ([§5](#5-second-factor)) |
| Logout | Local logout, plus optional RP-initiated logout (`id_token_hint`, return to the login page). OpenID Connect Back-Channel Logout 1.0 at `/_auth/sso/backchannel-logout` |
| Lifecycle | `provisioning: jit+pull` with the Keycloak adapter: periodic pull through the admin API disables locally the accounts deleted or disabled at the IdP |
| Audit | Every SSO sign-in, refusal, link, unlink, settings change and sync change goes to the chat or console audit log. Tokens, codes and secrets never do |

## 2. Files

| Path | Mode | Content |
|---|---|---|
| `/etc/local-ai/chat/sso.yaml` | 0640 `local-ai` | Settings under the key `sso:`. Written by the console, `local-ai chat sso set` or Ansible. Overrides `chat.sso` of `config.yaml` key by key. Re-read on change, so no restart is needed. An **invalid file disables SSO** (local login unaffected); the console and `chat sso status` show the error |
| `/etc/local-ai/secrets/chat-sso-client-secret` | 0600 | Client secret of the chat's OIDC client (write-only in the console) |
| `/etc/local-ai/secrets/chat-sso-sync-secret` | 0600 | Client secret of the service account used by the pull sync (only with `jit+pull`) |
| `/var/lib/local-ai/chat/sso-sync.json` | 0640 | Last synchronization report (no secrets, no tokens) |

Secrets are read at each use, so rotating a file needs no restart. With Ansible, both secrets
come from Ansible Vault (decision C-17).

## 3. Keycloak, step by step

Tested with Keycloak 26.8.3. Menu names can differ between versions.

1. **Realm**: use the realm of your users (for example `acme`). The issuer is
   `https://<keycloak host>/realms/acme`.
2. **Chat client**: go to *Clients*, then *Create client*:
   - type *OpenID Connect*, client ID `local-ai-chat`;
   - *Client authentication* **on** (confidential client), *Standard flow* on; *Direct access
     grants* and *Implicit* off;
   - *Valid redirect URIs*: `https://<chat host>/_auth/sso/callback` (copy it from the console
     page);
   - *Valid post logout redirect URIs*: `https://<chat host>/_auth/login`;
   - *Advanced*, then *Proof Key for Code Exchange Code Challenge Method*: `S256`;
   - *Logout settings*: front-channel logout **off**; *Backchannel logout URL*
     `https://<chat host>/_auth/sso/backchannel-logout`; *Backchannel logout session
     required* **on**. Keycloak must be able to reach this URL;
   - *Credentials*: copy the client secret.
3. **Groups in the ID token**: in the client's dedicated scope, *Add mapper*, *By
   configuration*, *Group Membership*, token claim name `groups`, *Add to ID token* on. Turn
   *Full group path* on or off as you like: the chat ignores a leading `/`, but nested
   groups then appear as `parent/child`.
4. **Roles (optional)**: Keycloak puts realm roles in the access token only by default. To map
   roles, add a *User Realm Role* mapper with claim name `realm_access.roles`, *Add to ID
   token* on, and set `roles_claim: realm_access.roles`.
5. **Users**: an e-mail is required, and *Email verified* must be on (or set
   `require_email_verified: false`, which is not recommended).
6. **Pull sync (optional)**: create a second client `local-ai-sync` with *Client
   authentication* on, *Service accounts roles* on, and every flow off. Then:
   - in *Service accounts roles*, assign the `realm-management` roles `view-users` and
     `view-clients` (`view-clients` is only needed to map client roles);
   - **Keycloak 26.8.2 and later**: in *Client scopes*, add the `kc-admin-api` scope as a
     **Default** scope. Without it, the admin API answers 401 (the log says "Expected
     audience not available in the token");
   - copy its client secret.
7. **Chat side**: use the console or the CLI.

```bash
install -m 0600 /dev/stdin /root/chat-sso-secret <<<'<client secret>'
install -m 0600 /dev/stdin /root/chat-sync-secret <<<'<sync client secret>'
local-ai chat sso set enabled=true issuer=https://kc.example.org/realms/acme \
  client_id=local-ai-chat display_name=Acme \
  'group_mapping={staff: [chat-users], role:power: [power-users]}' \
  provisioning=jit+pull sync.adapter=keycloak sync.client_id=local-ai-sync \
  --client-secret-file /root/chat-sso-secret --sync-secret-file /root/chat-sync-secret
shred -u /root/chat-sso-secret /root/chat-sync-secret
local-ai chat sso test      # discovery + keys
local-ai chat sso status    # settings (no secret), SSO accounts, last sync
```

`set` takes `KEY=VALUE` pairs, with nested keys written `sync.realm` or `logout.backchannel`
and values parsed as YAML. `--unset KEY` returns a key to its default. The whole result is
validated before anything is written.

The local groups named in the mapping must exist (`local-ai chat groups create ...`). The
preview (`local-ai chat sso preview claims.json`, or the console) lists the missing ones.

## 4. Settings reference (`sso:`)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Master switch |
| `issuer`, `client_id` | — | Required when enabled. `https` only; `allow_insecure_loopback: true` accepts `http://127.0.0.1` or `localhost` for tests |
| `client_secret_file`, `client_auth` | default path, `client_secret_basic` | Also `client_secret_post`, or `none` (public client, PKCE only) |
| `scopes` | `[openid, email, profile]` | Must contain `openid` |
| `display_name` | `SSO` | Button label |
| `base_url` | empty | Public chat URL used for the redirect URI. Empty means it is taken from the request, behind the console's Host allow-list |
| `username_claim`, `email_claim`, `given_name_claim`, `family_name_claim` | standard claims | Claim names |
| `groups_claim`, `roles_claim` | `groups`, empty | Dotted paths are accepted (`realm_access.roles`) |
| `require_email_verified` | `true` | Refuse the sign-in without `email_verified: true` |
| `group_mapping` | `{}` | `{idp-group or role:<name>: [local groups]}` |
| `default_groups`, `allow_unmapped` | `[]`, `false` | What users who match no line get |
| `link_existing_by_email` | `false` | Link to a local account with the same verified e-mail at first sign-in |
| `allow_local_login`, `break_glass_users` | `true`, `[]` | At least one break-glass account is required when local login is off |
| `mfa`, `required_acr`, `mfa_amr`, `request_acr_values` | `idp-or-local`, `[]`, `[mfa, otp, hwk]`, `false` | See §5 |
| `provisioning` | `jit` | `jit` or `jit+pull` |
| `sync.adapter`, `sync.client_id`, `sync.client_secret_file`, `sync.admin_url`, `sync.realm`, `sync.interval_minutes`, `sync.max_disable_ratio` | `none`, —, default path, derived, derived, `15`, `0.5` | Pull sync. The admin URL is derived from a Keycloak issuer `<base>/realms/<realm>` |
| `logout.rp_initiated`, `logout.backchannel` | `true`, `true` | Logout features |
| `userinfo` | `false` | Also read the userinfo endpoint (its `sub` must match) |
| `clock_skew_seconds`, `http_timeout_seconds`, `ca_file` | `60`, `10`, none | `ca_file` is a PEM bundle for a private CA. TLS is always verified |
| `allowed_algs`, `reauth_max_age_seconds`, `login_timeout_seconds` | RS/PS/ES, `600`, `600` | |

## 5. Second factor

- **`idp-or-local`**: the local TOTP step is skipped when the ID token asserts strong
  authentication, meaning `acr` is in `required_acr` or `amr` contains a value of
  `mfa_amr`. Otherwise the local 2FA policy (C-13) applies after the IdP.
- **`idp`**: the local TOTP step is always skipped. If `required_acr` is set, a token without
  one of those values is refused (`mfa-not-asserted`), and `request_acr_values: true` asks
  the IdP for it.
- **`local`**: the IdP's claims are ignored for 2FA.

*Unverified*: Keycloak's `acr` values depend on the configured authentication flows and
*Authentication Context Class Reference* mapping (Keycloak's defaults are `0`, `1` and `2`).
Keycloak adds `amr` only with an *Authentication Method Reference (AMR)* mapper. Check the
token in the console preview before you rely on `idp-or-local`.

**Sensitive actions** (personal token creation, turning 2FA off) need a recent sign-in. For
an SSO user this means within `reauth_max_age_seconds` of the IdP authentication
(`auth_time`). After that, the account page offers **sign in again with <display name>**, which sends
`prompt=login` and `max_age=0`.

## 6. Logout and sessions

- **Log out** ends the chat session. With `logout.rp_initiated`, the browser then goes to the
  IdP's `end_session_endpoint` with `id_token_hint` and comes back to `/_auth/login`.
  Because of the strict CSP, this goes through a one-time, two-minute handle
  (`/_auth/sso/logout?h=...`). The ID token is kept server-side in the session only for this
  purpose; it is never in a cookie or a page.
- **Back-channel logout**: the IdP POSTs a signed logout token. It is checked (signature,
  `iss`, `aud`, `iat`, the event claim, no `nonce`, `jti` single use) and every chat session
  of that IdP session (`sid`), or of that user (`sub`), ends. The answer is 200, or 400
  `invalid_request`.
- Sessions are in memory: a restart of the chat service ends them all.
- Disabling, deleting, linking or unlinking an account ends its sessions at the next request.

## 7. Pull synchronization (why and how)

Just-in-time provisioning alone never learns that a user left. With `jit+pull`, a task inside
`local-ai-chat.service` checks every minute whether `sync.interval_minutes` has elapsed. The
console's **Synchronize now** and `local-ai chat sso sync` run it on demand.

For each SSO account, the Keycloak adapter reads `GET /admin/realms/<realm>/users/<sub>`, its
groups and, when roles are mapped, its realm roles (or client roles). The result:

| IdP answer | Local result |
|---|---|
| 404 | Disabled (`idp_disabled`) |
| `enabled: false` | Disabled (`idp_disabled`) |
| enabled, after the IdP had disabled the account | Enabled again. An administrator's own **Disable** is never lifted |
| changed names, e-mail or mapped groups | Updated |
| error, timeout or bad credentials | Nothing changes; the error is in the report |

**Safety stop:** a run that would disable more than `max(5, max_disable_ratio × accounts)`
accounts changes nothing (for example, a wrong realm makes every user "not found").

*Why this mechanism:* SCIM is not built into Keycloak (*unverified* for future versions) and
would add an inbound provisioning endpoint to protect. A systemd timer would add installer
work, and the chat service already holds the IdP configuration and the account store lock.
The pull reuses both and needs only read rights (`view-users`).

*Delay:* a user deleted at the IdP keeps working until the next run (15 minutes by default),
including personal API tokens. Sign-in is refused at once by the IdP itself.

## 8. Generic OpenID Connect providers (unverified)

- **Entra ID / Azure AD**: the issuer is `https://login.microsoftonline.com/<tenant>/v2.0`.
  Groups come as object IDs unless configured otherwise, so map the IDs. The `email` claim
  may be missing or unverified, so check it with the preview. There is no pull adapter
  (`provisioning: jit`).
- **Okta, Authentik, Zitadel, Dex**: standard discovery. Add a groups claim to the ID token in
  the provider. RP-initiated and back-channel logout support varies.
- Any provider must publish `authorization_endpoint`, `token_endpoint` and `jwks_uri` on
  https, sign with RS/PS/ES, and support PKCE S256 (a discovery that lists methods without
  `S256` is refused).

## 9. Troubleshooting

| Symptom | Where to look | Likely cause |
|---|---|---|
| No SSO button | `local-ai chat sso status` (shows `error`) | `enabled: false`, or invalid `sso.yaml` (SSO is then off) |
| "Single sign-on failed" | chat audit `chat.sso.login failed reason=...` | `discovery-*`: wrong issuer or CA; `token-401-invalid_client`: secret; `token-400-invalid_grant`: redirect URI or a reused code; `id-token-*`: clock, audience, keys |
| "Your sign-in expired or was already used" | — | Back button, two tabs, sign-in slower than `login_timeout_seconds`, or cookies blocked |
| Refused, audit reason `email-not-verified` | IdP user | Verify the e-mail at the IdP |
| Refused, audit reason `unmapped` | preview with the user's claims | Group claim missing from the ID token, or not in `group_mapping` |
| "An account with your e-mail address already exists" (`email-local`) | chat user page | Link the local account (**Link to SSO identity**) |
| Back-channel logout does nothing | chat audit `chat.sso.backchannel_logout` | URL unreachable from the IdP, *session required* off (no `sid`), or clock skew |
| Sync `sync-token-401` / admin 401 | report, IdP log | Wrong sync secret, or (Keycloak 26.8.2 and later) the `kc-admin-api` scope is missing |
| Sync 403 | report | `view-users` not granted to the service account |
| Sync "safety stop" | report | Wrong realm or admin URL; fix it and run `chat sso sync` |

Too many failed callbacks from one address are throttled (HTTP 429, `Retry-After`).

## 10. Break-glass procedure (IdP unavailable)

1. Existing chat sessions continue until they expire; new SSO sign-ins fail.
2. If `allow_local_login` is `true`, local accounts sign in as usual.
3. Otherwise, a break-glass user opens `https://<chat host>/_auth/login?local=1` (the login
   page links to it as "Local account (administrators only)").
4. If no break-glass account works, an administrator with shell access can switch local
   login back on: `local-ai chat sso set allow_local_login=true`. To turn SSO off:
   `local-ai chat sso set enabled=false`. Both are audited and take effect at once.
5. SSO accounts have no password and cannot sign in locally. If needed, **Unlink** one, then
   send a reset link.
6. Afterwards, review the console audit and switch the settings back.

Keep the break-glass accounts few, with strong passphrases and TOTP, and test them regularly.
