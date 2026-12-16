# First login

Your administrator creates your account. You receive either:

- an **invitation link** (`/_auth/link/...`): open it, choose your password, then log in. The
  link works once and expires (48 hours by default); ask for a new one if it has expired;
- or a **temporary password**: log in with it, then choose your own password at once (the
  chat asks for it before anything else).

Log in with your **user name or your e-mail address** and your password. After five wrong
attempts the login is locked for a while (the wait doubles each time); this protects your
account against password guessing.
<!-- if mfa -->

If your account needs a second factor, the login asks for a 6-digit code after the password
(see [Two-factor authentication](#two-factor-authentication)).
<!-- endif -->

Your session ends after a period of inactivity, and in any case after a few hours: log in
again. **Log out** (top right, or in the notification panel on a small screen) on a shared
computer.
<!-- if sso -->

## Sign in with SSO

Your organization can also let you sign in with its own identity provider (single sign-on).
The login page then shows a **Sign in with ...** button with your organization's name:

1. Choose **Sign in with ...**. Your browser goes to your organization's sign-in page.
2. Sign in there as usual (with its second factor if it asks for one).
3. You come back to the chat, signed in. On your first sign-in, your account is created from
   the identity provider's information (name, e-mail, groups).

With single sign-on:

- you have **no chat password**: change your password, or reset it, at your organization
  (the chat's password pages do not apply to you);
- your name and e-mail come from the identity provider and are updated at each sign-in;
- when you **Log out**, the chat can also end your session at the identity provider;
- creating a personal API token or turning off the second factor asks you to sign in again
  with single sign-on when your last sign-in is more than a few minutes old.

If the chat says that an account with your e-mail address already exists, you used to have a local
chat account: ask your administrator to link it to your single sign-on identity (your
conversations and tokens stay). If you are refused, your account may not be in a group
allowed to use the chat: ask your administrator.
<!-- endif -->
