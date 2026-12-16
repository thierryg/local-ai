# Security and CVE scans

**Security** scans the installed software (Python packages, runtimes, OS packages,
containers) against public vulnerability databases (NVD, GitHub advisories, CVE.org, CISA
KEV, distribution feeds), checks installed model files and generates an SBOM (CycloneDX or
SPDX).

- Run a scan from the page or with `sudo local-ai security scan`.
- An NVD API key and a GitHub token raise the rate limits: set them on **Credentials**.
- Suppress a finding only with a written justification; suppressions are listed and
  audited.

Treat findings marked "Known exploited (CISA KEV)" first.

## E-mail alerts

When SMTP is configured, every scan e-mails the administrators about **new** findings
(high and critical by default; known exploited ones always). Set your address in
**Settings → Alert e-mail**; shared mailboxes and the policy (minimum severity, digest,
daily limit, AI models) are on **E-mail (SMTP) → Security alerts**. "Send test CVE alert"
checks delivery with a fake finding marked TEST. A failed alert is shown on the Security
page and retried at the next scan; findings already reported are never repeated, and
suppressed findings are never e-mailed.

