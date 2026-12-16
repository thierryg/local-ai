# Chat users and groups

| | |
|---|---|
| Scope | Accounts of the web chat (`local-ai-chat.service`): users, groups, invitations, password and 2FA resets, personal API tokens |
| Audience | Administrators |
| Ground truth | `src/local_ai_infra/webchat/users.py` (store), `webchat/admin.py`, `webchat/personal_tokens.py`, `webadmin/chat_users_view.py` (console), `cli/chat_users.py` (CLI) |

Chat users are **not** console administrators and **not** Linux accounts. They sign in to
the chat front end only. Every change is made in the web console (`/admin/chat-users`,
`/admin/chat-groups`), its JSON API (`/admin/api/chat-users`, `/admin/api/chat-groups`) or
the CLI (`local-ai chat users ...`, `local-ai chat groups ...`). All three write the same
files under the same lock (`/etc/local-ai/chat/chat.lock`), so they can be mixed.

## Account fields

| Field | Rules |
|---|---|
| User name | `^[a-z_][a-z0-9_.-]{0,31}$`; cannot be changed (delete and re-create) |
| E-mail | Required, unique (case-insensitive). It is also accepted as the sign-in name, and it is the identity Open WebUI sends to the API front |
| First / last name | Free text, shown in the console and the chat |
| Groups | Zero or more existing groups |
| Allowed models | Model names or `fnmatch` patterns (`qwen3-*`); empty = no user-level restriction |
| MFA required | Forces TOTP enrollment at the next sign-in (also forced by a group or by `chat.mfa: required`) |
| State | `enabled`, `disabled`, `invited` (no password yet), `must change password` |
| Source | `local` (default) or `sso`: created or linked by [single sign-on](sso.md), with the IdP identity (`issuer#sub`), last SSO sign-in and last sync |

**SSO accounts** have no local password: password reset, temporary password and invitation
links are refused, and first name, last name and e-mail are read-only (the IdP updates them
at each sign-in and sync). Groups that the SSO mapping manages are recomputed; other groups
stay editable. **Disable** still works and always wins over the IdP; "Disabled by the IdP"
marks an account that the pull sync disabled. The user page offers **Link to SSO identity**
(IdP subject) for a local account and **Unlink** for an SSO account; both end the user's
sessions and are audited (`chat-user.sso-link`, `chat-user.sso-unlink`). The CLI equivalent
is `local-ai chat sso link USER --subject SUB` and `local-ai chat sso unlink USER`.

**Effective models** = the user's list intersected with the list of every group that has
one; with no list anywhere, every routable model (`chat.default_models` pre-fills the user
list at creation). The API front enforces the effective list on every request; the chat UI
only lists those models.

## Creating an account

Three modes, in the console and the CLI:

| Mode | Console | CLI | Result |
|---|---|---|---|
| Invitation (recommended) | "Send an invitation e-mail" | `--invite` | No password. A one-time link (valid `chat.link_ttl_hours`, default 48 h) is e-mailed; the user chooses the password. Needs [SMTP](smtp.md) |
| Generated password | "Generate a temporary password" | `--generate` | Printed/shown **once**; must be changed at first sign-in |
| Typed password | "Temporary password" twice | `--password-file F` or prompt (twice, not echoed) | Must be changed at first sign-in |

```bash
sudo local-ai chat users add alice --email alice@example.org \
  --first-name Alice --last-name Martin --group developers --invite
sudo local-ai chat users add bob --email bob@example.org --generate --models 'qwen3-*'
```

When the invitation (or reset) e-mail cannot be sent, the account is still created, the
failure is shown and audited (`result: error`) and the console shows the link **once** so it
can be handed over through a trusted channel. The CLI exits with code 9 (network); resend
with `local-ai chat users invite alice --print-link` to get the link on the terminal.

## Day-to-day actions

| Action | Console | CLI | Effect |
|---|---|---|---|
| Resend invitation | Invite | `invite USER [--print-link]` | New link; previous links of the user are invalidated |
| Password reset link | Send reset link | `send-reset USER [--print-link]` | User chooses a new password; existing sessions end when it is used |
| Set a temporary password | Reset password | `passwd USER [--generate \| --password-file F]` | Must be changed at next sign-in |
| Reset 2FA (lost device) | Reset 2FA | `reset-mfa USER [--yes]` | Removes the authenticator; a notice e-mail is sent best effort |
| Disable / enable | Disable / Enable | `disable USER` / `enable USER` | Disabled: sign-in refused, open sessions and personal tokens stop at the next request; tokens are kept and work again after enable |
| Edit | Save | `update`, `set-models`, `set-groups` | Takes effect at the next request (no restart) |
| Delete | Delete | `delete USER [--yes]` | Deletes the account **and revokes every personal token** in the same transaction; chat history files are kept |

A password reset never revokes personal tokens (they are independent credentials); use
"Revoke all tokens" when the account may be compromised.

## Groups

`/admin/chat-groups` or `local-ai chat groups list|add|update|delete`. A group has a name
(`^[a-z0-9][a-z0-9_.-]{0,31}$`), a description, an optional allowed-model list and an "MFA
required" flag. Deleting a group removes it from its members; it never deletes users.

## Personal API tokens

When `chat.personal_tokens` is true (default), a user can create tokens for their own
scripts and IDE clients in the chat ("API tokens"), and an administrator can create or
revoke them on the user's page, on [Credentials](credentials.md), or with
`local-ai chat users tokens|token-create|token-revoke`.

| Property | Value |
|---|---|
| Format | `lai_...`; shown once; stored as SHA-256 digest in `/etc/local-ai/tokens/api-tokens.json` |
| Client label | `user:<username>/<label>` (scope `inference`) |
| Validity | 1 to `chat.personal_token_max_days` days (default 90) |
| Quota | `chat.personal_token_max_per_user` active tokens (default 5) |
| Models | The owner's effective models, re-evaluated on every request |
| Stops working when | Revoked, expired, the owner is disabled or deleted |

Usage is attributed to `chat:<username>` in the API access log and metrics.

## Front-end synchronization

With `chat.frontend: openwebui` or `librechat`, each change is pushed to the front end
best effort. A failure never undoes the local change: it is shown ("the front end was not
updated") and audited as `chat-user.sync` / `error`. Access rules still apply because the
API front re-checks the user on every request. With the built-in front end there is
nothing to synchronize.

## Audit

Every action is recorded in `/var/log/local-ai/web-audit.log` (`chat-user.*`,
`chat-group.*`, `personal-token.*`, `sso.*`, `chat.sso.sync*`) with the administrator, the source IP and the result.
Passwords, links, tokens and TOTP secrets are never recorded.

## Files

| Path | Mode | Content |
|---|---|---|
| `/etc/local-ai/chat/users.json` | 0640 local-ai | Users (Argon2id hashes) and groups |
| `/etc/local-ai/chat/links.json` | 0600 local-ai | Invitation/reset link digests |
| `/etc/local-ai/chat/mfa.json` | 0600 local-ai | TOTP secrets of chat users |
| `/etc/local-ai/chat/chat.lock` | 0640 | Lock file shared by console, CLI and chat |
| `/etc/local-ai/chat/sso.yaml` | 0640 local-ai | Single sign-on settings ([sso.md](sso.md)) |

The CLI needs root (or a relocated `LOCAL_AI_ROOT`), writes through a transaction and
re-owns the files to the service user afterwards.
