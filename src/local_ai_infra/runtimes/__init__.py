"""Inference runtimes managed by local-ai (Strategy + Factory).

>>> from local_ai_infra.runtimes import get_runtime
>>> get_runtime("llama.cpp").name
'llama.cpp'
"""

from __future__ import annotations

from local_ai_infra.runtimes.base import (
    Endpoint,
    HealthResult,
    PlannedStep,
    Runtime,
    RuntimeRegistry,
    RuntimeStatus,
    ServedModel,
)
from local_ai_infra.runtimes.llamacpp import LlamaCpp
from local_ai_infra.runtimes.ollama import Ollama
from local_ai_infra.runtimes.versions import RuntimeVersions, load_versions
from local_ai_infra.runtimes.vllm import Vllm

REGISTRY = RuntimeRegistry()
for _cls in (LlamaCpp, Vllm, Ollama):
    REGISTRY.register(_cls)


def get_runtime(name: str, versions: RuntimeVersions | None = None) -> Runtime:
    """Factory: return the strategy for ``name`` (``UsageError`` when unknown)."""
    return REGISTRY.create(name, versions)


def runtime_names() -> list[str]:
    return REGISTRY.names()


__all__ = [
    "REGISTRY",
    "Endpoint",
    "HealthResult",
    "LlamaCpp",
    "Ollama",
    "PlannedStep",
    "Runtime",
    "RuntimeStatus",
    "ServedModel",
    "Vllm",
    "get_runtime",
    "load_versions",
    "runtime_names",
]
