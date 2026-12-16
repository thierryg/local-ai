# Chat users and groups

Chat users are the people who use the web chat ("prompt web"). They are **not** console
administrators and cannot open this console. One account list serves every chat front end
(built-in, Open WebUI, LibreChat): `/etc/local-ai/chat/users.json`.

## Accounts

Open **Chat users** (`/admin/chat-users`). An account has a username, an e-mail address
(unique, used to sign in and to receive links), a first and last name, groups, an optional
list of allowed models and an optional "second factor required" flag.

Create a user in one of two ways:

- **Invitation** (recommended): the user receives an e-mail with a one-time link to choose
  a password. Requires SMTP (see [Invitations and SMTP](/admin/guide/invitations-and-smtp)).
- **Temporary password**: type one or let the console generate it (shown once). The user
  must change it at first sign-in. Never send a password by e-mail.

Actions on a user: edit, disable / enable, send a password-reset link, set a temporary
password, reset the second factor (lost device), revoke personal API tokens, delete.

- **Disable** stops browser sessions and personal API tokens at the next request; the
  account and its tokens are kept.
- **Delete** removes the account, its second factor, its pending links and revokes its
  personal API tokens.

## Groups

Open **Chat groups** (`/admin/chat-groups`). A group sets allowed models and can require a
second factor for its members.

- A user's own model list, when set, wins over the groups.
- Otherwise the user may use the union of the groups' lists; a member of an unrestricted
  group, or of no group, may use every served model.

## Command line

The CLI mirrors the console on the server:

```
sudo local-ai chat users list
sudo local-ai chat users add alice --email alice@example.org --first-name Alice --last-name Doe --group staff
sudo local-ai chat users invite alice
sudo local-ai chat users send-reset alice
sudo local-ai chat users reset-mfa alice
sudo local-ai chat users disable alice
sudo local-ai chat groups list
```

Long form: `docs/administration/chat-users.md`.
