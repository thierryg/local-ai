"""Data types shared by the SBOM generator and the vulnerability scanner.

These are plain dataclasses with ``to_dict()`` so the web console, the CLI ``--json`` output
and the persisted results all serialize the same way.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class SbomFormat(StrEnum):
    CYCLONEDX = "cyclonedx"
    SPDX = "spdx"

    @property
    def suffix(self) -> str:
        return ".cdx.json" if self is SbomFormat.CYCLONEDX else ".spdx.json"


class Kind(StrEnum):
    """Where a component comes from (drives the matchers that apply to it)."""

    TOOL = "tool"
    PYTHON = "python"
    RUNTIME = "runtime"
    MONITORING = "monitoring"
    WEB = "web"
    OS_PACKAGE = "os-package"
    KERNEL = "kernel"
    DRIVER = "driver"
    MODEL = "model"
    MODEL_FILE = "model-file"
    EXTERNAL = "external"


@dataclass
class Component:
    """One inventory item. ``bom_ref`` is unique inside an SBOM."""

    bom_ref: str
    kind: Kind
    name: str
    version: str | None = None
    type: str = "library"
    """CycloneDX component type (library, application, operating-system, device-driver,
    machine-learning-model, data, file, container, firmware)."""
    purl: str | None = None
    cpe: str | None = None
    group: str | None = None
    supplier: str | None = None
    description: str | None = None
    licenses: list[str] = field(default_factory=list)
    """SPDX identifiers when classifiable, else free-text names (prefixed ``name:``)."""
    hashes: dict[str, str] = field(default_factory=dict)
    """Algorithm (CycloneDX spelling: ``SHA-256``) -> hex digest."""
    properties: dict[str, str] = field(default_factory=dict)
    external_refs: list[tuple[str, str]] = field(default_factory=list)
    """(CycloneDX externalReference type, URL)."""
    depends_on: list[str] = field(default_factory=list)
    ecosystem: str | None = None
    """Advisory ecosystem: ``pip``, ``go``, ``deb``, ``rpm``, ``github`` ..."""
    package_name: str | None = None
    """Name used by the advisory ecosystem (PyPI project, deb/rpm binary package...)."""
    source_package: str | None = None
    source_version: str | None = None
    model_card: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["kind"] = self.kind.value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Component:
        values = dict(data)
        values["kind"] = Kind(values["kind"])
        values["external_refs"] = [tuple(r) for r in values.get("external_refs", [])]
        return cls(**values)


@dataclass
class Inventory:
    """Everything the SBOM describes, plus host metadata."""

    components: list[Component]
    host: dict[str, str]
    distro: dict[str, str]
    """``id``, ``version_id``, ``codename``, ``family`` (from os-release)."""
    notes: list[str] = field(default_factory=list)

    def by_kind(self, *kinds: Kind) -> list[Component]:
        return [c for c in self.components if c.kind in kinds]


@dataclass(frozen=True)
class SbomResult:
    """A persisted SBOM (what ``list_sboms`` returns and the web console links to)."""

    path: Path
    format: SbomFormat
    component_count: int
    created_at: str
    sha256: str
    engine: str = "builtin"
    spec_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "file": self.path.name,
            "format": self.format.value,
            "component_count": self.component_count,
            "created_at": self.created_at,
            "sha256": self.sha256,
            "engine": self.engine,
            "spec_version": self.spec_version,
        }
