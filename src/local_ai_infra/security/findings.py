"""Finding: one vulnerability affecting one component, with its sources of record."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.security.cvss import Cvss, Severity, best, severity_from_score


@dataclass
class SourceRef:
    """Where a fact comes from. ``role``: ``record`` (CVE.org), ``match`` (who said the
    component is affected), ``enrichment`` (NVD scores, KEV)."""

    name: str
    url: str
    role: str
    last_modified: str | None = None
    fetched_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "url": self.url,
            "role": self.role,
            "last_modified": self.last_modified,
            "fetched_at": self.fetched_at,
        }


@dataclass
class Finding:
    id: str
    component_ref: str
    component: str
    version: str | None
    summary: str = ""
    aliases: list[str] = field(default_factory=list)
    affected: str | None = None
    fixed: str | None = None
    severity_label: str | None = None
    """Qualitative rating published by a source when no CVSS score is available."""
    cvss: list[Cvss] = field(default_factory=list)
    cwes: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    sources: list[SourceRef] = field(default_factory=list)
    matched_by: list[str] = field(default_factory=list)
    cna: str | None = None
    record_state: str | None = None
    """CVE.org record state (PUBLISHED / REJECTED) or None when not checked."""
    record_updated: str | None = None
    record_published: str | None = None
    kev: dict[str, Any] | None = None
    unfixed: bool = False
    parses_models: bool = False
    third_party_only: bool = False
    suppression: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def is_cve(self) -> bool:
        return self.id.upper().startswith("CVE-")

    @property
    def confirmed(self) -> bool:
        """Backed by an official publisher.

        * Third-party candidates (OSV, grype, osv-scanner) need a PUBLISHED CVE.org record.
        * Matches made by a source of record (CNA advisory, NVD, distribution feed) are
          confirmed unless CVE.org says the record was REJECTED.
        """
        if self.third_party_only:
            return self.is_cve and self.record_state == "PUBLISHED"
        return self.record_state != "REJECTED"

    @property
    def source_kind(self) -> str:
        if self.third_party_only and not self.confirmed:
            return "third-party (unconfirmed)"
        return "official"

    @property
    def fetched_at(self) -> str | None:
        record = next((s for s in self.sources if s.role == "record"), None)
        return record.fetched_at if record else None

    @property
    def best_cvss(self) -> Cvss | None:
        return best(self.cvss)

    @property
    def score(self) -> float | None:
        chosen = self.best_cvss
        return chosen.score if chosen else None

    @property
    def severity(self) -> Severity:
        chosen = self.best_cvss
        if chosen is not None:
            return severity_from_score(chosen.score)
        return Severity.parse(self.severity_label)

    @property
    def suppressed(self) -> bool:
        return self.suppression is not None

    @property
    def kind(self) -> str:
        return "CVE" if self.is_cve else "advisory (not a CVE)"

    def add_source(self, ref: SourceRef) -> None:
        if not any(s.name == ref.name and s.url == ref.url for s in self.sources):
            self.sources.append(ref)

    def add_alias(self, alias: str) -> None:
        if alias and alias != self.id and alias not in self.aliases:
            self.aliases.append(alias)

    def advice(self) -> str:
        if self.fixed and "esm" in self.fixed:
            return (
                f"fixed only in Ubuntu Pro (ESM) {self.fixed}: enable Ubuntu Pro "
                "(free for personal use) or remove the package"
            )
        if self.fixed:
            return f"upgrade {self.component} to >= {self.fixed}"
        if self.unfixed:
            return "no fix published by the vendor yet: mitigate (exposure, sandboxing) or remove"
        return "check the advisory for a fixed version"

    def to_dict(self) -> dict[str, Any]:
        chosen = self.best_cvss
        return {
            "id": self.id,
            "kind": self.kind,
            "aliases": self.aliases,
            "component_ref": self.component_ref,
            "component": self.component,
            "version": self.version,
            "summary": self.summary,
            "severity": self.severity.label,
            "score": chosen.score if chosen else None,
            "cvss": [c.to_dict() for c in self.cvss],
            "cwes": self.cwes,
            "affected": self.affected,
            "fixed": self.fixed,
            "fixed_version": self.fixed,
            "unfixed": self.unfixed,
            "advice": self.advice(),
            "references": self.references[:15],
            "sources": [s.to_dict() for s in self.sources],
            "matched_by": self.matched_by,
            "cna": self.cna,
            "record_state": self.record_state,
            "record_updated": self.record_updated,
            "last_modified": self.record_updated,
            "fetched_at": self.fetched_at,
            "record_published": self.record_published,
            "confirmed": self.confirmed,
            "source_kind": self.source_kind,
            "kev": self.kev is not None,
            "kev_details": self.kev,
            "parses_models": self.parses_models,
            "third_party_only": self.third_party_only,
            "suppression": self.suppression,
            "notes": self.notes,
        }
