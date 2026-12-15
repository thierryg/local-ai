# Role `localai.infra.clients`

Client configurations (Claude Code, OpenCode, Aider...) on workstations.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `clients`

Generate client configurations with local-ai clients configure

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_clients_user` | str | see defaults/main.yml | Workstation account receiving the configuration (default the connection user). |
| `localai_clients_configure` | list[dict] | `[]` | Clients to configure. |
| `localai_clients_configure[].name` | str | **required** | Client name (`local-ai clients list`). |
| `localai_clients_configure[].model` | str | see defaults/main.yml | Served model id or alias. |
| `localai_clients_url` | str | `''` | Public URL of the server API. |
| `localai_clients_token_file` | str | `''` | Token file path (default <home>/.config/local-ai/token). |
| `localai_clients_token_from_host` | str | `''` | Inventory host whose api.token is copied to the workstation (0600). |
