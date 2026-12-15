"""Third-party aggregators: OSV.dev (index), grype and osv-scanner (external engines).

None of them is a source of record. They are used only to *discover candidates*:

* CVE candidates are confirmed against CVE.org (and enriched from NVD) by the scanner before
  they are reported; candidates whose record cannot be confirmed are listed separately as
  "unconfirmed (third-party)".
* Non-CVE ids (PYSEC-, GO-...) are shown as "advisory (not a CVE)" and labeled third-party.

Engines are never downloaded: ``grype`` / ``osv-scanner`` must already be on ``PATH``.
OSV batch endpoint (verified 2026-12-15): ``POST https://api.osv.dev/v1/querybatch`` with
``{"queries": [{"package": {"purl": ...}}]}`` returning ``results[].vulns[].id``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import NetworkError, PrecheckError
from local_ai_infra.security.net import FeedClient
from local_ai_infra.security.types import Component

OSV_SOURCE = "osv"
"""Feed key; labeled "OSV.dev (third-party index)" in reports."""
OSV_BATCH = 1000


@dataclass
class Candidate:
    id: str
    component_ref: str
    aliases: list[str] = field(default_factory=list)
    summary: str = ""
    fixed: str | None = None
    severity: str | None = None
    origin: str = ""
    url: str = ""

    def cve_ids(self) -> list[str]:
        return [i for i in [self.id, *self.aliases] if i.upper().startswith("CVE-")]


def osv_candidates(
    feed: FeedClient, config: dict[str, Any], components: list[Component]
) -> list[Candidate]:
    targets = [c for c in components if c.purl and c.version]
    out: list[Candidate] = []
    for start in range(0, len(targets), OSV_BATCH):
        chunk = targets[start : start + OSV_BATCH]
        body = {"queries": [{"package": {"purl": c.purl}} for c in chunk]}
        try:
            fetched = feed.fetch_json(
                OSV_SOURCE,
                str(config["url"]),
                method="POST",
                json_body=body,
                ttl=float(config.get("ttl", 86400)),
            )
        except NetworkError as exc:
            feed.state(OSV_SOURCE).errors.append(exc.message)
            return out
        results = (fetched.data or {}).get("results", []) if isinstance(fetched.data, dict) else []
        for comp, result in zip(chunk, results, strict=False):
            for vuln in (result or {}).get("vulns", []) or []:
                vid = str(vuln.get("id", ""))
                if vid:
                    out.append(
                        Candidate(
                            vid,
                            comp.bom_ref,
                            origin="osv.dev",
                            url=f"https://osv.dev/vulnerability/{vid}",
                        )
                    )
    return out


def run_engine(ctx: AppContext, engine: str, sbom_path: Path) -> list[Candidate]:
    """Run ``grype`` or ``osv-scanner`` on our CycloneDX SBOM and import the matches."""
    binary = ctx.cmd.which(engine)
    if binary is None:
        raise PrecheckError(
            f"{engine} is not installed",
            hint=f"install {engine} from its official release (local-ai never downloads it), "
            "or use --engine builtin",
        )
    if engine == "grype":
        argv = [binary, f"sbom:{sbom_path}", "-o", "json", "--quiet"]
    else:
        argv = [binary, "scan", "source", "--sbom", str(sbom_path), "--format", "json"]
    result = ctx.cmd.run(argv, mutating=False, check=False, timeout=1800)
    # osv-scanner exits 1 when vulnerabilities are found; grype exits 0 unless --fail-on.
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise PrecheckError(f"{engine} failed (exit {result.returncode}): {result.stderr[-300:]}")
    try:
        doc = json.loads(result.stdout)
    except ValueError as exc:
        raise PrecheckError(f"{engine} did not produce JSON") from exc
    return parse_grype(doc) if engine == "grype" else parse_osv_scanner(doc)


def parse_grype(doc: dict[str, Any]) -> list[Candidate]:
    out = []
    for match in doc.get("matches", []) or []:
        vuln = match.get("vulnerability") or {}
        artifact = match.get("artifact") or {}
        ref = str((artifact.get("metadata") or {}).get("bomRef") or artifact.get("purl") or "")
        aliases = [str(r.get("id")) for r in match.get("relatedVulnerabilities", []) or []]
        fixed = (vuln.get("fix") or {}).get("versions") or []
        out.append(
            Candidate(
                str(vuln.get("id", "")),
                ref,
                aliases=[a for a in aliases if a],
                summary=str(vuln.get("description", ""))[:300],
                fixed=str(fixed[0]) if fixed else None,
                severity=vuln.get("severity"),
                origin="grype",
                url=str(vuln.get("dataSource", "")),
            )
        )
    return out


def parse_osv_scanner(doc: dict[str, Any]) -> list[Candidate]:
    out = []
    for result in doc.get("results", []) or []:
        for pkg in result.get("packages", []) or []:
            info = pkg.get("package") or {}
            ref = str(info.get("purl") or f"{info.get('name')}@{info.get('version')}")
            for vuln in pkg.get("vulnerabilities", []) or []:
                out.append(
                    Candidate(
                        str(vuln.get("id", "")),
                        ref,
                        aliases=[str(a) for a in vuln.get("aliases", []) or []],
                        summary=str(vuln.get("summary", ""))[:300],
                        origin="osv-scanner",
                        url=f"https://osv.dev/vulnerability/{vuln.get('id', '')}",
                    )
                )
    return out
