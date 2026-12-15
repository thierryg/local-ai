# TLS certificates served by Caddy: renewal facts

Verified on 2026-12-15 against primary sources. Used by
`src/local_ai_infra/webadmin/certstatus.py` and `certrenew.py`, the console Certificates
page and the `TLSCert*` alert rules.

## Caddy / certmagic renewal

Sources: certmagic main `39d4023d` (2026-12-13), acmez main `8c3d90a3` (2026-10-13), Caddy
master `23ef0d17` (2026-12-02). Caddy v2.11.9 (the pinned release) uses certmagic v0.25.6
and acmez/v3 v3.1.7. Its go.mod was read, but v0.25.6 was not diffed against main. The last
commits on main do not touch renewal.

| Fact | Value | Source |
|---|---|---|
| Renewal window | `DefaultRenewalWindowRatio = 1.0 / 3.0`: renew once `now > notAfter - lifetime/3` (`currentlyInRenewalWindow`) | [certmagic `maintain.go`](https://github.com/caddyserver/certmagic/blob/master/maintain.go), [`certificates.go`](https://github.com/caddyserver/certmagic/blob/master/certificates.go) |
| Maintenance interval | `DefaultRenewCheckInterval = 10 * time.Minute` | `maintain.go` |
| Short-lived certificates | No automatic ratio change. Caddy's `renewal_window_ratio` comment suggests about 1/2 for very short lifetimes, set by hand | Caddy `modules/caddytls/automation.go` |
| ARI (RFC 9773) | Renewal time is selected inside the CA's suggested window. Override when less than 1/20 of the lifetime remains. Emergency renewal below 1/50, or under 5 check intervals | certmagic `certificates.go` `certNeedsRenewal`; certmagic [v0.21.0](https://github.com/caddyserver/certmagic/releases/tag/v0.21.0) / Caddy [v2.8.0](https://github.com/caddyserver/caddy/releases/tag/v2.8.0) (May 2024) |
| Start-up behavior | A stored certificate that is due is renewed at load. A missing certificate is obtained at once, in the background without blocking start-up | certmagic `config.go` `manageOne`; [Automatic HTTPS](https://caddyserver.com/docs/automatic-https) |
| Retries | Exponential back-off, up to 1 day between attempts, for up to 30 days | [Automatic HTTPS](https://caddyserver.com/docs/automatic-https) |
| Force renewal | No CLI command and no admin endpoint. The admin API is `admin off` here anyway. Workaround: remove the stored files and restart | Caddy CLI and admin API reference |
| Storage | `$XDG_DATA_HOME/caddy/certificates/<issuer-key>/<name>/<name>.{crt,key,json}`. Issuer keys: `acme-v02.api.letsencrypt.org-directory`, `acme-staging-v02.api.letsencrypt.org-directory`, `local` (`tls internal`) | certmagic `storage.go` KeyBuilder |
| `.json` metadata | `{"sans": [...], "issuer_data": {"url", "ca", "account", "renewal_info": {"suggestedWindow": {"start", "end"}, "_selectedTime", ...}}}` | [acmez `acme/certificate.go`](https://github.com/mholt/acmez/blob/master/acme/certificate.go), [`acme/ari.go`](https://github.com/mholt/acmez/blob/master/acme/ari.go) |

## Let's Encrypt

| Fact | Value | Source |
|---|---|---|
| Profiles | `classic` 90 days (default); `tlsserver` 45 days (since 2026-05-13); `shortlived` about 6 days (160 h, GA 2026-01-15, also allows IP addresses); `tlsclient` withdrawn 2026-07-08 | [Profiles](https://letsencrypt.org/docs/profiles/) (updated 2026-10-04); [6-day GA](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability) |
| 45-day transition | `classic` becomes 64 days on 2027-02-10 (10-day authorization reuse). It becomes 45 days on 2028-02-16 (7-hour reuse). Staging changes about a month earlier | [From 90 to 45](https://letsencrypt.org/2025/12/02/from-90-to-45/) (2025-12-02) |
| Production issuers | Intermediates carry O="Let's Encrypt". Active intermediates are Gen Y (YE1/YE2 ECDSA, YR1/YR2 RSA). R10-R14 and E5-E9 are retired | [Chains of trust](https://letsencrypt.org/certificates/) (updated 2026-11-11) |
| Staging issuers | Every intermediate CN starts with `(STAGING) ` (for example "(STAGING) Artificial Amaranth YE1"). Roots are named like "(STAGING) Pretend Pear X1". Older chains were named "Fake LE ..." | [Staging environment](https://letsencrypt.org/docs/staging-environment/) (updated 2026-04-10) |
| Rate limits | 5 certificates per exact set of names per 7 days (refill 1 per 34 h, no override). 50 per registered domain per 7 days. 5 authorization failures per name per account per hour. 300 new orders per account per 3 h. ARI-coordinated renewals are exempt | [Rate limits](https://letsencrypt.org/docs/rate-limits/) (updated 2026-08-05) |

## Consequences for local-ai

- Thresholds are derived from each certificate's own lifetime. WARNING is
  `min(web.cert_warn_days, lifetime/4)` and CRITICAL is `min(web.cert_critical_days, lifetime/8)`.
  A 6-day certificate does not warn for its whole life, and 64/45-day lifetimes need no code change.
- "Renewal overdue" means the renewal time (1/3 rule, or the ARI window) has passed by more
  than `clamp(lifetime/30, 1 h, 2 days)`. Caddy then has most likely failed ACME.
- Issuers are identified by O="Let's Encrypt" and the "(STAGING)" / "Fake LE" markers.
  Intermediate names are never listed.
- Forced renewal removes the stored files and restarts Caddy. It consumes one of the 5
  duplicate certificates per week.
- Testing against staging first is not offered. It would need port 80 (HTTP-01), which the
  running Caddy holds, plus a configuration change that stops serving the production
  certificate.
