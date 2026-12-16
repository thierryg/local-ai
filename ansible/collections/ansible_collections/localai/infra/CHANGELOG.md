# Changelog: localai.infra

## 0.1.0 (unreleased)

- GPU driver step: `localai_gpu_driver` (`auto` | `none` | package, passed as `--gpu-driver`)
  and `localai_gpu_driver_replace` (`--gpu-driver-replace`) in role `server`; a driver install
  reports `requires_reboot: [GPU driver]`: reboot, then run the play again.
- First version: roles common, preflight, tool, config, server, models, tuning, monitoring,
  webconsole, chat, clients, verify, backup, rollback, uninstall; filter plugin `localai.infra.*`.
- Web chat: `localai_chat_*` (front end, port, 2FA policy, `chat:` settings), `localai_admin_mfa`,
  `localai_smtp_*` (password by file), role `chat` (groups and accounts, filter `chat_names`),
  playbook `chat.yml` in `site.yml`.
- Credentials: every secret from Ansible Vault, enforced (preflight `tasks/secrets.yml`,
  `localai_secret_policy`; static test in tests/iac); `localai_nvd_api_key`,
  `localai_web_tls_key_content`, `localai_admins` (role webconsole entry point `admins`,
  playbook `users.yml`); `rotate.yml` for host-generated secrets.
- AI console settings: `localai_runtime_params` (compiled by the tool), `localai_model_presets`,
  `localai_api_routing`, `localai_api_limits` (ai-policy.yaml), `localai_model_aliases`,
  `localai_api_front_settings` (api-front.yaml); declared keys merged over the host files,
  `/etc/local-ai/iac.yaml` markers, history record (`local-ai config record`) when available.
- Model configuration: new preset keys in `localai_model_presets` (DRY, XTC, Mirostat,
  dynatemp, top_n_sigma, samplers, response_format, logit_bias, bad_words, ranges, profile,
  logprobs_allowed, enable_thinking, ...: validated by the tool), new load-time keys of
  `localai_runtime_params` (llama.cpp MoE offload, override-tensor, keep, warmup; vLLM LoRA
  limits, generation-config); preset iac.yaml markers per key (`presets.<model>.<key>`).
- Role models: `localai_lora_adapters` (+ `_prune`, filters `adapter_plan`,
  `adapter_add_args`, `adapter_errors`, entry point `validate`), `localai_model_imports`
  (`local-ai models import`); iac.yaml marker `config.yaml:models.adapters`; role verify
  check `models.adapters-served` (attached adapters listed by the API front).
- Role uninstall: `localai_uninstall_components`, `localai_uninstall_keep_data`.
- Role verify: chat login gate, API front smoke test, SMTP EHLO.
- Chat single sign-on: `localai_chat_sso_*` (flat settings, `_extra`), `localai_chat_sso_client_secret`,
  `localai_chat_sso_sync_secret` (vault), `localai_chat_sso_replace_secrets`
  (`local-ai chat sso set`, role chat).
- `localai_security_scan_schedule` (scheduled vulnerability scan), `localai_web_default_language`,
  `localai_chat_default_language`; uninstall component `security`.
- Time: `localai_timezone` (preflight check against the host zoneinfo), `localai_ntp_enabled`,
  `localai_ntp_servers`, `localai_ntp_client`, `localai_time_display`; verify check `time.sync`.
- Automatic OS updates: `localai_updates_*` (section `updates` of config.yaml).
- Component pins and update checks: `localai_component_pins`, `localai_model_revisions`,
  `localai_component_check` (section `components`; per-entry iac.yaml markers).
- Role verify: `web.local-ca` (tls_mode internal: `/etc/local-ai/public/local-ca.pem` published,
  certificate only, 0644) and `time.sync`.
- CVE alert e-mails: `localai_cve_alert_*`, `localai_smtp_alert_recipients`,
  `localai_admins[].email`; role webconsole entry point `alerts`, playbook `alerts.yml`.
