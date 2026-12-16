# Two-factor authentication of console administrators

| | |
|---|---|
| Scope | TOTP second factor (RFC 6238) for the web administration console |
| Setting | `web.admin_mfa`: `off`, `optional` (default), `required` |
| Code | `src/local_ai_infra/webadmin/admin_mfa.py`, `src/local_ai_infra/core/totp.py` |

## Policy

| `web.admin_mfa` | Effect |
|---|---|
| `off` | The console never asks for a second factor, even from administrators who enrolled one. |
| `optional` | Administrators may enroll from **Settings**; those who did are asked for a code at every login. |
| `required` | Every administrator needs a second factor. One who has none must enroll **right after the password**, before any console page is reachable. Removing one's own factor is refused. |

Change it in `/etc/local-ai/web.yaml` (`admin_mfa: required`) and restart the console
(`systemctl restart local-ai-web`).

## Enrolling (Settings page)

1. **Settings → Second factor (TOTP) → Set up a second factor.**
2. Scan the QR code (shown when the QR helper is available) or type the secret key in an
   authenticator app (any TOTP app: SHA-1, 6 digits, 30 seconds). The `otpauth://` URI is
   also displayed for password managers.
3. Enter the current 6-digit code: the factor is active only once a code was accepted.
4. **Save the 10 recovery codes**: they are shown once; only their SHA-256 digests are
   stored. Each one signs you in once if the device is lost.

"Replace my authenticator" runs the same steps and replaces the previous secret and codes.

## Login

1. User name and password (unchanged, with the same lockout).
2. When a second factor is needed, the session stays **anonymous** (no admin page, no
   `/admin/api` access) and the browser goes to `/admin/login/mfa`.
3. Enter the current code or a recovery code. A code is accepted **once** (the last
   accepted time step is stored: a replayed code is refused). Wrong codes count towards
   the same lockout as wrong passwords (per user and per source IP).
4. On success the session id is rotated and the console opens. A pending second step
   expires with anonymous sessions (15 minutes).

Bearer tokens of scope `admin` used on `/admin/api` are not affected: they are separate
credentials (see the credentials page).

## Lost device

* With a recovery code: sign in with it, then enroll again from **Settings**.
* Without: **another administrator** opens **Settings**, finds the account in the second
  factor table and clicks **Reset (lost device)** (confirmation page, audited
  `admin.mfa-reset`). Nobody can reset their own factor this way.
* Last resort (single administrator, no recovery code), as root on the server: remove the
  account's entry from `/etc/local-ai/web/admins-mfa.json` (or the whole file to reset
  every administrator), then restart nothing: the file is read at each login.

## Storage and security

| Item | Value |
|---|---|
| File | `/etc/local-ai/web/admins-mfa.json`, mode `0600`, owner the service user, written atomically through a transaction (backup + journal) under an `fcntl` lock (`admins-mfa.json.lock`) |
| Per administrator | Base32 secret (160 bits), enrollment time, last accepted step, recovery-code SHA-256 digests |
| Enrollment secret | Kept server-side in the session until the first code confirms it; never logged |
| Audit | `login` (`mfa-pending`), `login.mfa` (`ok`, `failed`, `locked`, `csrf`), `admin.mfa-enroll`, `admin.mfa-disable`, `admin.mfa-reset`; never a secret, code or recovery code |
| API | `GET /admin/api/admin-mfa`: policy and enrolled administrators (no secret) |

The secret must be readable by the console to verify codes, so it is stored in clear in a
root/service-user-only file, like every TOTP implementation; protect backups of
`/etc/local-ai` accordingly.
