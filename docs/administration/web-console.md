# Web administration console

The web console is the operator's view of a local-ai server: models, runtimes, GPUs,
usage, client setup, hardware inventory, security (CVE scan and SBOM) and system logs.
It is installed by `local-ai install` (web step) or on its own with `local-ai web setup`.

```
browser ──HTTPS :9443──> Caddy (local-ai-caddy.service, TLS, headers)
                           ├── /admin/*   ──> 127.0.0.1:8090  local-ai-web.service (FastAPI)
                           ├── /grafana/* ──> 127.0.0.1:3000  Grafana (optional)
                           └── /v1/*      ──> API front (optional, web.api_upstream)
         HTTP :80 ───────> redirect to HTTPS (and ACME HTTP-01 in letsencrypt mode)
```

The application listens on the loopback interface only; it is never exposed directly.

## Choices

| Concern | Choice | Why |
|---|---|---|
| Backend | FastAPI + Uvicorn (1 worker), Jinja2 | Typed, small, same language as the CLI; server-side rendering keeps the UI fast and auditable |
| Front-end | htmx 2.0.11, vendored with SRI and its license; Pico.css 2.1.1 (MIT, vendored, SHA-256 pinned) under the shared `lai-theme.css` identity and the console stylesheet | No npm build chain, no CDN at runtime, works under a strict CSP |
| TLS front | Caddy 2.11.9 (pinned SHA-256) or the distribution package | Automatic ACME with renewal, internal CA, small configuration |
| Passwords | argon2id (argon2-cffi defaults, RFC 9106 profile) | Memory-hard; preferred over scrypt/bcrypt for new systems |
| Charts | Inline SVG sparklines; Grafana for history | Grafana is linked, never rebuilt |

## Installation step

`local-ai web setup` (or the installer's web step) asks for:

| Option | Default | Notes |
|---|---|---|
| `--port` | 9443 | HTTPS port of the console |
| `--http-port` | 80 | Redirect to HTTPS; Let's Encrypt HTTP-01 needs public port 80 |
| `--domain`, `--extra-name` | host FQDN | Names in the certificate |
| `--tls-mode` | `internal` | `letsencrypt`, `internal` or `provided` |
| `--acme-email`, `--acme-staging` | — | `letsencrypt` only |
| `--cert`, `--key` | — | `provided` only (PEM chain, unencrypted PEM key) |
| `--admin-user` | `admin` | |
| `--admin-password-file` | — | Or `LOCAL_AI_ADMIN_PASSWORD_FILE`; never on the command line; initial password only: ignored when the account exists |
| `--caddy-source` | `release-binary` | Or `system` (distribution package) |
| `--allow-unverified-download` | off | Accept a Caddy tarball without a pinned SHA-256 |

Interactive runs prompt for missing values; the password is read without echo and asked
twice. Non-interactive runs abort with a hint when a required value is missing. With
`--dry-run`, missing values are reported as "not collected" in the plan and nothing is
written.

The password policy is: at least 12 characters, different from the user name, at least 4
distinct characters, no control characters.

Changing the password later: `sudo local-ai web set-password --user admin` (or the
Settings page). Status: `local-ai web status`.

### TLS modes

- **letsencrypt** — public DNS name pointing to this server and inbound port 80 reachable
  (HTTP-01). Setup warns when the name does not resolve to a local address. With a
  non-443 HTTPS port, TLS-ALPN is disabled and HTTP-01 is used. `--acme-staging` uses the
  staging CA (untrusted certificates, for tests).
- **internal** — Caddy's local CA issues the certificate. Trust its root on admin
  workstations: copy `/var/lib/local-ai-caddy/caddy/pki/authorities/local/root.crt`
  and import it (Debian/Ubuntu: `/usr/local/share/ca-certificates/local-ai.crt` then
  `update-ca-certificates`; Fedora/RHEL: `/etc/pki/ca-trust/source/anchors/` then
  `update-ca-trust`; browsers: certificate manager, "Authorities"). Check the
  fingerprint over a trusted channel before importing it.
- **provided** — your certificate chain and key. Setup checks that they parse, match,
  are not expired and cover the domain; they are copied to `/etc/local-ai/caddy/tls/`
  (key mode 0600, owned by `local-ai-caddy`). Renewal is your responsibility: replace the
  files and run `local-ai web setup` again.

The generated Caddyfile is validated with `caddy validate` before the units are started.
Directives were checked against the Caddy 2.11 documentation (`admin off`, `http_port`,
`https_port`, `servers { listener_wrappers { http_redirect; tls } }`, `tls internal`,
`issuer acme`, `reverse_proxy`, `header`, `import`).

### Caddy binary

`config/web-versions.toml` pins the Caddy release and the SHA-256 of each architecture's
tarball (computed after checking the release's SHA-512 checksums file). A download whose
hash is not pinned is refused unless `--allow-unverified-download` is given, in which
case the SHA-512 from the release checksums file is still enforced.

## Files and services

| Path | Content | Mode / owner |
|---|---|---|
| `/etc/local-ai/web.yaml` | Console settings (`web:` section) | 0644 root |
| `/etc/local-ai/web/admins.json` | Admin accounts (argon2id hashes) | 0600 local-ai |
| `/etc/local-ai/web/session.key` | Session signing key | 0600 local-ai |
| `/etc/local-ai/tokens/api-tokens.json` | API tokens (SHA-256 digests only) | 0640 local-ai |
| `/etc/local-ai/caddy/Caddyfile`, `conf.d/*.caddy` | Caddy configuration (extensions) | 0644 root |
| `/var/lib/local-ai-caddy` | Caddy state (certificates, local CA) | local-ai-caddy |
| `/var/lib/local-ai-cert/status.json` | Last certificate check (console, metrics agent) | 0644 root |
| `/var/lib/local-ai/web/cert-requests/` | Pending console certificate request | 0700 local-ai |
| `/var/lib/local-ai/inventory.json` | Cached hardware inventory | 0640 local-ai |
| `/var/log/local-ai/web-audit.log` | Audit trail (JSON lines) | 0640 local-ai |

`local-ai-web.service` runs as `local-ai` with systemd hardening (`ProtectSystem=strict`,
`NoNewPrivileges`, empty capability set, `SystemCallFilter=@system-service`,
`RestrictAddressFamilies`). Exceptions, on purpose: `PrivateDevices=no` with
`DeviceAllow` for the NVIDIA devices (GPU telemetry through NVML), membership of
`systemd-journal` (runtime logs), no `IPAddressDeny` (it probes the local runtimes and
the metrics agent). Runtime start/stop/restart goes through a polkit rule
(`/etc/polkit-1/rules.d/50-local-ai-web.rules`) limited to `local-ai-*.service` and
`ollama.service`, excluding the console and Caddy units.

`local-ai-caddy.service` runs as `local-ai-caddy` with `CAP_NET_BIND_SERVICE` only.

`local-ai-cert-check.timer` (twice a day, `RandomizedDelaySec=1h`, `Persistent=true`)
starts `local-ai-cert-check.service`. `local-ai-cert-renew.service` runs console
certificate requests. Both are root oneshots with `ProtectSystem=strict`,
`NoNewPrivileges` and a capability set limited to `CAP_CHOWN CAP_DAC_OVERRIDE
CAP_DAC_READ_SEARCH CAP_FOWNER`. They need these capabilities to read Caddy's 0700
storage and to restore file ownership after a rollback.

## Security model

- Session cookie `__Host-lai_session`: Secure, HttpOnly, SameSite=Strict, Path=/; idle
  timeout 30 min, absolute 12 h; id rotated at login. Sessions are in memory (one
  worker): restarting the service logs everybody out.
- CSRF token on every POST (form field or `X-CSRF-Token` header).
- Login throttling per user and per client address, with exponential lockout (5
  failures, 30 s doubling up to 15 min by default).
- Headers: CSP `default-src 'none'; script-src 'self'; style-src 'self'; ...` (no
  inline script or style), HSTS, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Permissions-Policy`, `Cache-Control: no-store`.
- Every mutating action asks for confirmation, is CSRF-protected, runs through a
  journaled transaction (rollback on failure) with argv lists (never shell strings) and
  is written to the audit log without secrets.
- Model switch: the runtime restarts on the new model; if it is not healthy within the
  timeout the previous model is restored and the runtime restarted.
- API tokens are shown once at creation and stored as SHA-256 digests.

## Pages

The sidebar is grouped (Overview, Inference, Hardware, Access, Operations, Observability,
Security, Settings); groups collapse and remember their state, and on screens up to 768 px
wide the sidebar becomes a drawer opened by the menu button at the top left. The screen
layout is described in [Screen layout](#screen-layout-web-os-shell).

Dashboard (live numbers, hardware changes, security card, TLS certificates card),
Inventory, Models, Runtimes (actions, logs, whitelisted configuration with diff and
backup), GPU, Usage, Clients, Security, Certificates, Jobs, System (logs, journal, audit),
Settings, and the AI pages (AI overview, Runtime parameters, Model presets, Routing &
limits, Playground, Benchmarks, GPU live & tuning, Memory planner, Configuration
history): see [ai-console.md](ai-console.md) and the parameter inventory in
[console-coverage.md](console-coverage.md).

The **GPU** page (`/admin/gpu`) shows live telemetry (NVML or the sampler). When there is
none, because no working driver is bound, it lists the GPUs of the hardware inventory (PCI)
instead: name, architecture and compute capability (inferred from the PCI device when no
driver reports them), VRAM when known, the bound driver, a status (*no driver bound*, *not
supported by current CUDA (Kepler, compute capability 3.0): inference stays on CPU*,
*driver installed, reboot required*, ...) and the remediation command (`local-ai install
--gpu-driver auto`, or the legacy driver for monitoring only). See
[installation.md, GPU driver](../installation/installation.md#gpu-driver).

Console modules add their sidebar entries with
`local_ai_infra.webadmin.navigation.register_nav(key, label, href, section=..., order=...)`
(sections: `overview`, `inference`, `hardware`, `access`, `operations`, `observability`,
`security`, `settings`).

Live values refresh every 2/5/15 s or never (selector stored in the browser); polling
pauses when the tab is hidden.

### Screen layout (web-OS shell)

Both web UIs (this console and the web chat) fill the whole browser window (`100dvh`, no
centered column) like a small desktop OS, from top to bottom:

- **Top bar**: logo, then on the right the **notification bell** with the number of current
  notices. Before sign-in the top bar holds the language and theme forms instead.
- **Content area**: the only part that scrolls. In the console the sidebar stays on the left
  (a drawer on narrow screens, closed with `Esc` or a click outside).
- **Status bar** (bottom, compact, monospace values): connection state (online / offline),
  one dot per runtime (llama.cpp, vLLM, Ollama: green up, amber unhealthy, red failed,
  hollow stopped), the served model, CPU %, RAM %, GPU utilization and VRAM % (when the host
  has a GPU), the number of active alerts, the security status, the clock in the display
  time zone, the signed-in user and a **full screen** button (Fullscreen API, shown only when
  the browser supports it). On phones the host numbers are hidden; the bar scrolls sideways.
  On the login pages it shows only the connection state and the clock.

The bell (or the user name in the status bar) opens the **notification panel**, which slides
down from the top: quick settings first (theme System / Light / Dark, full screen, language,
signed-in user, Grafana, Sign out), then the notifications, most urgent first:

| Source | Example | Link |
| --- | --- | --- |
| Active alerts of the metrics snapshot | Disk / above 90 % | Dashboard |
| Security scan warnings | No vulnerability scan has run yet | Security |
| TLS certificate and OS-update banners | Certificate expires in 5 days | Certificates, Updates |
| Pending OS package updates | 12 package updates are pending (3 security) | Updates |
| Background jobs finished or failed in the last 24 h (5 most recent) | Job failed: Upgrade | Job page |

A notice not seen yet in the browser tab also appears as a **toast** at the top (announced to
screen readers through an `aria-live` region; it disappears after a few seconds or with its
close button). Flash messages (the result of a form) are shown in the page and turned into a
toast when script runs.

The live parts come from `GET /admin/partials/shell` (session required, read-only, HTML
fragment rendered and translated by the server). `lai-shell.js` fetches it every 15 seconds
(the dashboard's **Auto-refresh** selector set to **off** stops it), not while the tab is
hidden, and once more when the tab comes back. Without script the
bell is a plain link to **`/admin/notifications`**, a page with the same list and quick
settings, and every form still works. `Esc` closes the panel and the drawer, focus moves into
the panel and back to the button, and animations are off when the system asks for reduced
motion. `lai-shell.js` is the same file in both UIs (`webadmin/static/js/`,
`webchat/static/`) and contains no text of its own: everything it shows comes from the page.

### Look and theme

Both web UIs (this console and the web chat) share one visual identity: the local-ai logo
top left with a **Sovereign AI** badge (translated; its tooltip, also shown under the tagline
of the login card, says that data, models and conversations stay on your own servers), a flat dark-first palette (graphite surfaces, cyan accent, light mode too),
system fonts only, monospace for technical values. The CSS is
[Pico.css](https://picocss.com) 2.1.1, vendored and pinned (`config/web-versions.toml`,
`[pico]`), with `lai-theme.css` on top (brand tokens `--lai-*` mapped onto Pico's
`--pico-*` variables) and `admin.css` for the console layouts. Pico's built-in icons are
`data:` URIs, which the CSP refuses (`img-src 'self'`): the same drawings are served as files
(`static/css/icons/pico-*.svg`).

The theme switch has three buttons: **System** (default, follows the browser's
`prefers-color-scheme`), **Light** and **Dark**. It is a plain form (`POST /admin/theme`), no
script needed. Signed in, the choice is saved in the administrator's account
(`admins.json`, field `theme`); it is also kept in a `theme` cookie (one year, `SameSite=Lax`,
`Secure`) so that the login page uses it. The page is rendered with
`<html data-theme="light|dark">` (no attribute for System), so there is no flash of the wrong
colors.

Logo files (original artwork: a flat penguin whose belly is a server rack, wired to circuit
traces, on a cyan tile), identical in `webadmin/static/img/` and `webchat/static/`:
`logo-icon.svg` (square icon, also the favicon), `logo.svg` (icon + "local-ai" wordmark, for
light backgrounds), `logo-dark.svg` (wordmark for dark backgrounds), `logo-mono.svg`
(single color, `currentColor`).

### Language

The top bar has a language selector (native names, works without JavaScript: a small POST
form with the CSRF token, back to the same page). The choice is stored in your account
(`language` in `/etc/local-ai/web/admins.json`) and also applies to the e-mails sent to
you (CVE alerts, test e-mails); **Settings** has the same choice plus **Automatic** (the
browser's `Accept-Language`, then `web.default_language`) and shows the server defaults
(`web.default_language`, `chat.default_language`), set by the installer or with
`local-ai config set` (IaC: `localai_web_default_language`, `localai_chat_default_language`).
The login page uses a `lang` cookie. Times are shown in the server's display time zone (UTC
value in the tooltip). The JSON API, the CLI, logs and job records stay English. Adding a
language and the translation rules: [i18n.md](i18n.md).

### Inventory

The machine sheet (summary, platform, OS, CPU, memory, accelerators by kind, storage,
network, software, local-ai configuration, readiness and recommendations — estimates,
not guarantees) comes from `local_ai_infra.hardware`. It is cached in
`/var/lib/local-ai/inventory.json`, refreshed at service start, every
`web.inventory_refresh_minutes` (default 60, 0 = off) and with "Refresh now". Changes
since the previous inventory (GPU gone, driver or RAM changed...) are shown as alerts on
the dashboard for 24 h. Downloads: JSON and Markdown.

### Clients

A matrix of known clients (CLI agents, IDE extensions, desktop apps, web UIs, hosted
assistants) with the support level per protocol, and one page per client: setup steps,
endpoint values, served models, environment, limitations, sources and downloadable
settings files. Files reference a token file by default; embedding the token requires an
explicit checkbox and is audited. Hosted assistants such as ChatGPT cannot reach a
private server: their page explains why and offers no file. "Test backend compatibility"
runs the protocol checks with a temporary token — API conformance only, not a client
validation.

### Security

Vulnerability scan of all installed components and AI models (through
`local_ai_infra.security`), findings with their sources of record (CVE.org, NVD, CISA
KEV, CNA advisory, distribution tracker), advisories that are not CVEs labeled as such,
and third-party unconfirmed findings listed separately. AI model checks (format,
provenance, scan status, runtime parser vulnerabilities). SBOM generation on the server
(CycloneDX or SPDX JSON) and download. Suppressions need a justification and an expiry
(at most one year) and are audited. The dashboard warns when the last scan is older than
7 days.

### Certificates

The Certificates page shows the certificate on each HTTPS port Caddy serves: the console
(`web.public_port`) and, when it is installed, the API front (`server.api_port`). Both
sites use the same names, so they share one certificate. The page has its own entry
instead of a Settings panel: Settings only summarizes `web.yaml` read-only, while this
page runs live checks and offers actions that need a confirmation step and a job log. A
compact card on the dashboard and a banner on every page appear when a site is WARNING
or CRITICAL.

Each site is checked in three ways:

- **Served**: a TLS handshake to `127.0.0.1:<port>` with SNI set to the configured name.
  The chain is read with verification off, then a second handshake verifies it against
  the system trust store. For `internal` mode it uses the Caddy local CA root when that
  file is readable. The hostname is matched separately, so both verdicts are visible. The
  page shows the issuer (Let's Encrypt `YE1`/`YR1`..., staging, Caddy local CA, provided),
  the validity in UTC plus your browser's local time, days left with a bar of lifetime
  used, the serial, key and signature, the SHA-256 fingerprint and the chain sent.
- **Stored**: Caddy's copy (`/var/lib/local-ai-caddy/caddy/certificates/<issuer>/<name>/`):
  the `.crt` and the `.json` metadata only, including the ACME Renewal Information window.
  Private keys are never read or shown. The console user cannot read that 0700 directory,
  so the page uses what the root check service recorded, or says it is not readable.
- **Next renewal**: Caddy (certmagic) renews when one third of the lifetime remains, or
  inside the CA's ARI window. A renewal is **overdue** once that time is past by more than
  `lifetime/30`, at least 1 h and at most 2 days.

Results are cached for `web.cert_check_cache_seconds` (300). "Check now" (htmx,
CSRF-protected POST) refreshes them. Automation: `GET /admin/api/certificates`, or
`POST /admin/api/certificates/check`. CLI: `local-ai web cert status [--json]`. `local-ai
web status` and `local-ai doctor` use the same module.

| Status | Meaning | What to do |
|---|---|---|
| OK | Valid, trusted, covers the name, renewal on schedule | Nothing |
| WARNING | Less than `web.cert_warn_days` (14) days left. Provided certificates warn below `web.cert_provided_warn_days` (30). Managed certificates use at most 1/4 of their lifetime. Also: renewal overdue, staging CA configured, a non-Let's Encrypt issuer in `letsencrypt` mode, or a provided certificate untrusted by this host | Read `journalctl -u local-ai-caddy -e`. Check that port 80 is reachable from the Internet (HTTP-01), that the name resolves to this host, and the rate limits. Then use "Renew now". Provided: upload a new certificate |
| CRITICAL | Less than `web.cert_critical_days` (7) days left (at most 1/8 of the lifetime), expired, untrusted, wrong name, or a staging certificate in production | Same as WARNING, urgently. Wrong name: `sudo local-ai web setup --domain ...`. Staging in production: re-run setup without `--acme-staging`, then use a forced renewal |
| UNKNOWN | The handshake failed (Caddy down, port closed) | `systemctl status local-ai-caddy`, `journalctl -u local-ai-caddy -e` |

`internal` mode: clients do not trust these certificates until the local CA root is
installed on them. The page reports this as expected, not as an error, and shows the
root's path and SHA-256 fingerprint so you can check it after importing.

#### Renewal

Caddy is the only ACME client. local-ai never runs certbot or any other client.

- **Automatic**: Caddy renews by itself. Twice a day `local-ai-cert-check.timer` records
  the status for the console and the metrics agent. If renewal is overdue and
  `web.cert_auto_renew` is true (the default), it restarts Caddy so it retries now: a
  certificate inside its window is renewed at start-up. It does this at most once per
  24 h, because of the rate limits. Its actions go to the operation log
  `/var/log/local-ai/cert-auto-renew-*.log`.
- **Manual (console)**: the Certificates page offers "Renew now" and "Force renewal" for
  each site, to admins only. They need CSRF, then a confirmation page with pre-flight
  checks (DNS, address) and the rate-limit notice. The action runs as a job with a live
  log. The console has no root and never gets it. It writes a request to
  `/var/lib/local-ai/web/cert-requests/` and starts `local-ai-cert-renew.service` through
  the polkit rule. The root service validates the request (no symlinks, size limits,
  strict schema, 15-minute expiry), performs the action, and writes progress and the
  result to `/var/lib/local-ai-cert/`.
- **CLI**: `sudo local-ai web cert renew [--force] [--site console|api]`.

What the actions do (Caddy runs with `admin off` and has no "renew" command or API):

1. **Renew now**, inside the renewal window: restart `local-ai-caddy`. certmagic renews a
   due certificate when it loads it. The new serial is then checked on the wire.
2. **Force renewal**, outside the window: the stored `.crt/.key/.json` files are backed up
   to `/var/backups/local-ai/<op-id>/` (root, 0600) and removed in a journaled
   transaction. Caddy is restarted and obtains a new certificate. The new certificate must
   have a new serial, be valid, cover the name and be trusted. If not, the files are
   restored, given back to `local-ai-caddy`, and Caddy is restarted
   (`local-ai rollback <op-id>` works too). Each forced renewal uses one of Let's
   Encrypt's **5 certificates per exact set of names per 7 days**. The limit is 50 per
   registered domain per 7 days, and 5 failed validations per name per hour pause new
   attempts. Testing against the staging CA first is **not offered**: it would need port
   80, which the running Caddy holds, and a configuration change that stops serving the
   production certificate. The pre-flight checks cover the usual causes instead.
3. **provided** mode: there is nothing to renew. Upload the new chain (PEM, leaf first)
   and key on the page, or run `sudo local-ai web cert install --cert FILE --key FILE`.
   The upload is checked: PEM format, key matches, names cover the domain, not expired,
   chain order. It is installed with backups (key 0600, owned by `local-ai-caddy`), then
   Caddy is restarted. The served fingerprint must match the upload, otherwise the
   previous certificate is restored.
4. **internal** mode: Caddy's local CA renews automatically. The page only shows
   information.

Sources and dates (renewal window, Let's Encrypt lifetimes and profiles, issuer names,
rate limits) are in `docs/research/tls-certificates.md`. In short: certmagic
`DefaultRenewalWindowRatio = 1/3` (verified 2026-12-15). Let's Encrypt `classic` is 90
days today, 64 days from 2027-02-10 and 45 days from 2028-02-16 (letsencrypt.org,
2025-12-02). `tlsserver` is 45 days. `shortlived` is about 6 days (GA 2026-01-15). This is
why thresholds follow each certificate's lifetime.

## Grafana

The console links to Grafana under `/grafana/` when `web.grafana_proxy` is true. Grafana
must then be configured for the sub-path:

```ini
[server]
root_url = %(protocol)s://%(domain)s:%(http_port)s/grafana/
serve_from_sub_path = true
```

## JSON API

Under `/admin/api/`, authenticated by the session (plus `X-CSRF-Token` for POST) or by an
admin-scope bearer token (`Authorization: Bearer lai_...`). Mutating calls require
`{"confirm": true}` in the body and return a job id; poll `GET /admin/api/jobs/<id>`.

`status`, `models`, `catalog`, `runtimes`, `gpu`, `usage`, `jobs`, `inventory`, `live`,
`security/latest`, `certificates`; POST `certificates/check`, `models/install`, `runtimes/<name>/<action>`,
`runtimes/<name>/switch`, `tokens`, `tokens/<id>/revoke`, `inventory/refresh`,
`security/scan`, `security/sbom`; GET `security/sbom/<id>/download`.

AI pages: `/admin/api/ai/...` (overview, runtime parameters, presets, routing, history,
export/import, playground, benchmarks, planner, hardware/tuning); listed in
[ai-console.md](ai-console.md#json-api). Configuration changes accept `"dry_run": true`
(diff only) besides `"confirm": true`.

## Development

`local-ai web serve --dev` runs the application on `127.0.0.1:8090` over plain HTTP with
demo data (including a Let's Encrypt-like certificate and a simulated renewal on the
Certificates page) and a temporary root; the generated admin password is written to
`<temporary root>/dev-password` (mode 0600), never printed.

## Versions (checked 2026-12-15)

fastapi 0.168.1, uvicorn 0.57.0, Jinja2 3.1.6, python-multipart 0.0.34, argon2-cffi
25.1.0, cryptography 51.0.1 (extra `web`); htmx 2.0.11 (0BSD); Pico.css 2.1.1 (MIT,
checked 2026-12-16); Caddy 2.11.9 (Apache-2.0).
