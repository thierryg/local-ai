# Single sign-on (SSO)

Chat users can sign in through your organization's identity provider (IdP): Keycloak, or
any OpenID Connect provider. Single sign-on is **off by default**. The local accounts keep
working when you turn it on, unless you decide otherwise. The full procedure (Keycloak step
by step, troubleshooting) is in `docs/administration/sso.md`.

## Turn it on

1. In the IdP, create a **confidential OpenID Connect client** for the chat. Set its
   redirect URI to the **Redirect URI** shown on **Identity provider (SSO)**
   (`https://<chat host>/_auth/sso/callback`).
2. Open **Identity provider (SSO)** (Access section) and fill in the **issuer** URL, the
   **client ID** and the **client secret**. The secret is write-only: it is stored in a 0600
   file and never shown again.
3. Choose **Test discovery**. The page shows the IdP endpoints and signing keys, or the
   reason for a failure.
4. Map the IdP groups (or roles, written `role:<name>`) to the chat groups, one line each:
   `staff = chat-users`. Users who match no line are refused, unless you allow unmapped
   users or set default groups.
5. Use **Preview** with a sample ID token payload to check the result before you save.
6. Check **Enabled** and save. The login page shows **Sign in with ...** at once; the chat
   service does not need a restart.

## Accounts

- At the first SSO sign-in, the chat **creates the account** from the token (user name,
  names, e-mail, groups). At each later sign-in it updates the account, matched on the IdP
  identity, so an e-mail change at the IdP keeps the same account.
- An SSO account has **no local password**. Password resets and invitation links do not
  apply to it, and names and e-mail are read-only in the console.
- Groups from the mapping are recomputed at each sign-in. Groups that you add by hand and
  that the mapping does not manage are kept.
- **Disable** still wins: a disabled account cannot sign in, whatever the IdP says.
- An e-mail that already belongs to a **local account** is refused and audited (no silent
  takeover). On the user's page, use **Link to SSO identity** with the IdP subject (`sub`,
  the user ID in Keycloak). **Unlink** turns the account back into a local account without
  a password: send a reset link afterwards. Both actions end the user's sessions.

## Local login and break-glass

**Allow local login** is on by default. When you turn it off, only the **break-glass
users** you list can still use the password form, at `/_auth/login?local=1`. Keep at least
one break-glass account with a strong password and a second factor: it is your way in when
the IdP is down.

## Second factor

- `idp-or-local` (default): the chat does not ask for its own code when the IdP asserts a
  strong sign-in (an `acr` value from **Required ACR**, or an `amr` value such as `otp`).
  Otherwise the group or user 2FA policy applies after the IdP.
- `idp`: the IdP is trusted for the second factor; with **Required ACR** set, a sign-in
  without that level is refused.
- `local`: the chat always applies its own 2FA policy.

## Logout

- **RP-initiated logout**: **Log out** in the chat also ends the IdP session, then comes
  back to the chat login page.
- **Back-channel logout**: the IdP can end chat sessions directly. Set the client's
  back-channel logout URL to `https://<chat host>/_auth/sso/backchannel-logout`. Sessions are
  kept in memory: a restart of the chat service ends them all anyway.

## Synchronization

With **just-in-time** provisioning, a user removed from the IdP stays enabled until the next
sign-in attempt, which the IdP refuses. Their personal API tokens keep working until then.
With **jit+pull** and the Keycloak adapter, the chat service asks the IdP admin API about
every SSO account every `interval` minutes (15 by default):

- an account deleted or disabled at the IdP is disabled locally, which also stops its
  personal API tokens;
- an account disabled this way is enabled again when the IdP enables it again; an account
  that an administrator disabled stays disabled;
- names, e-mail and mapped groups are refreshed;
- an IdP error changes nothing; a run that would disable more than half of the accounts
  (`max_disable_ratio`) stops without any change.

**Synchronize now** runs it at once and the page shows the last report. The command line has
the same features: `local-ai chat sso status|test|set|sync|link|unlink|preview`.
