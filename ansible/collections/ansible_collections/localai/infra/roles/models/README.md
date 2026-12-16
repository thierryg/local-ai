# Role `localai.infra.models`

Model downloads, removals and revision switches through local-ai models.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `models`

Install, remove and switch models with local-ai models

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_models_install_missing` | bool | `true` | Download models of localai_models that are not installed. |
| `localai_models_absent` | list[str] | `[]` | Catalog ids to remove (all revisions). |
| `localai_models_switch` | list[dict] | `[]` | Revisions to activate (imperative; pass with -e, not in group_vars). |
| `localai_models_switch[].id` | str | **required** | Catalog id. |
| `localai_models_switch[].revision` | str | **required** | Installed commit SHA or prefix. |
| `localai_models_timeout` | int | `14400` | Seconds allowed per download. |
| `localai_model_imports` | list[dict] | `[]` | Local models imported into the verified store (local-ai models import). Give path (on the host, under <state>/import), src (controller file) or url + checksum. |
| `localai_model_imports[].name` | str | **required** | Model id (letters, digits, '.', '_', '-'). |
| `localai_model_imports[].path` | str | see defaults/main.yml | File or directory on the host, inside <state>/import. |
| `localai_model_imports[].src` | path | see defaults/main.yml | File on the controller, copied into <state>/import. |
| `localai_model_imports[].url` | str | see defaults/main.yml | HTTPS URL of one file, downloaded into <state>/import (checksum required). |
| `localai_model_imports[].checksum` | str | see defaults/main.yml | sha256:<hex> of the downloaded file. |
| `localai_model_imports[].license` | str | see defaults/main.yml | SPDX id or license name (license or license_file is required). |
| `localai_model_imports[].license_file` | str | see defaults/main.yml | License text on the host (kept next to the files). |
| `localai_model_imports[].base_model` | str | see defaults/main.yml | Model it was fine-tuned from (recorded in models.lock). |
| `localai_model_imports[].accept_license` | bool | `false` | Accept a license that needs acceptance or review. |
| `localai_lora_adapters` | list[dict] | `[]` | LoRA adapters registered and served on a selected base model (local-ai models adapters). |
| `localai_lora_adapters[].name` | str | **required** | Adapter name. |
| `localai_lora_adapters[].base_model` | str | **required** | Selected base model (id or alias of localai_models). |
| `localai_lora_adapters[].source` | str | **required** | hf:<org>/<repo>@<40-hex commit SHA>, or an absolute host path (model store or <state>/import). |
| `localai_lora_adapters[].format` | str (`gguf`, `peft`) | **required** | gguf (llama.cpp, convert with convert_lora_to_gguf.py) or peft (vLLM). |
| `localai_lora_adapters[].scale` | float | `1.0` | Adapter strength, 0 to 4. |
| `localai_lora_adapters[].attached` | bool | `true` | Serve it (false: registered only). |
| `localai_lora_adapters[].expose_as` | str | see defaults/main.yml | Public model name (default <base>+<name>). |
| `localai_lora_adapters[].allowed_users` | list[str] | `[]` | Only these chat users (empty: everyone allowed to use the name). |
| `localai_lora_adapters[].allowed_groups` | list[str] | `[]` | Only these chat groups. |
| `localai_lora_adapters[].license` | str | see defaults/main.yml | SPDX id; required for a local source (hf: the repository's license). |
| `localai_lora_adapters[].accept_license` | bool | `false` | Accept a license that needs acceptance. |
| `localai_lora_adapters[].file` | str | see defaults/main.yml | hf: glob of the adapter file(s) to download. |
| `localai_lora_adapters_prune` | bool | `false` | Remove registered adapters that localai_lora_adapters does not declare. |
