<!-- if mfa -->
# Two-factor authentication

A second factor protects your account even if your password leaks: after the password, the
login asks for a 6-digit code from an authenticator app (any TOTP app: Aegis, FreeOTP,
Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden...).

## Set it up

1. Open [My account](/_auth/account) and choose **Enable two-factor authentication** (when
   your administrator requires it, the chat sends you to this page right after the login).
2. Scan the QR code with your app, or type the secret shown under it.
3. Enter the 6-digit code the app shows to confirm.
4. **Save the recovery codes** shown once: each one replaces a code a single time, when your
   phone is lost or broken. Keep them in a password manager or on paper, not on the phone.

## Recovery codes and a lost phone

At the code prompt you can type a recovery code instead of the 6-digit code. From
[My account](/_auth/account) you can generate new recovery codes (the old ones stop
working). Without the phone and without recovery codes, ask your administrator to reset
your second factor.

## Turn it off

When it is optional for you, [My account](/_auth/account) lets you disable it (password and a
current code required). When your administrator or your group requires it, it cannot be
turned off.
<!-- endif -->
