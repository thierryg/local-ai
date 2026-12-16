# Troubleshooting

## A user cannot sign in to the chat

- Check on **Chat users** that the account is enabled and not waiting for an invitation.
- Too many failed attempts lock the account and the source address for a while; wait or
  ask the user to retry later.
- Lost second factor: **Reset second factor**.
- Forgotten password: **Send password-reset link** (or set a temporary password).

## A client gets 401 or 403 from the API

- 401: the token is unknown, revoked or expired. Create a new one.
- 403: the token (or its owner) may not use that model, or the owner is disabled.

## E-mails are not delivered

Use **Send test e-mail** on **SMTP** and read the error. Check the relay address, port,
security mode, credentials and the from address accepted by the relay.

## Useful commands

```
sudo local-ai doctor
sudo local-ai web status
sudo local-ai api status
sudo local-ai chat status
journalctl -u local-ai-web -u local-ai-api -u local-ai-chat --since "1 hour ago"
```

Audit trail of console actions: `/var/log/local-ai/web-audit.log`.
