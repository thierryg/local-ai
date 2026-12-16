"""Component pins and update checks (``components:`` section of ``config.yaml``).

A pin written here **replaces** the packaged pin of the same component (the files under
``config/`` shipped in the wheel) on this host, so an update applied from the console or the
CLI is an ordinary, reviewable configuration change: it lands in the configuration history,
in ``local-ai config export`` bundles and can be declared by the Ansible role
(``localai_component_pins``, ``localai_model_revisions``).

Rule I-2 applies: a pin is accepted only with integrity data (SHA-256 of every downloaded
file, or a registry manifest digest). ``unverified: true`` is the explicit, loudly reported
exception (``--allow-unverified-download``). See ``docs/administration/component-updates.md``.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, field_validator, model_validator

from local_ai_infra.settings.base import StrictModel

PIN_KEYS: tuple[str, ...] = (
    "llama_cpp",
    "vllm",
    "ollama",
    "openwebui",
    "librechat",
    "mongodb",
    "node_exporter",
    "smartctl_exporter",
    "prometheus",
    "alertmanager",
    "loki",
    "alloy",
    "grafana",
    "dcgm_exporter",
    "amd_device_metrics_exporter",
    "caddy",
)
"""Components whose pin can be overridden (keys of ``components.pins``)."""

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION = re.compile(r"^v?\d+(\.\d+){0,3}([.+-][A-Za-z0-9.+-]{1,40})?$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
_IMAGE = re.compile(r"^[a-z0-9.-]+(:\d+)?/[a-z0-9._/-]{1,200}$")
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
_SHA1 = re.compile(r"^[0-9a-f]{40}$")
_REVISION = re.compile(r"^([0-9a-f]{40}|sha256:[0-9a-f]{64})$")
_HTTPS = re.compile(r"^https://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s\"'<>\\`]*)?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PinFile(StrictModel):
    name: str = Field(pattern=_NAME.pattern)
    sha256: str = ""
    size: int | None = Field(default=None, gt=0)

    @field_validator("sha256")
    @classmethod
    def _sha(cls, value: str) -> str:
        value = value.lower()
        if value and not _SHA256.match(value):
            raise ValueError("sha256 must be 64 lowercase hex digits (or empty: unverified)")
        return value


class PinAsset(StrictModel):
    arch: str = Field(pattern=r"^[a-z0-9_]{2,16}$")
    backend: str = Field(pattern=r"^[a-z0-9_-]{2,16}$")
    files: list[PinFile] = Field(min_length=1, max_length=8)


class ComponentPin(StrictModel):
    """One pinned upstream release with its integrity data and provenance."""

    version: str = Field(pattern=_VERSION.pattern)
    build: str | None = Field(default=None, pattern=r"^b\d{1,7}$")
    """llama.cpp release build tag carrying the binaries."""
    commit: str | None = None
    assets: list[PinAsset] = Field(default_factory=list, max_length=32)
    """llama.cpp release assets per (arch, backend)."""
    sha256: dict[str, str] = Field(default_factory=dict)
    """Release archive SHA-256 per architecture (``amd64``/``arm64``)."""
    url: str | None = None
    """Archive URL template (``{version}``, ``{arch}``) when it differs from the packaged one."""
    checksums_url: str | None = None
    image: str | None = None
    tag: str | None = None
    digest: str | None = None
    """Registry manifest digest (multi-arch index digest when the tag is multi-arch)."""
    source: str
    """Official page the pin was read from (release page or API URL)."""
    verified: str
    """Date (UTC) the integrity data was read from the official source."""
    unverified: bool = False
    """Explicit exception to rule I-2 (``--allow-unverified-download``), reported loudly."""

    @field_validator("commit")
    @classmethod
    def _commit(cls, value: str | None) -> str | None:
        if value is not None and value and not _SHA1.match(value):
            raise ValueError("commit must be a full 40-hex SHA")
        return value or None

    @field_validator("sha256")
    @classmethod
    def _arch_sha(cls, value: dict[str, str]) -> dict[str, str]:
        out = {}
        for arch, digest in value.items():
            if arch not in ("amd64", "arm64"):
                raise ValueError(f"sha256: unknown architecture {arch!r} (amd64, arm64)")
            if not _SHA256.match(digest.lower()):
                raise ValueError(f"sha256.{arch}: 64 lowercase hex digits expected")
            out[arch] = digest.lower()
        return out

    @field_validator("url", "checksums_url", "source")
    @classmethod
    def _https(cls, value: str | None) -> str | None:
        if value is not None and not _HTTPS.match(value.replace("{", "").replace("}", "")):
            raise ValueError("must be an https:// URL")
        return value

    @field_validator("image")
    @classmethod
    def _image(cls, value: str | None) -> str | None:
        if value is not None and not _IMAGE.match(value):
            raise ValueError("image must be a registry reference (registry/name)")
        return value

    @field_validator("tag")
    @classmethod
    def _tag(cls, value: str | None) -> str | None:
        if value is not None and not _TAG.match(value):
            raise ValueError("invalid image tag")
        return value

    @field_validator("digest")
    @classmethod
    def _digest(cls, value: str | None) -> str | None:
        if value is not None and not _DIGEST.match(value):
            raise ValueError("digest must be 'sha256:<64 hex>'")
        return value

    @field_validator("verified")
    @classmethod
    def _date(cls, value: str) -> str:
        if not _DATE.match(value):
            raise ValueError("verified must be a YYYY-MM-DD date")
        return value

    @model_validator(mode="after")
    def _integrity(self) -> ComponentPin:
        files = [f for a in self.assets for f in a.files]
        has = (
            bool(self.digest) or bool(self.sha256) or (bool(files) and all(f.sha256 for f in files))
        )
        if not has and not self.unverified:
            raise ValueError(
                "a pin needs integrity data (digest, sha256 per architecture, or the sha256 "
                "of every asset file); 'unverified: true' is the explicit exception (I-2)"
            )
        return self

    @property
    def integrity(self) -> bool:
        files = [f for a in self.assets for f in a.files]
        return (
            bool(self.digest) or bool(self.sha256) or (bool(files) and all(f.sha256 for f in files))
        )


class ComponentCheckSettings(StrictModel):
    enabled: bool = True
    """Daily read-only check (``local-ai-component-check.timer``)."""
    notify_security: bool = True
    """E-mail the administrators about security-relevant updates (needs SMTP)."""
    cache_hours: float = Field(default=12.0, ge=0.0, le=168.0)
    """Results younger than this are served from the cache (``Check now`` forces)."""
    include_prereleases: bool = False
    tool_source: Literal["none", "pypi", "github"] = "none"
    """Where releases of local-ai-infra itself are published. ``none``: no public release
    channel is known (the package is not on pypi.org as of 2026-12-15)."""
    tool_index: str = "https://pypi.org/pypi"
    """PyPI-compatible JSON API base (``<index>/<package>/json``)."""
    tool_package: str = Field(
        default="local-ai-infra", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"
    )
    tool_repo: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$"
    )
    """GitHub ``owner/repo`` when ``tool_source: github``."""

    @field_validator("tool_index")
    @classmethod
    def _index(cls, value: str) -> str:
        if not _HTTPS.match(value):
            raise ValueError("tool_index must be an https:// URL")
        return value.rstrip("/")


class ComponentsSettings(StrictModel):
    pins: dict[str, ComponentPin] = Field(default_factory=dict)
    model_revisions: dict[str, str] = Field(default_factory=dict)
    """Catalog id -> pinned revision (HF commit SHA or Ollama manifest digest) to serve."""
    check: ComponentCheckSettings = ComponentCheckSettings()

    @field_validator("pins")
    @classmethod
    def _keys(cls, value: dict[str, ComponentPin]) -> dict[str, ComponentPin]:
        unknown = sorted(set(value) - set(PIN_KEYS))
        if unknown:
            raise ValueError(f"unknown component(s) {unknown} (one of {', '.join(PIN_KEYS)})")
        return value

    @field_validator("model_revisions")
    @classmethod
    def _revisions(cls, value: dict[str, str]) -> dict[str, str]:
        for model, revision in value.items():
            if not re.match(r"^[a-z0-9][a-z0-9._-]{0,79}$", model):
                raise ValueError(f"model_revisions: invalid catalog id {model!r}")
            if not _REVISION.match(revision):
                raise ValueError(f"model_revisions.{model}: full commit SHA or sha256: digest")
        return value


__all__ = [
    "PIN_KEYS",
    "ComponentCheckSettings",
    "ComponentPin",
    "ComponentsSettings",
    "PinAsset",
    "PinFile",
]
