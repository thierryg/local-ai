"""Value objects of component updates: current pin, candidate, plan, outcome."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Kind = Literal["models", "runtimes", "chat", "monitoring", "tool"]
KINDS: tuple[str, ...] = ("models", "runtimes", "chat", "monitoring", "tool")
KIND_LABELS = {
    "models": "Models",
    "runtimes": "Runtimes",
    "chat": "Chat front ends",
    "monitoring": "Monitoring & TLS",
    "tool": "local-ai tool",
}
ApplyMode = Literal["managed", "advisory"]
"""``managed``: local-ai installs the update. ``advisory``: shown with its changelog and
integrity data, installed by the operator (Ollama, the tool itself)."""

COMPONENT_ID_RE = re.compile(r"^[a-z]{2,12}:[A-Za-z0-9._-]{1,80}$")


@dataclass
class Integrity:
    """Integrity data of a candidate, all read from the official source."""

    kind: str
    """``hf-lfs-sha256``, ``ollama-manifest``, ``github-asset-digest``, ``oci-digest``,
    ``pypi-sha256`` or ``none``."""
    values: dict[str, str] = field(default_factory=dict)
    """Name (file, architecture, tag) -> digest."""
    verified: bool = False
    """Every file the update downloads has a digest from the official source."""
    missing: list[str] = field(default_factory=list)
    """Files without a digest (the update is refused without --allow-unverified-download)."""
    signatures: str = ""
    """What the project additionally publishes (checksum file, cosign signature...)."""
    notes: list[str] = field(default_factory=list)


@dataclass
class Candidate:
    component: str
    version: str
    """Version, tag, commit SHA (models) or manifest digest (Ollama)."""
    published: str | None = None
    title: str = ""
    provenance: list[str] = field(default_factory=list)
    """Official URLs the facts were read from."""
    integrity: Integrity = field(default_factory=lambda: Integrity("none"))
    changelog_url: str | None = None
    changelog: str = ""
    """Release notes / commit titles (Markdown source, rendered escaped by the console)."""
    security: bool = False
    cves: list[str] = field(default_factory=list)
    breaking: list[str] = field(default_factory=list)
    prerelease: bool = False
    pin: dict[str, Any] = field(default_factory=dict)
    """The pin that would be written (``components.pins.<key>`` or a model revision)."""
    size_bytes: int | None = None
    size_delta: int | None = None
    license_old: str | None = None
    license_new: str | None = None
    files_changed: list[str] = field(default_factory=list)
    readme_diff: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def license_changed(self) -> bool:
        return (self.license_old or None) != (self.license_new or None) and (
            self.license_new is not None or self.license_old is not None
        )

    @property
    def fingerprint(self) -> str:
        """SHA-256 of the pin and integrity data reviewed by the administrator."""
        data = {"c": self.component, "v": self.version, "pin": self.pin, "i": self.integrity.values}
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["license_changed"] = self.license_changed
        out["fingerprint"] = self.fingerprint
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Candidate:
        values = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        integrity = values.pop("integrity", None) or {"kind": "none"}
        known = Integrity.__dataclass_fields__
        return cls(
            integrity=Integrity(**{k: v for k, v in integrity.items() if k in known}), **values
        )


@dataclass
class Current:
    component: str
    version: str | None
    """Pinned version (or revision); ``None`` when unknown."""
    installed: bool = True
    source: str = "packaged"
    """``packaged`` (wheel pin), ``config`` (components.pins), ``lock`` (models.lock)."""
    pin: dict[str, Any] = field(default_factory=dict)
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UpdatePlan:
    component: str
    name: str
    kind: str
    apply_mode: str
    current: Current
    candidate: Candidate
    config_key: str | None
    """Dotted key of ``config.yaml`` that receives the new pin."""
    restarts: list[str] = field(default_factory=list)
    disk: dict[str, Any] = field(default_factory=dict)
    rollback: str = ""
    steps: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    needs_license_acceptance: bool = False
    iac_managed: bool = False
    is_rollback: bool = False

    @property
    def allowed(self) -> bool:
        return not self.blockers

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["candidate"] = self.candidate.to_dict()
        out["allowed"] = self.allowed
        return out


@dataclass
class Status:
    """One row of the check cache: current pin, candidates, check outcome."""

    component: str
    name: str
    kind: str
    apply_mode: str
    current: Current
    candidates: list[Candidate] = field(default_factory=list)
    checked_at: str | None = None
    """Last successful check (UTC ISO 8601)."""
    attempted_at: str | None = None
    error: str | None = None
    """Last failure (source unreachable, rate limited...): the previous result is kept."""

    @property
    def latest(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None

    def to_dict(self) -> dict[str, Any]:
        latest = self.latest
        return {
            "component": self.component,
            "name": self.name,
            "kind": self.kind,
            "apply_mode": self.apply_mode,
            "current": self.current.to_dict(),
            "candidates": [c.to_dict() for c in self.candidates],
            "checked_at": self.checked_at,
            "attempted_at": self.attempted_at,
            "error": self.error,
            "update_available": latest is not None,
            "security": any(c.security for c in self.candidates),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Status:
        current = data.get("current") or {}
        return cls(
            component=str(data["component"]),
            name=str(data.get("name") or data["component"]),
            kind=str(data.get("kind") or "tool"),
            apply_mode=str(data.get("apply_mode") or "managed"),
            current=Current(
                **{k: v for k, v in current.items() if k in Current.__dataclass_fields__}
            ),
            candidates=[Candidate.from_dict(c) for c in data.get("candidates") or []],
            checked_at=data.get("checked_at"),
            attempted_at=data.get("attempted_at"),
            error=data.get("error"),
        )


__all__ = [
    "COMPONENT_ID_RE",
    "KINDS",
    "KIND_LABELS",
    "ApplyMode",
    "Candidate",
    "Current",
    "Integrity",
    "Kind",
    "Status",
    "UpdatePlan",
]
