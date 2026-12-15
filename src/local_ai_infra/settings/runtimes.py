"""Inference runtime settings (decision D-01: llama.cpp, vLLM, Ollama first)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from local_ai_infra.settings.base import StrictModel


class RuntimeSettings(StrictModel):
    enabled: bool = False
    version: str | None = None
    """Pinned upstream version/tag; ``None`` = the tool's tested default."""
    host: str = "127.0.0.1"
    port: int = Field(ge=1, le=65535)
    extra_args: tuple[str, ...] = ()
    """Additional command-line arguments (validated against an allowlist by the runtime)."""


class LlamaCppSettings(RuntimeSettings):
    port: int = 9931
    install_method: Literal["release-binary", "container", "system-package"] = "release-binary"
    backend: Literal["auto", "cpu", "cuda", "rocm", "vulkan", "sycl"] = "auto"
    models_max: int = Field(4, ge=1, le=64)
    """Router mode: maximum simultaneously loaded models."""


class VllmSettings(RuntimeSettings):
    port: int = 8000
    install_method: Literal["container", "venv"] = "container"
    gpu_memory_utilization: float = Field(0.90, gt=0.1, le=1.0)


class OllamaSettings(RuntimeSettings):
    port: int = 11434
    install_method: Literal["official-script", "existing", "container"] = "existing"
    max_loaded_models: int = Field(2, ge=1, le=32)
    keep_alive: str = "5m"


class RuntimesSettings(StrictModel):
    default: Literal["llama.cpp", "vllm", "ollama"] = "llama.cpp"
    llama_cpp: LlamaCppSettings = LlamaCppSettings(enabled=True)
    vllm: VllmSettings = VllmSettings()
    ollama: OllamaSettings = OllamaSettings()
