"""Catalog data model (decision D-08).

Every fact that can change over time carries a **provenance label** and the catalog entry
carries the ISO 8601 UTC time it was retrieved, so the operator can tell an official API
value from an estimate. Labels follow ``docs/research/models.md`` §0:

=================  ==========================================================  ==========
Label              Meaning                                                     models.md
=================  ==========================================================  ==========
``official-api``   Read from the publisher's repo through the source API        O-API
``official-card``  Read from the publisher's model card, blog or GitHub card    O-card
``community``      Third-party source (community conversion or mirror)         C
``estimated``      Computed by local-ai-infra from official inputs             E
``unverified``     Not confirmed from a primary source (or unknown: ``null``)  U
=================  ==========================================================  ==========
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Provenance = Literal["official-api", "official-card", "community", "estimated", "unverified"]
PROVENANCE_LABELS: tuple[str, ...] = (
    "official-api",
    "official-card",
    "community",
    "estimated",
    "unverified",
)

Category = Literal[
    "llm", "reasoning", "code", "vision", "audio", "embedding", "reranker", "image", "other"
]
CATEGORIES: tuple[str, ...] = (
    "llm",
    "reasoning",
    "code",
    "vision",
    "audio",
    "embedding",
    "reranker",
    "image",
    "other",
)

# Facts whose provenance is tracked. A null value is always "unverified".
FACT_FIELDS: tuple[str, ...] = (
    "parameters",
    "active_parameters",
    "context_length",
    "modalities",
    "license",
    "license_name",
    "license_url",
    "gated",
    "formats",
    "quantizations",
    "runtimes",
    "created_at",
    "last_modified",
    "sha",
    "repo_weights_bytes",
    "architecture",
    "files",
    "ollama_manifest",
)

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
OCI_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
HF_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
OLLAMA_REF_RE = re.compile(
    r"^[a-z0-9][a-z0-9._-]{0,63}(/[a-z0-9][a-z0-9._-]{0,63})?:[A-Za-z0-9._-]{1,64}$"
)
ENTRY_ID_RE = r"^[a-z0-9][a-z0-9._-]{0,79}$"


def utc_now() -> str:
    """Current time as ISO 8601 UTC with a ``Z`` suffix (second precision)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class RepoFile(_Model):
    """One file of a repository at a pinned commit (from the HF ``tree`` endpoint)."""

    path: str
    size: int = Field(ge=0)
    sha256: str | None = None
    """``lfs.oid``: SHA-256 of the content (LFS files only)."""
    blob_oid: str | None = None
    """Git blob SHA-1 (``oid``), used to verify small non-LFS files."""

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        parts = value.split("/")
        if value.startswith("/") or any(p in ("", ".", "..") for p in parts) or "\\" in value:
            raise ValueError(f"unsafe repository path: {value!r}")
        return value

    @field_validator("sha256")
    @classmethod
    def _sha256(cls, value: str | None) -> str | None:
        if value is not None and not SHA256_RE.match(value):
            raise ValueError("sha256 must be 64 lowercase hex digits")
        return value


class OllamaLayer(_Model):
    media_type: str
    digest: str = Field(pattern=OCI_DIGEST_RE.pattern)
    size: int = Field(ge=0)


class OllamaManifest(_Model):
    digest: str = Field(pattern=OCI_DIGEST_RE.pattern)
    """Manifest digest (``Docker-Content-Digest`` or SHA-256 of the manifest bytes)."""
    layers: list[OllamaLayer] = Field(default_factory=list)

    @property
    def model_layer(self) -> OllamaLayer | None:
        for layer in self.layers:
            if layer.media_type == "application/vnd.ollama.image.model":
                return layer
        return None

    @property
    def total_size(self) -> int:
        return sum(layer.size for layer in self.layers)


class Architecture(_Model):
    """Attention/MoE parameters read from ``config.json`` at the pinned SHA (models.md §5)."""

    model_type: str | None = None
    num_hidden_layers: int | None = None
    num_attention_heads: int | None = None
    num_key_value_heads: int | None = None
    head_dim: int | None = None
    hidden_size: int | None = None
    max_position_embeddings: int | None = None
    sliding_window: int | None = None
    layer_types: list[str] | None = None
    hybrid_override_pattern: str | None = None
    """Nemotron-H style layer pattern (``*`` = attention layer)."""
    num_global_key_value_heads: int | None = None
    global_head_dim: int | None = None
    kv_lora_rank: int | None = None
    qk_rope_head_dim: int | None = None
    num_experts: int | None = None
    num_experts_per_tok: int | None = None
    has_auto_map: bool = False
    """``config.json`` declares ``auto_map``: the model needs ``trust_remote_code``."""


class Source(_Model):
    hf_repo: str | None = None
    hf_object_id: str | None = None
    """Stable repo object id (``_id``): survives organization renames."""
    ollama: str | None = None
    """Ollama ``name:tag`` (library namespace)."""

    @field_validator("hf_repo")
    @classmethod
    def _repo(cls, value: str | None) -> str | None:
        if value is not None and not HF_REPO_RE.match(value):
            raise ValueError(f"invalid Hugging Face repo id: {value!r}")
        return value

    @field_validator("ollama")
    @classmethod
    def _ollama(cls, value: str | None) -> str | None:
        if value is not None and not OLLAMA_REF_RE.match(value):
            raise ValueError(f"invalid Ollama reference (expected name:tag): {value!r}")
        return value

    @model_validator(mode="after")
    def _one_source(self) -> Source:
        if self.hf_repo is None and self.ollama is None:
            raise ValueError("a catalog entry needs an hf_repo and/or an ollama source")
        return self


class GenerationDefaults(_Model):
    """Sampling values recommended by the model card (preset keys, see apifront.presets)."""

    mode: str = Field("default", max_length=40)
    """``default`` or the card's mode name (``thinking``, ``non-thinking``, ``tool-calling``)."""
    values: dict[str, float | int | str | bool]
    source: str = Field(pattern=r"^https://huggingface\.co/[^\s]+/blob/[0-9a-f]{40}/README\.md$")
    """Model card at the commit the values were read from."""


class CatalogEntry(_Model):
    id: str = Field(pattern=ENTRY_ID_RE)
    name: str
    organization: str
    category: Category
    source: Source
    curated: bool = True
    """False for entries discovered by ``models search``: not reviewed by maintainers."""

    modalities: list[str] | None = None
    parameters: int | None = Field(default=None, ge=0)
    active_parameters: int | None = Field(default=None, ge=0)
    context_length: int | None = Field(default=None, ge=1)
    license: str | None = None
    license_name: str | None = None
    license_url: str | None = None
    gated: bool | Literal["auto", "manual"] | None = None
    formats: list[str] | None = None
    quantizations: list[str] | None = None
    runtimes: list[str] | None = None
    created_at: str | None = None
    last_modified: str | None = None
    sha: str | None = None
    """Full 40-hex commit SHA, only set after a refresh against the API."""
    seed_sha: str | None = None
    """Commit prefix recorded in the research seed table (informational, never pinned)."""
    repo_weights_bytes: int | None = Field(default=None, ge=0)
    """Sum of weight bytes in the repo (may include duplicate formats: not a memory size)."""
    architecture: Architecture | None = None
    files: list[RepoFile] | None = None
    ollama_manifest: OllamaManifest | None = None
    tags: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    generation_defaults: list[GenerationDefaults] = Field(default_factory=list)
    """Curated (seed only): sampling values published by the model card, with the source."""
    provenance: dict[str, Provenance] = Field(default_factory=dict)
    retrieved_at: str
    """ISO 8601 UTC time of the last retrieval of the facts above."""
    sha_history: list[str] = Field(default_factory=list)
    """Every SHA seen by refreshes, so installed revisions stay reproducible."""

    @field_validator("sha")
    @classmethod
    def _sha(cls, value: str | None) -> str | None:
        if value is not None and not SHA_RE.match(value):
            raise ValueError("sha must be a full 40-hex commit id")
        return value

    @field_validator("retrieved_at", "created_at", "last_modified")
    @classmethod
    def _iso(cls, value: str | None) -> str | None:
        if value is not None:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value

    @model_validator(mode="after")
    def _provenance(self) -> CatalogEntry:
        """Every fact has a label; unknown values are explicitly ``unverified``."""
        prov = dict(self.provenance)
        for name in FACT_FIELDS:
            value = getattr(self, name)
            if value is None:
                prov[name] = "unverified"
            elif name not in prov:
                raise ValueError(f"{self.id}: field {name!r} has a value but no provenance")
        unknown = set(prov) - set(FACT_FIELDS)
        if unknown:
            raise ValueError(f"{self.id}: provenance for unknown field(s) {sorted(unknown)}")
        object.__setattr__(self, "provenance", prov)
        return self

    # -- derived -----------------------------------------------------------------------
    @property
    def display_source(self) -> str:
        parts = []
        if self.source.hf_repo:
            parts.append(f"hf:{self.source.hf_repo}")
        if self.source.ollama:
            parts.append(f"ollama:{self.source.ollama}")
        return " ".join(parts)

    def weight_files(self) -> list[RepoFile]:
        return [f for f in self.files or [] if f.path.endswith((".gguf", ".safetensors"))]

    def to_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=False)
