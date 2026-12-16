# Role `localai.infra.verify`

Deep read-only health checks with JSON and Markdown reports.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `verify`

Deep read-only health checks and reports

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_verify_expect_services` | bool | see defaults/main.yml | Probe runtimes, API, monitoring and console (default true with systemd and the real root). |
| `localai_verify_http_timeout` | int | `10` | HTTP timeout in seconds. |
| `localai_verify_tool_version` | str | see defaults/main.yml | Expected tool version (empty = any). |
| `localai_verify_cert_min_days` | int | `14` | Minimum remaining validity of the console certificate. |
| `localai_verify_ca_file` | str | `''` | CA bundle used to validate the console certificate. |
| `localai_verify_web_host` | str | see defaults/main.yml | Host name for SNI and URL of the console checks. |
| `localai_verify_web_public_port` | int | see defaults/main.yml | Console port when web.yaml is absent. |
| `localai_verify_security_headers` | dict | see defaults/main.yml | Required headers (uri lowercase_underscore names) and expected substrings. |
| `localai_verify_stack_ports` | dict | see defaults/main.yml | Monitoring stack ports (loopback-only checks and probes). |
| `localai_verify_web_internal_port` | int | `8090` | Console application port behind Caddy. |
| `localai_verify_public_ports_extra` | list[int] | `[22]` | Other ports allowed on non-loopback addresses. |
| `localai_verify_loki_query` | str | see defaults/main.yml | LogQL selector proving log shipping. |
| `localai_verify_loki_window_hours` | int | `24` | Look-back window of the Loki query. |
| `localai_verify_models_integrity` | bool | `false` | Re-hash model files (`local-ai models verify`); slow. |
| `localai_verify_backup_max_age_days` | int | `0` | Maximum age of the newest Ansible backup (0 = not checked). |
| `localai_verify_secret_files` | list[path] | see defaults/main.yml | Files whose content must not appear in logs. |
| `localai_verify_secret_scan_paths` | list[path] | see defaults/main.yml | Directories scanned for secret values. |
| `localai_verify_write_reports` | bool | `true` | Write verify.json/.md and the fleet summary. |
| `localai_verify_fail_on_error` | bool | `true` | Fail the host on a FAILED verdict. |
| `localai_verify_api_smoke` | bool | `true` | Smoke-test the API front with local-ai api test (host token). |
| `localai_verify_smtp` | bool | `true` | Check the SMTP relay with local-ai doctor --section smtp (EHLO, no mail). |
