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
