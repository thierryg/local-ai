# Data model

The tool keeps its state in plain files: JSON for state, YAML for configuration. Each file
is written atomically through a transaction. This page describes the entities and their
relations as implemented in `models/schema.py`, `models/store.py`, `core/transaction.py`,
`services/rollback.py` and `settings/`.

## 1. Entity-relationship diagram

```mermaid
erDiagram
    CATALOG_ENTRY ||--o{ REPO_FILE : "files at pinned sha"
    CATALOG_ENTRY ||--o| ARCHITECTURE : "config.json geometry"
    CATALOG_ENTRY ||--|| SOURCE : "hf_repo or ollama"
    CATALOG_ENTRY ||--o| OLLAMA_MANIFEST : "registry digest"
    OLLAMA_MANIFEST ||--o{ OLLAMA_LAYER : contains
    CATALOG_ENTRY ||--o{ LOCK_ENTRY : "installed revisions"
    LOCK_ENTRY ||--o{ LOCKED_FILE : "verified files"
    JOURNAL_OPERATION ||--o{ ACTION : "ordered steps"
    ACTION }o--o| MANAGED_FILE : "write_file / remove_file"
    ACTION }o--o| BACKUP_FILE : "previous content"
    SETTINGS ||--|| SERVER_SECTION : server
    SETTINGS ||--|| RUNTIMES_SECTION : runtimes
    SETTINGS ||--|| MODELS_SECTION : models
    SETTINGS ||--|| MONITORING_SECTION : monitoring
    SETTINGS ||--|| SECURITY_SECTION : security
    SETTINGS ||--|| CLIENTS_SECTION : clients
    MODELS_SECTION ||--o{ MODEL_SELECTION : selected
    MODEL_SELECTION }o--|| CATALOG_ENTRY : "id references"
    SECURITY_SECTION ||--o{ LOCK_ENTRY : "allow_pickle / allow_remote_code by repo@sha"

    CATALOG_ENTRY {
        string id PK
        string name
        string organization
        string category
        bool curated
        int parameters
        int active_parameters
        int context_length
        string license
        string sha "pinned commit"
        string retrieved_at "ISO 8601 UTC"
        json provenance "field to label"
        list sha_history
    }
    SOURCE {
        string hf_repo
        string ollama
    }
    REPO_FILE {
        string path
        int size
        string sha256 "lfs.oid"
        string blob_oid "git SHA-1"
    }
    ARCHITECTURE {
        int num_hidden_layers
        int num_key_value_heads
        int head_dim
        int sliding_window
        int kv_lora_rank
        int num_experts
        bool has_auto_map
    }
    OLLAMA_MANIFEST {
        string digest
    }
    OLLAMA_LAYER {
        string media_type
        string digest
        int size
    }
    LOCK_ENTRY {
        string id FK
        string source "hf or ollama"
        string repo
        string sha
        string license
        string license_class
        string license_accepted_at
        string quantization
        string installed_at
        bool active
        string store_path
    }
    LOCKED_FILE {
        string path
        int size
        string sha256
    }
    JOURNAL_OPERATION {
        string op_id PK "YYYYMMDDTHHMMSSZ-6hex"
        string name "install, tune, models-install..."
        string status "committed, failed-no-rollback, rolled-back, rollback-failed"
        string time
    }
    ACTION {
        string kind "write_file, remove_file, mkdir, run, custom"
        string description
        json details "path, backup, undo argv"
    }
    MANAGED_FILE {
        string path PK
        string sha256 "last content written by local-ai"
    }
    BACKUP_FILE {
        string path "/var/backups/local-ai/OP-ID/..."
    }
    MODEL_SELECTION {
        string id
        string runtime
        string quantization
        int context_length
        string alias
    }
    SERVER_SECTION {
        string service_user
        string bind_address
        int api_port
        bool tls
        bool allow_lan
    }
    SECURITY_SECTION {
        bool require_token
        list allow_pickle
        list allow_remote_code
        bool enforce_min_versions
        int token_bytes
    }
```

## 2. Storage of each entity

| Entity | File | Writer | Reader |
|---|---|---|---|
| Catalog entry | `config/catalog/seed.yaml` (bootstrap, shipped), `/var/lib/local-ai/catalog/catalog.json` | `models refresh`, `models install` | `models list / inspect`, installer, web console |
| Lock entry | `/var/lib/local-ai/models.lock` | `models install / update / switch / remove` | `models verify`, runtimes (served set), `local-ai models list --installed` |
| Journal operation | `/var/lib/local-ai/journal/<op-id>.json` | every `Transaction` with at least one action | `local-ai rollback --list`, `local-ai rollback <op-id>`, Ansible `rollback` role |
| Managed file | `/var/lib/local-ai/managed-files.json` | `Transaction.write_file` / `remove_file` | conflict detection (exit 13), rollback safety |
| Backup file | `/var/backups/local-ai/<op-id>/<original path>` (0600) | `Transaction` before replacing a file | rollback |
| Settings | packaged `config/defaults.yaml` < `/etc/local-ai/config.yaml` (or `--config`) < `LOCAL_AI__SECTION__KEY` | operator, installer, web console (`ConfigEditor` whitelist) | every command (`AppContext.settings`) |
| Web settings | `/etc/local-ai/web.yaml` (`web:` section) < `LOCAL_AI__WEB__KEY` | installer web step | web console, Caddy rendering |
| Tuning state | `/var/lib/local-ai/tuning/applied.json` | `tune apply` | `tune status`, `tune revert` |

## 3. Invariants

- Unknown configuration keys are errors (`StrictModel`, `extra="forbid"`). A typo fails
  with exit 5 instead of being ignored.
- A lock entry always names a commit SHA. Every locked file has a 64-hex SHA-256.
- The provenance label of a catalog field is one of `official-api`, `official-card`,
  `community`, `estimated`, `unverified` (decision D-08).
- Only actions of kind `custom` (in-process callbacks) cannot be replayed by
  `local-ai rollback`. They are reported as *manual action*.
- Configuration is data: YAML is parsed with `yaml.safe_load` and validated by pydantic.
