# Outgoing e-mail (SMTP)

| | |
|---|---|
| Scope | E-mails sent by local-ai: chat invitations, password-reset links, account notices, test e-mail |
| Audience | Administrators |
| Ground truth | `src/local_ai_infra/notify/` (settings, templates, delivery), console page `/admin/smtp` |

local-ai sends e-mail only for chat-account administration. It uses the Python standard
library (`smtplib`, `ssl`, `email`); no extra dependency, no mail queue: a mail is sent
synchronously when the administrator acts, and a failure is shown to the administrator and
recorded in the audit log. It is never silently dropped.

## E-mails sent

| E-mail | When | Content |
|---|---|---|
| Invitation | A chat user is created with "send invitation" (or invited again) | Chat URL, user name, one-time link to choose a password, validity (`chat.link_ttl_hours`, default 48 h) |
| Password reset | An administrator sends a reset link | One-time link to choose a new password, validity |
| Account disabled (optional) | An administrator disables an account and asks to notify | Notice only |
| 2FA reset | An administrator resets a user's second factor | Notice, chat URL |
| Test | "Send test e-mail" on `/admin/smtp` | Fixed text |
| CVE alert | After a vulnerability scan that finds new vulnerabilities (see [Security alerts](#security-alerts-cve-e-mails)) | Server, scan time, counts, table of new findings, official links, console link |
| Test CVE alert | "Send test CVE alert" (`/admin/smtp`, Security page, `local-ai security alerts test`) | One fake finding `CVE-0000-TEST`, subject starting with `[local-ai] TEST:` |

**No e-mail ever contains a password, a token or a TOTP secret.** Invitation and reset
links are one-time secrets stored as SHA-256 digests only (`/etc/local-ai/chat/links.json`,
0600) and expire. The link format is
`https://<chat host>[:<chat.public_port>]/_auth/link/<secret>`; the chat host is the first
console name (`web.domain`, else the first extra name). Mails are bilingual-ready (English
by default, French templates are shipped) and every value is HTML-escaped in the HTML part.

## Settings (`/etc/local-ai/smtp.yaml`, mode 0640, no secret)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Nothing is sent while false (actions that need a mail report it) |
| `host` | `""` | Mail server name or IP address (required when enabled) |
| `port` | `587` | `587` for STARTTLS, `465` for implicit TLS, `25` for a local relay |
| `security` | `starttls` | `starttls`, `tls` (implicit TLS) or `none` (clear text, **loopback relay only**) |
| `username` | `""` | Empty: no authentication |
| `from_address` | `""` | Sender address (required when enabled) |
| `from_name` | `local-ai` | Sender display name |
| `reply_to` | `""` | Optional Reply-To address |
| `timeout` | `10` | Seconds, 1 to 120 |
| `verify_tls` | `true` | Verify the server certificate (see below) |
| `ca_file` | none | Extra CA bundle (PEM) for a private mail server |

Example:

```yaml
smtp:
  enabled: true
  host: smtp.example.org
  port: 587
  security: starttls
  username: local-ai@example.org
  from_address: local-ai@example.org
  from_name: AI server
```

The file is written by the console (`/admin/smtp`) through a transaction (atomic replace,
backup, journal). An invalid file is reported with the offending key
(`invalid SMTP configuration: smtp.<key>: ...`).

## Password storage

The SMTP password is **write-only**: it is entered in the console (or the CLI) and stored in
`/etc/local-ai/secrets/smtp.password` (directory 0700, file 0600, owned by the console
service user). It is never displayed back, never written to `smtp.yaml`, never logged, and
removed from any error message. The console only shows "set / not set". It also appears on
the credentials page (`/admin/credentials`) where it can be replaced or cleared. A systemd
`LoadCredential=` copy is honored when present.

## Transport security

| `security` | Behavior |
|---|---|
| `tls` | Implicit TLS from the first byte (`SMTP_SSL`, usually port 465) |
| `starttls` | Plain connection upgraded with STARTTLS. If the server does **not** advertise STARTTLS, local-ai refuses to send (no silent downgrade to clear text) |
| `none` | Clear text; only accepted when `host` is a loopback address or `localhost` (a local relay such as Postfix that handles TLS onwards) |

Certificates are verified against the system CA store plus `ca_file`. `verify_tls: false`
disables verification entirely: anyone on the network path can then read the mails and the
SMTP credentials. Use it only on a lab server, never in production.

## Test e-mail

On `/admin/smtp`, "Send test e-mail" sends a fixed message to the address you enter. The
result (success or the exact error) is shown on the page and recorded in the audit log.

## Security alerts (CVE e-mails)

After **every** vulnerability scan, whoever starts it (console "Scan now" job,
`local-ai security scan`, or a scheduled run you add yourself — local-ai ships no scan
timer), the scan compares its findings with the alerts already sent and e-mails only:

* a **new** finding: a vulnerability id × component × installed version never alerted
  before, at or above `min_severity`;
* any finding listed in **CISA KEV** (known exploited), whatever its severity;
* a known finding whose **severity rose**, or that **entered KEV**;
* with `include_model_findings`, an AI model rated `high`/`critical` risk by the model checks.

Only confirmed findings from sources of record are considered; **suppressed findings never
alert**, and OS CVEs without a published fix are not listed (they are not listed in the
report either). Already-alerted keys are kept in
`/var/lib/local-ai/security/cve-alerts.json` (0640, owner `local-ai`; keys not seen for
400 days are forgotten), so re-scans do not repeat an alert. The first scan after alerts are
enabled reports every open finding at or above the threshold once.

**Recipients**: every console administrator with an e-mail (Settings → "Alert e-mail",
Credentials page, or `local-ai security alerts admin-email USER ADDRESS`) plus
`alerts.recipients` (shared mailboxes). With no recipient nothing is sent and both the
Security page and `local-ai doctor` warn.

**Policy** (section `alerts` of `/etc/local-ai/smtp.yaml`; console `/admin/smtp#alerts`,
JSON `/admin/api/smtp/alerts`, CLI `local-ai security alerts set`):

```yaml
alerts:
  recipients: [secops@example.org]   # extra addresses, max 20
  cve:
    enabled: null                # null = on when SMTP is enabled; true; false
    min_severity: high           # critical | high | medium | low (KEV always alerts)
    digest: true                 # one e-mail per scan; false = one e-mail per finding
    max_per_day: 6               # alert e-mails per rolling 24 h (1-100)
    include_model_findings: true # AI models rated high/critical risk
```

```bash
sudo local-ai security alerts set --min-severity critical --recipient secops@example.org
sudo local-ai security alerts admin-email admin admin@example.org
local-ai security alerts show
local-ai security alerts test            # fake finding, clearly marked TEST
```

**Content** (plain text and HTML, every value escaped): server name, scan time (UTC),
counts by severity, then per finding the id, component, installed version, fixed version,
CVSS score, KEV flag, short advice and the official links the finding carries (CVE.org,
NVD, vendor advisory, CISA KEV entry), the link to the console Security page and a reminder
that the full report and SBOM are there. Subject example:
`[local-ai] 3 new vulnerabilities (1 critical, 1 high, KEV) on ai.example.org`.
No secret, token or password ever appears in an alert.

**Failures**: SMTP not configured means no alert, silently (only the missing-recipient warning
is shown). A send failure is audited (`security.alert`, result `error`), shown on the
Security page and in the scan output, and **retried at the next scan** (nothing is marked as
alerted). Findings over `max_per_day` wait for the next scan. Every alert sent is audited
with the recipient addresses and the finding ids.

## Troubleshooting

| Error | Cause and fix |
|---|---|
| `SMTP is not configured/enabled` | Set `enabled: true`, `host` and `from_address` on `/admin/smtp` |
| `... does not offer STARTTLS; refusing to send in clear text` | The server or port does not support STARTTLS: use `security: tls` on port 465, or fix the server |
| `TLS error with host:port: CERTIFICATE_VERIFY_FAILED` | Private CA: set `ca_file`; wrong name: use the name in the certificate as `host` |
| `SMTP authentication failed for user ...` | Wrong user name or password; replace the password (write-only field) |
| `SMTP user name set but no password stored` | Set the password, or clear `username` for an unauthenticated relay |
| `cannot send through host:port: ConnectionRefusedError` / `TimeoutError` | Server down, wrong port, or an outgoing firewall rule (allow TCP to the mail server) |
| `recipient refused by the server` | The relay does not accept that destination (relaying denied): check the relay policy |
| `security 'none' (no TLS) is allowed only towards a loopback host` | Clear text is refused to remote servers by design |
| Security page: "CVE alert e-mails are enabled but nobody receives them" | Set an administrator e-mail or `alerts.recipients` |
| No CVE alert after a scan | Nothing new since the last alert (`local-ai security alerts show` → last alert), `min_severity` too high, finding suppressed, or `max_per_day` reached |
