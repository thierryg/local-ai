# Two-factor authentication

Both console administrators and chat users can protect their account with a time-based
one-time password (TOTP, RFC 6238) from an authenticator app.

## Administrators

The policy is `web.admin_mfa`: `off`, `optional` (default) or `required`.

1. Open **Settings** and choose **Enable two-factor authentication**.
2. Scan the QR code, or type the secret shown under it, in your authenticator app.
3. Enter the 6-digit code to confirm.
4. Store the recovery codes shown once; each one works a single time.

At sign-in the console then asks for a code after the password. With `required`, an
administrator without a second factor must enroll at the next sign-in. Another
administrator can reset a lost second factor from **Credentials**.

## Chat users

The policy is `chat.mfa`: `off`, `optional` (default) or `required`. A group or a user can
also require it. Users enroll from their account page in the chat. If a user loses the
device, use **Reset second factor** on the user's page: the user enrolls again at the next
sign-in, and is notified by e-mail when SMTP is configured.

## Good practice

- Keep the server clock synchronized (NTP): codes depend on the time.
- Recovery codes are as sensitive as a password.
