# LoRA adapters (fine-tuning) and local model import

local-ai serves fine-tuned models in two ways. It does not train them: training happens
elsewhere (see [training and fine-tuning](../concepts/training-and-fine-tuning.md)).

- A **LoRA adapter** is served on top of an installed base model under its own model name
  (default `<base>+<name>`, for example `qwen3-8b+sql`). The base weights are shared.
- A **local model** (a full fine-tune, a merged LoRA, or a model converted by you) is
  imported into the verified model store and then served like any catalog model.

## Formats per runtime

| Runtime | Adapter format | How local-ai serves it |
|---|---|---|
| llama.cpp (b12977) | GGUF LoRA (`general.type = adapter`, `adapter.type = lora`) | `lora = <paths>` and `lora-init-without-apply = true` in the base model's section of `models.ini`; the API front adds `"lora": [{"id": N, "scale": S}]` to requests for the adapter's name. Requests for the base name run without the adapter. |
| vLLM (v0.35.0) | PEFT directory (`adapter_config.json` + `adapter_model.safetensors`) | mounted read-only at `/adapters/<name>`; `--enable-lora --max-loras N --max-lora-rank R --lora-modules <public>=/adapters/<name>`. vLLM lists and serves the adapter name itself. |
| Ollama | not managed | an `ADAPTER` line in a Modelfile plus `ollama create` is an operator step; or serve the base model with llama.cpp or vLLM |

Converting a PEFT adapter for llama.cpp is an operator step, done with the converter of the
pinned llama.cpp version (outside local-ai):

```bash
python convert_lora_to_gguf.py --base /path/to/base-hf-model --outtype f16 \
    --outfile /var/lib/local-ai/import/my-lora.gguf /path/to/peft-adapter
```

## What is checked

- **Source**: `hf:<org>/<repo>@<full 40-hex commit SHA>` (downloaded with the same secure
  downloader as models: pinned commit, SHA-256 of every file, license policy), or a local
  path. A local path must already be in the model store, or in the import directory
  `/var/lib/local-ai/import` (then it is copied into the store first). Symlinks, files
  outside these directories, pickle and code files are refused. A local adapter needs a
  license (SPDX id).
- **Base compatibility**: the adapter's declared base model (`base_model_name_or_path` of
  `adapter_config.json`, or the GGUF `general.base_model.*` keys) must match the installed
  base model's repository (quantization suffixes such as `-GGUF` are ignored), and a GGUF
  adapter's `general.architecture` must match the base model's. A mismatch is refused.
- **Format per runtime**: GGUF for llama.cpp, PEFT for vLLM. vLLM ranks above 512 are
  refused; a typed `max_lora_rank` smaller than an attached adapter's rank is refused.
- **Integrity**: the SHA-256 of the adapter files is recorded in `config.yaml` and checked
  again before every apply that attaches adapters (`local-ai models adapters verify` on
  demand).
- **Names**: the public name may not collide with a served model or another adapter.

## Access control

An adapter's public name goes through the same checks as any model name (token model
lists, chat group `allowed_models`, `routing.disabled_models`). `allowed_users` and
`allowed_groups` restrict it further: when one of them is set, only those chat users (or
members of those groups) may use it; other tokens get 403. A client cannot select adapters
itself: a `lora` field sent by a client is always removed.

## Applying

Adapters live in `config.yaml` under `models.adapters`. Register, attach, detach, scale and
remove are configuration changes: diff preview, restart of the base model's runtime and of
the API front, health check, **automatic rollback** if the runtime does not come back, and a
history entry (console, CLI or Ansible).

## Console

**Inference > Adapters (fine-tuning)** (`/admin/ai/adapters`): list (base, runtime, format,
rank / alpha, target modules, public name, scale, restrictions), register an adapter whose
files are already in the model store, attach / detach / remove. Downloads from Hugging Face
and copies from the import directory need root and are done with the CLI or Ansible; the
page shows the commands and the files found in the import directory. JSON API:
`GET/POST /admin/api/ai/adapters`.

## CLI

```bash
local-ai models adapters list
local-ai models adapters add sql --base qwen3-8b-gguf \
    --source hf:acme/qwen3-8b-sql-lora-gguf@0123456789abcdef0123456789abcdef01234567 \
    --format gguf --scale 0.8 --allow-group data --attach
local-ai models adapters add legal --base qwen3-8b-gguf \
    --source /var/lib/local-ai/import/legal.gguf --format gguf --license apache-2.0
local-ai models adapters attach legal --scale 0.5
local-ai models adapters detach legal
local-ai models adapters remove legal
local-ai models adapters verify

# Local models (full fine-tunes, merged LoRA, conversions)
local-ai models import /var/lib/local-ai/import/acme-qwen3-ft.Q4_K_M.gguf \
    --name acme-qwen3-ft --license apache-2.0 --base-model Qwen/Qwen3-8B
local-ai models import /var/lib/local-ai/import/acme-ft/ --name acme-ft \
    --license-file /var/lib/local-ai/import/acme-ft/LICENSE --accept-license
```

`models import` takes a GGUF file or a safetensors directory from the import directory,
copies the allow-listed files into the store (SHA-256 while copying, disk reserve checked),
and records them in `models.lock` with source `local`, the license class and the base model.
All mutating commands honor `--dry-run` and `--json`; `adapters add` is idempotent (an
existing registration with the same base, format and source only updates scale, public
name, allow-lists and attachment).

## Ansible

`localai_lora_adapters` (role `models`, playbook `models.yml`) and `localai_model_imports`;
see [the Ansible guide](../deployment/ansible.md). The Hugging Face token stays
`vault_localai_hf_token`.

## Removal

Detaching keeps the files and the registration; removing unregisters the adapter (files of
an `hf:` adapter stay in the store until `local-ai models remove`). Uninstalling local-ai
keeps the model store and the import directory unless `localai_uninstall_purge` (Ansible)
or a purge is requested.
