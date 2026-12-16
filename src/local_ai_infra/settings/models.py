"""Model selection, LoRA adapters and model-store policy."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from local_ai_infra.settings.base import StrictModel

_ID = r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$"
_NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_PUBLIC = r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,128}$"
_SHA256 = r"^[0-9a-f]{64}$"
_SOURCE = (
    r"^(local|hf:[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}@[0-9a-f]{40})$"
)
_PRINCIPAL = r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,127}$"


class ModelSelection(StrictModel):
    id: str = Field(pattern=_ID)
    """Catalog id (see ``local-ai models list``)."""
    runtime: str | None = None
    quantization: str | None = None
    context_length: int | None = Field(None, ge=256)
    alias: str | None = Field(None, pattern=_NAME)
    """Name exposed through the API (defaults to the catalog id)."""


class AdapterSettings(StrictModel):
    """A LoRA adapter registered in the model store (``models.adapters``).

    Written by ``local-ai models adapters add`` / the console (Adapters page) / Ansible
    (``localai_lora_adapters``) after the files were verified: ``files`` holds their
    SHA-256, ``rank``/``alpha``/``target_modules``/``base_model``/``architecture`` were
    read from ``adapter_config.json`` (PEFT) or the GGUF metadata. An attached adapter is
    served as its own model name, ``expose_as`` (default ``<base served name>+<name>``).
    """

    name: str = Field(pattern=_NAME)
    base: str = Field(pattern=_ID)
    """The base model: id or alias of an entry of ``models.selected``."""
    format: Literal["peft", "gguf"]
    """``peft`` (adapter_config.json + adapter_model.safetensors, vLLM) or ``gguf``
    (llama.cpp; convert with convert_lora_to_gguf.py)."""
    path: str = Field(pattern=r"^/[A-Za-z0-9._/+@-]{1,400}$")
    """Directory (peft) or ``.gguf`` file (gguf) under the model store."""
    source: str = Field("local", pattern=_SOURCE)
    """``local`` or ``hf:<org>/<repo>@<40-hex commit>``."""
    files: dict[str, str] = Field(default_factory=dict)
    """Relative path -> SHA-256 recorded at registration (re-checked before serving)."""
    base_model: str | None = Field(None, max_length=300)
    architecture: str | None = Field(None, max_length=100)
    rank: int | None = Field(None, ge=1, le=4096)
    alpha: float | None = Field(None, ge=0)
    target_modules: tuple[str, ...] = ()
    scale: float = Field(1.0, ge=0.0, le=4.0)
    attached: bool = False
    """Served (exposed through the API front) when true."""
    expose_as: str | None = Field(None, pattern=_PUBLIC)
    license: str | None = Field(None, max_length=100)
    allowed_users: tuple[str, ...] = ()
    """Non-empty: only these chat users / token owners may call the adapter."""
    allowed_groups: tuple[str, ...] = ()

    @field_validator("files")
    @classmethod
    def _files(cls, value: dict[str, str]) -> dict[str, str]:
        import re  # noqa: PLC0415

        for rel, digest in value.items():
            if rel.startswith("/") or ".." in rel.split("/") or not rel:
                raise ValueError(f"files: unsafe relative path {rel!r}")
            if not re.match(_SHA256, digest):
                raise ValueError(f"files: {rel}: not a SHA-256")
        return value

    @field_validator("allowed_users", "allowed_groups")
    @classmethod
    def _principals(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        import re  # noqa: PLC0415

        for item in value:
            if not re.match(_PRINCIPAL, item):
                raise ValueError(f"invalid user or group name {item!r}")
        return value

    @model_validator(mode="after")
    def _format_path(self) -> AdapterSettings:
        if self.format == "gguf" and not self.path.endswith(".gguf"):
            raise ValueError(f"adapter {self.name}: a gguf adapter path must be a .gguf file")
        if self.format == "peft" and self.path.endswith(".gguf"):
            raise ValueError(f"adapter {self.name}: a peft adapter path is a directory")
        return self


class ModelsSettings(StrictModel):
    selected: tuple[ModelSelection, ...] = ()
    adapters: tuple[AdapterSettings, ...] = ()
    hf_endpoint: str = "https://huggingface.co"
    min_free_disk_gib: float = Field(20.0, ge=0)
    """Refuse a download that would leave less free space than this."""
    vram_safety_margin: float = Field(0.10, ge=0, le=0.5)

    @model_validator(mode="after")
    def _adapters_unique(self) -> ModelsSettings:
        names = [a.name for a in self.adapters]
        if len(names) != len(set(names)):
            raise ValueError("models.adapters: names must be unique")
        bases = {s.id for s in self.selected} | {s.alias for s in self.selected if s.alias}
        for adapter in self.adapters:
            if adapter.attached and adapter.base not in bases:
                raise ValueError(
                    f"models.adapters: {adapter.name}: base {adapter.base!r} is not a selected "
                    "model (models.selected id or alias)"
                )
        return self
