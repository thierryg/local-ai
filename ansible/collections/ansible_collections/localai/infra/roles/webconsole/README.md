# Role `localai.infra.webconsole`

Web administration console (Caddy TLS) through local-ai web setup.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `webconsole`

(Re)configure the web console with local-ai web setup

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_webconsole_http_port` | int | see defaults/main.yml | Plain HTTP port (redirect and ACME HTTP-01). |
| `localai_webconsole_extra_names` | list[str] | `[]` | Extra certificate names or IP addresses (internal mode). |
| `localai_webconsole_acme_staging` | bool | `false` | Use the Let's Encrypt staging CA (tests). |
| `localai_webconsole_caddy_source` | str (``, `release-binary`, `system`) | `''` | Caddy installation source (tool default when empty). |
| `localai_webconsole_allow_unverified_download` | bool | `false` | Pass --allow-unverified-download. |
| `localai_webconsole_skip_verify` | bool | `false` | Pass --skip-verify. |

## `webconsole` (entry point `admins`)

Create the missing console administrators (localai_admins) with local-ai web set-password

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_admins` | list[dict] | `[]` | Administrators to create when absent; see role common. |
| `localai_admins[].username` | str | **required** | Login. |
| `localai_admins[].password` | str | **required** | Initial password (vault). Secret (no_log). |
| `localai_admins[].email` | str | see defaults/main.yml | Alert e-mail (applied by entry point alerts). |

## `webconsole` (entry point `alerts`)

CVE alert e-mail policy and administrators' alert addresses (local-ai security alerts)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_admins` | list[dict] | `[]` | Administrators; the `email` of each existing one is applied (idempotent). |
| `localai_admins[].username` | str | **required** | Login. |
| `localai_admins[].password` | str | **required** | Initial password (vault; not used here). Secret (no_log). |
| `localai_admins[].email` | str | see defaults/main.yml | Alert e-mail. |
| `localai_smtp_alert_recipients` | list[str] | `[]` | Extra CVE alert recipients (shared mailboxes); empty = recipients left as set in the console. |
| `localai_cve_alert_enabled` | bool | see defaults/main.yml | CVE alert e-mails; unset (null) = on when SMTP is enabled. |
| `localai_cve_alert_min_severity` | str (`critical`, `high`, `medium`, `low`) | `high` | Lowest severity that alerts (CISA KEV findings always alert). |
| `localai_cve_alert_digest` | bool | `true` | One e-mail per scan (false = one e-mail per finding). |
| `localai_cve_alert_max_per_day` | int | `6` | Alert e-mails per rolling 24 hours (1-100, checked by the tool). |
| `localai_cve_alert_include_models` | bool | `true` | Also alert on AI models rated high or critical risk. |
