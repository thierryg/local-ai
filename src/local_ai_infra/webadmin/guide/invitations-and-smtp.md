# Invitations and SMTP

The console sends e-mail for chat account invitations, password-reset links and security
notices (second factor reset). Configure the outgoing mail server on **SMTP**
(`/admin/smtp`).

## Settings

| Field | Notes |
|---|---|
| Host, port | Your relay, e.g. port 587 (STARTTLS) or 465 (implicit TLS) |
| Security | `starttls` (default), `tls`, or `none` (only for a relay on this host) |
| Username, password | The password is write-only: it is never displayed again |
| From address, from name, reply-to | Shown to recipients |
| Verify TLS, CA file | Certificate verification is on by default |

The settings are stored in `/etc/local-ai/smtp.yaml` and the password in
`/etc/local-ai/secrets/smtp.password` (mode 0600). Use **Send test e-mail** after any
change.

## What an e-mail contains

- Invitation: the chat address, the username and a one-time link valid for
  `chat.link_ttl_hours` hours (48 by default).
- Password reset: a one-time link with the same validity.
- No e-mail ever contains a password, a token or a second-factor secret.

A new link replaces the user's previous one. If sending fails, the console shows the error
and records it in the audit log; nothing is retried silently.

## Without SMTP

Create users with a temporary password instead, and give it to the user through a separate
channel.

Long form: `docs/administration/smtp.md`.
