"""Model selection and model-store policy."""

from __future__ import annotations

from pydantic import Field

from local_ai_infra.settings.base import StrictModel


class ModelSelection(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
    """Catalog id (see ``local-ai models list``)."""
    runtime: str | None = None
    quantization: str | None = None
    context_length: int | None = Field(None, ge=256)
    alias: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    """Name exposed through the API (defaults to the catalog id)."""


class ModelsSettings(StrictModel):
    selected: tuple[ModelSelection, ...] = ()
    hf_endpoint: str = "https://huggingface.co"
    min_free_disk_gib: float = Field(20.0, ge=0)
    """Refuse a download that would leave less free space than this."""
    vram_safety_margin: float = Field(0.10, ge=0, le=0.5)
