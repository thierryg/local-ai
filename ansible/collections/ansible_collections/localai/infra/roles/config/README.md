# Role `localai.infra.config`

Service account, config.yaml validated by the tool's schema, secrets from Ansible Vault.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `config`

Render /etc/local-ai/config.yaml and write secrets

Types and choices mirror the tool's pydantic schema (src/local_ai_infra/settings/).

The rendered file is then validated by that schema before it replaces the current one.

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_server` | dict | `{}` | server section. |
| `localai_server.bind_address` | str | see defaults/main.yml | Address of the authenticated API front (loopback by default, decision D-02). |
| `localai_server.api_port` | int | see defaults/main.yml | API front port (tool default 8443). |
| `localai_server.tls` | bool | see defaults/main.yml | TLS on the API front. |
| `localai_server.allow_lan` | bool | see defaults/main.yml | Explicit opt-in required to bind a non-loopback address. |
| `localai_runtime_settings` | dict | `{}` | Per-runtime sections, keyed like the schema. |
| `localai_runtime_settings.llama_cpp` | dict | see defaults/main.yml | runtimes.llama_cpp. |
| `localai_runtime_settings.llama_cpp.version` | str | see defaults/main.yml | Pinned upstream version (tool default when absent). |
| `localai_runtime_settings.llama_cpp.host` | str | see defaults/main.yml | Bind address (loopback). |
| `localai_runtime_settings.llama_cpp.port` | int | see defaults/main.yml | Port (upstream default 9931). |
| `localai_runtime_settings.llama_cpp.extra_args` | list[str] | see defaults/main.yml | Extra arguments (allowlisted by the tool). |
| `localai_runtime_settings.llama_cpp.install_method` | str (`release-binary`, `container`, `system-package`) | see defaults/main.yml | Installation method. |
| `localai_runtime_settings.llama_cpp.backend` | str (`auto`, `cpu`, `cuda`, `rocm`, `vulkan`, `sycl`) | see defaults/main.yml | Compute backend. |
| `localai_runtime_settings.llama_cpp.models_max` | int | see defaults/main.yml | Router mode, maximum loaded models (1-64). |
| `localai_runtime_settings.vllm` | dict | see defaults/main.yml | runtimes.vllm. |
| `localai_runtime_settings.vllm.version` | str | see defaults/main.yml | Pinned version. |
| `localai_runtime_settings.vllm.host` | str | see defaults/main.yml | Bind address. |
| `localai_runtime_settings.vllm.port` | int | see defaults/main.yml | Port (default 8000). |
| `localai_runtime_settings.vllm.extra_args` | list[str] | see defaults/main.yml | Extra arguments. |
| `localai_runtime_settings.vllm.install_method` | str (`container`, `venv`) | see defaults/main.yml | Installation method. |
| `localai_runtime_settings.vllm.gpu_memory_utilization` | float | see defaults/main.yml | Fraction of VRAM (0.1-1.0). |
| `localai_runtime_settings.ollama` | dict | see defaults/main.yml | runtimes.ollama. |
| `localai_runtime_settings.ollama.version` | str | see defaults/main.yml | Pinned version. |
| `localai_runtime_settings.ollama.host` | str | see defaults/main.yml | Bind address. |
| `localai_runtime_settings.ollama.port` | int | see defaults/main.yml | Port (default 11434). |
| `localai_runtime_settings.ollama.extra_args` | list[str] | see defaults/main.yml | Extra arguments. |
| `localai_runtime_settings.ollama.install_method` | str (`official-script`, `existing`, `container`) | see defaults/main.yml | Installation method. |
| `localai_runtime_settings.ollama.max_loaded_models` | int | see defaults/main.yml | Maximum loaded models (1-32). |
| `localai_runtime_settings.ollama.keep_alive` | str | see defaults/main.yml | Model keep-alive duration (e.g. 5m). |
| `localai_models_policy` | dict | `{}` | models section policy keys. |
| `localai_models_policy.hf_endpoint` | str | see defaults/main.yml | Hugging Face endpoint (mirror). |
| `localai_models_policy.min_free_disk_gib` | float | see defaults/main.yml | Refuse downloads leaving less free space. |
| `localai_models_policy.vram_safety_margin` | float | see defaults/main.yml | VRAM margin of the estimator (0-0.5). |
| `localai_monitoring` | dict | `{}` | monitoring section. |
| `localai_monitoring.enabled` | bool | see defaults/main.yml | Monitoring enabled. |
| `localai_monitoring.stack` | str (`prometheus-grafana`, `exporters-only`, `none`) | see defaults/main.yml | Stack variant. |
| `localai_monitoring.logs` | str (`loki-alloy`, `journald-only`) | see defaults/main.yml | Log pipeline. |
| `localai_monitoring.agent_port` | int | see defaults/main.yml | Metrics agent port (default 9464). |
| `localai_monitoring.agent_bind` | str | see defaults/main.yml | Metrics agent address. |
| `localai_monitoring.allow_non_loopback` | bool | see defaults/main.yml | Opt-in for non-loopback listeners. |
| `localai_monitoring.probe_interval_seconds` | int | see defaults/main.yml | Synthetic probe interval (>= 30). |
| `localai_monitoring.probe_max_tokens` | int | see defaults/main.yml | Tokens per synthetic probe. |
| `localai_monitoring.node_exporter` | bool | see defaults/main.yml | Install node_exporter. |
| `localai_monitoring.gpu_exporter` | str (`auto`, `dcgm`, `amd`, `none`) | see defaults/main.yml | GPU exporter. |
| `localai_monitoring.smartctl_exporter` | bool | see defaults/main.yml | Install smartctl_exporter. |
| `localai_monitoring.prometheus_retention` | str | see defaults/main.yml | Prometheus retention (e.g. 30d). |
| `localai_monitoring.loki_retention` | str | see defaults/main.yml | Loki retention in hours (e.g. 744h). |
| `localai_security` | dict | `{}` | security section. |
| `localai_security.require_token` | bool | see defaults/main.yml | Bearer token required on every API call. |
| `localai_security.allow_pickle` | list[str] | see defaults/main.yml | repo@sha exceptions to the pickle ban. |
| `localai_security.allow_remote_code` | list[str] | see defaults/main.yml | repo@sha exceptions to the trust_remote_code ban. |
| `localai_security.enforce_min_versions` | bool | see defaults/main.yml | Enforce CVE-driven minimum runtime versions. |
| `localai_security.token_bytes` | int | see defaults/main.yml | Token entropy in bytes (24-128). |
| `localai_security.scan_schedule` | str (`daily`, `weekly`, `off`) | see defaults/main.yml | Set with localai_security_scan_schedule instead. |
| `localai_updates_mode` | str (``, `security`, `all`, `notify`, `off`) | `''` | Automatic OS updates (`updates.mode`); null = not managed. |
| `localai_updates_schedule` | str | see defaults/main.yml | Daily update time HH:MM (`updates.schedule`). |
| `localai_updates_hold_gpu_stack` | bool | see defaults/main.yml | Hold the GPU driver and CUDA/ROCm packages (`updates.hold_gpu_stack`). |
| `localai_updates_hold_kernel` | bool | see defaults/main.yml | Hold the kernel packages (`updates.hold_kernel`). |
| `localai_updates_hold` | list[str] | see defaults/main.yml | Extra packages to hold (`updates.hold`). |
| `localai_updates_reboot` | str (``, `never`, `when-required`) | `''` | Reboot policy after updates (`updates.reboot`). |
| `localai_updates_reboot_window` | str | see defaults/main.yml | Allowed reboot window (`updates.reboot_window`), format of the tool. |
| `localai_updates_notify` | str (``, `on-change`, `always`, `errors`) | `''` | When the update result is e-mailed (`updates.notify`, needs SMTP). |
| `localai_component_pins` | dict | `{}` | Component pins (`components.pins`), keyed by component (llama_cpp, vllm, ollama, caddy, grafana...); validated by the tool's schema. Each declared component is marked IaC-managed in `/etc/local-ai/iac.yaml`. |
| `localai_model_revisions` | dict | `{}` | Model revisions (`components.model_revisions`), catalog id -> full commit SHA or `sha256:` digest. |
| `localai_component_check` | dict | `{}` | Update checks (`components.check`). |
| `localai_component_check.enabled` | bool | see defaults/main.yml | Periodic component update check (local-ai-component-check.timer). |
| `localai_component_check.notify_security` | bool | see defaults/main.yml | E-mail security updates. |
| `localai_component_check.cache_hours` | float | see defaults/main.yml | Cache of upstream release data (0-168 h). |
| `localai_component_check.include_prereleases` | bool | see defaults/main.yml | Offer pre-releases. |
| `localai_component_check.tool_source` | str (`none`, `pypi`, `github`) | see defaults/main.yml | Where to look for local-ai-infra releases. |
| `localai_component_check.tool_index` | str | see defaults/main.yml | Package index URL (tool_source pypi). |
| `localai_component_check.tool_package` | str | see defaults/main.yml | Package name on the index. |
| `localai_component_check.tool_repo` | str | see defaults/main.yml | GitHub repository owner/name (tool_source github). |
| `localai_updates_random_delay_minutes` | int | see defaults/main.yml | Random delay after the scheduled time (0-360 min). (`updates.random_delay_minutes`). |
| `localai_updates_max_runtime_minutes` | int | see defaults/main.yml | Abort an update run after this time (10-720 min). (`updates.max_runtime_minutes`). |
| `localai_updates_min_free_mb` | int | see defaults/main.yml | Free space required before updating (MiB). (`updates.min_free_mb`). |
| `localai_updates_restart_services` | bool | see defaults/main.yml | Restart services using updated libraries. (`updates.restart_services`). |
| `localai_updates_reboot_warning_days` | int | see defaults/main.yml | Warn when a required reboot is pending longer than this (days). (`updates.reboot_warning_days`). |
| `localai_updates_hold_warning_days` | int | see defaults/main.yml | Warn when held packages lag longer than this (days). (`updates.hold_warning_days`). |
| `localai_web_default_language` | str (``, `en`, `fr`, `es`, `pt`, `it`, `nl`, `de`, `zh-Hant`, `ru`, `ja`, `ko`, `id`) | `''` | Default language of the console and the chat (`web.default_language`); null = not managed. Users can change theirs. |
| `localai_chat_default_language` | str (``, `en`, `fr`, `es`, `pt`, `it`, `nl`, `de`, `zh-Hant`, `ru`, `ja`, `ko`, `id`) | `''` | Default language of the chat (`chat.default_language`) when it differs from localai_web_default_language. |
| `localai_security_scan_schedule` | str (`daily`, `weekly`, `off`) | `daily` | Scheduled vulnerability scan (systemd timer, CVE alert e-mails); rendered as `security.scan_schedule`. |
| `localai_clients` | dict | `{}` | clients section. |
| `localai_clients.base_url` | str | see defaults/main.yml | Public URL clients use. |
| `localai_clients.default_model` | str | see defaults/main.yml | Default served model for generated client configs. |
| `localai_clients.max_context_tokens` | int | see defaults/main.yml | Context limit advertised to clients (>= 1024). |
| `localai_chat_settings` | dict | `{}` | Other chat section keys, merged when the chat is enabled (enabled, frontend and public_port come from localai_chat_*). |
| `localai_chat_settings.session_idle_minutes` | int | see defaults/main.yml | Idle session lifetime (5-1440). |
| `localai_chat_settings.session_absolute_hours` | int | see defaults/main.yml | Absolute session lifetime (1-168). |
| `localai_chat_settings.login_max_failures` | int | see defaults/main.yml | Failures before a lockout (3-20). |
| `localai_chat_settings.lockout_base_seconds` | int | see defaults/main.yml | First lockout duration. |
| `localai_chat_settings.lockout_max_seconds` | int | see defaults/main.yml | Longest lockout duration. |
| `localai_chat_settings.history` | bool | see defaults/main.yml | Keep built-in UI conversations server-side. |
| `localai_chat_settings.history_retention_days` | int | see defaults/main.yml | Delete conversations older than this (0 = never). |
| `localai_chat_settings.default_models` | list[str] | see defaults/main.yml | Models a new chat user may use (empty = all). |
| `localai_chat_settings.container_engine` | str (`auto`, `podman`, `docker`) | see defaults/main.yml | Engine of the third-party front ends. |
| `localai_chat_settings.internal_port` | int | see defaults/main.yml | Loopback port of local-ai-chat.service (8091). |
| `localai_chat_settings.frontend_port` | int | see defaults/main.yml | Loopback port of the front-end container (8092). |
| `localai_chat_settings.link_ttl_hours` | int | see defaults/main.yml | Validity of e-mailed invitation and reset links (1-336 h). |
| `localai_chat_settings.personal_tokens` | bool | see defaults/main.yml | Chat users may create personal API tokens (console only, never Ansible). |
| `localai_chat_settings.personal_token_max_per_user` | int | see defaults/main.yml | Personal tokens per user (1-50). |
| `localai_chat_settings.personal_token_max_days` | int | see defaults/main.yml | Longest validity of a personal token (1-730 days). |
| `localai_runtime_params` | dict | `{}` | Typed runtime parameters keyed by runtime (`llama.cpp`, `vllm`, `ollama`), e.g. `{llama.cpp: {ctx_size: 8192}}`. Names, types and ranges are the installed tool's (runtimes/params.py); compiled into runtimes.<rt> of config.yaml. |
| `localai_model_presets` | dict | `{}` | Per-model generation presets (ai-policy.yaml presets; model name or fnmatch pattern -> preset). Validated by the tool. |
| `localai_api_routing` | dict | `{}` | Routing switches of the API front (ai-policy.yaml routing, e.g. disabled_models). |
| `localai_api_routing.disabled_models` | list[str] | see defaults/main.yml | Served models hidden and refused for every client. |
| `localai_api_limits` | dict | `{}` | Request limits and quotas of the API front (ai-policy.yaml limits). |
| `localai_api_limits.per_token` | dict | see defaults/main.yml | Default rule per client token (requests_per_minute, tokens_per_minute, max_concurrent). |
| `localai_api_limits.per_user` | dict | see defaults/main.yml | Default rule per chat user. |
| `localai_api_limits.groups` | dict | see defaults/main.yml | Rules per chat group. |
| `localai_api_limits.users` | dict | see defaults/main.yml | Rules per chat user. |
| `localai_api_limits.tokens` | dict | see defaults/main.yml | Rules per token client label. |
| `localai_api_limits.max_input_tokens` | int | see defaults/main.yml | Estimated prompt size cap (0 = none). |
| `localai_api_limits.max_output_tokens` | int | see defaults/main.yml | Output cap (0 = none). |
| `localai_api_limits.models` | dict | see defaults/main.yml | Per-model concurrency and queue. |
| `localai_model_aliases` | dict | `{}` | Model aliases of the API front (api-front.yaml model_map; fnmatch keys -> served model). |
| `localai_api_front_settings` | dict | `{}` | Other api_front keys (api-front.yaml), validated by the tool's schema. |
| `localai_config_merge_existing` | bool | `true` | Merge the declared keys over the host's config.yaml (undeclared keys stay as the console wrote them). |
| `localai_config_record_history` | bool | `true` | Record Ansible changes in the configuration history (local-ai config record, actor ansible) when available. |
| `localai_runtime_compiled` | dict | `{}` | Internal (compiled runtime parameters). |
| `localai_config_existing` | dict | `{}` | Internal (current host config.yaml). |
| `localai_config_extra` | dict | `{}` | Deep-merged last; for schema keys this role does not know yet. Still validated by the tool. |
| `localai_manage_service_account` | bool | `true` | Create the service user and group before the tool runs. |
| `localai_hf_token` | str | `""` (secret) | Hugging Face token (Ansible Vault). Written 0600 to /etc/local-ai/tokens/hf_token. Secret (no_log). |

## `config` (entry point `render`)

Render config.yaml to a local file (no host change)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_config_render_dest` | path | **required** | Destination of the rendered file. |

## `config` (entry point `render_ai`)

Render ai-policy.yaml and api-front.yaml to a local directory (no host change)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_config_render_dir` | path | **required** | Directory receiving ai-policy.yaml and api-front.yaml. |
