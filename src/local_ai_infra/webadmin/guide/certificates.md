# Certificates

Caddy terminates TLS for the console, the API and the chat. **Certificates** shows each
site's certificate (issuer, names, expiry) and a banner warns before expiry.

- `letsencrypt`: renewed automatically by Caddy (ports 80/443 must be reachable).
- `internal`: a local CA; install its root certificate on client machines.
- `provided`: upload a new certificate and key on the page; Caddy is restarted.

Private keys are never displayed or downloadable from the console.

Long form: `docs/administration/web-console.md`.
