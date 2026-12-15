"""Curated AI-runtime advisories (``config/security/advisories.yaml``).

They complement the sources of record where an ecosystem mapping is missing (llama.cpp
builds ``bNNNN``, Ollama without GHSA). Each entry references its CVE.org record; only
entries whose ``verification.status`` is ``published`` are used, and every match is
re-confirmed against CVE.org at scan time like any other CVE.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.security.config import data_dir, read_yaml
from local_ai_infra.security.purl import pep503
from local_ai_infra.security.sources.cveorg import CVE_ID, CveOrgClient
from local_ai_infra.security.types import Component
from local_ai_infra.security.versions import SCHEMES, in_range


@dataclass(frozen=True)
class Advisory:
    id: str
    component: str
    scheme: str
    affected: str | None
    fixed: str | None
    severity: str
    summary: str
    aliases: tuple[str, ...] = ()
    parses_models: bool = False
    verification: dict[str, Any] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return self.verification.get("status") == "published" and bool(self.affected)

    @property
    def urls(self) -> list[str]:
        urls = [
            f"https://www.cve.org/CVERecord?id={self.id}",
            f"https://nvd.nist.gov/vuln/detail/{self.id}",
        ]
        urls += [
            f"https://github.com/advisories/{a}" for a in self.aliases if a.startswith("GHSA-")
        ]
        return urls


def load_advisories(path: Path | None = None) -> list[Advisory]:
    source = path or data_dir() / "advisories.yaml"
    data = read_yaml(source)
    out: list[Advisory] = []
    for index, raw in enumerate(data.get("advisories", []) or []):
        where = f"{source}: advisories[{index}]"
        if not isinstance(raw, dict):
            raise ConfigError(f"{where}: must be a mapping")
        cve_id = str(raw.get("id", ""))
        if not CVE_ID.match(cve_id):
            raise ConfigError(f"{where}: {cve_id!r} is not a CVE id (only CVE ids are curated)")
        scheme = str(raw.get("scheme", "generic"))
        if scheme not in SCHEMES:
            raise ConfigError(f"{where}: unknown scheme {scheme!r}")
        verification = raw.get("verification") or {}
        if not isinstance(verification, dict) or "status" not in verification:
            raise ConfigError(f"{where}: verification.status is mandatory")
        out.append(
            Advisory(
                id=cve_id,
                component=str(raw["component"]),
                scheme=scheme,
                affected=str(raw["affected"]) if raw.get("affected") else None,
                fixed=str(raw["fixed"]) if raw.get("fixed") else None,
                severity=str(raw.get("severity", "unknown")),
                summary=str(raw.get("summary", "")),
                aliases=tuple(str(a) for a in raw.get("aliases", []) or []),
                parses_models=bool(raw.get("parses_models", False)),
                verification=dict(verification),
            )
        )
    return out


def _component_matches(advisory: Advisory, comp: Component) -> bool:
    wanted = advisory.component.lower()
    if comp.name.lower() == wanted:
        return True
    return comp.ecosystem == "pip" and (comp.package_name or "") == pep503(wanted)


def match(
    advisories: list[Advisory], components: list[Component]
) -> list[tuple[Advisory, Component]]:
    hits = []
    for adv in advisories:
        if not adv.usable or adv.affected is None:
            continue
        for comp in components:
            if not comp.version or not _component_matches(adv, comp):
                continue
            try:
                if in_range(comp.version, adv.affected, adv.scheme):
                    hits.append((adv, comp))
            except ValueError:
                continue
    return hits


def verify(advisories: list[Advisory], client: CveOrgClient) -> list[dict[str, Any]]:
    """Re-check every entry against CVE.org (record exists and is PUBLISHED)."""
    results = []
    for adv in advisories:
        record = client.get(adv.id)
        if record is None:
            status, detail = "error", "CVE.org unreachable"
        elif record.state == "NOT_FOUND":
            status, detail = "failed", "no CVE.org record (HTTP 404)"
        elif record.state != "PUBLISHED":
            status, detail = "failed", f"record state {record.state}"
        else:
            status, detail = "published", f"CNA {record.cna}, updated {record.updated}"
        results.append(
            {
                "id": adv.id,
                "component": adv.component,
                "status": status,
                "file_status": adv.verification.get("status"),
                "consistent": status == adv.verification.get("status") or status == "error",
                "detail": detail,
                "cna": record.cna if record else None,
                "record_updated": record.updated if record else None,
            }
        )
    return results
