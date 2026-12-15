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
| `localai_clients` | dict | `{}` | clients section. |
| `localai_clients.base_url` | str | see defaults/main.yml | Public URL clients use. |
| `localai_clients.default_model` | str | see defaults/main.yml | Default served model for generated client configs. |
| `localai_clients.max_context_tokens` | int | see defaults/main.yml | Context limit advertised to clients (>= 1024). |
| `localai_config_extra` | dict | `{}` | Deep-merged last; for schema keys this role does not know yet. Still validated by the tool. |
| `localai_manage_service_account` | bool | `true` | Create the service user and group before the tool runs. |
| `localai_hf_token` | str | `""` (secret) | Hugging Face token (Ansible Vault). Written 0600 to /etc/local-ai/tokens/hf_token. Secret (no_log). |

## `config` (entry point `render`)

Render config.yaml to a local file (no host change)

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_config_render_dest` | path | **required** | Destination of the rendered file. |
