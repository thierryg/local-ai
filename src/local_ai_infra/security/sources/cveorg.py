"""CVE Program (CVE.org) records: the authoritative source for every CVE id we report.

Read path, in order:

1. A local mirror of https://github.com/CVEProject/cvelistV5 (``cves/<year>/<NNxxx>/<id>.json``)
   when configured and present (offline / air-gapped hosts).
2. The CVE Services public endpoint ``GET https://cveawg.mitre.org/api/cve/<id>`` (verified
   2026-12-15: no authentication for published records, CVE JSON 5.x ``dataVersion`` 5.2).

From the record we keep: state (PUBLISHED / REJECTED), the assigning CNA, publication and
update dates, the English description, CNA and ADP (e.g. CISA-ADP "Vulnrichment") CVSS
metrics, CWE ids and references.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_infra.core.errors import NetworkError
from local_ai_infra.security import cvss as cvss_mod
from local_ai_infra.security.net import FeedClient, iso, utc_now

SOURCE = "cve.org"
CVE_ID = re.compile(r"^CVE-\d{4}-\d{4,}$")
_METRIC_KEYS = {"cvssV4_0": "4.0", "cvssV3_1": "3.1", "cvssV3_0": "3.0"}


@dataclass
class CveRecord:
    id: str
    state: str
    cna: str | None = None
    published: str | None = None
    updated: str | None = None
    title: str | None = None
    description: str = ""
    cvss: list[cvss_mod.Cvss] = field(default_factory=list)
    cwes: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    affected: list[dict[str, Any]] = field(default_factory=list)
    fetched_at: str | None = None
    origin: str = "CVE Services API"

    @property
    def url(self) -> str:
        return f"https://www.cve.org/CVERecord?id={self.id}"


def mirror_path(mirror: Path, cve_id: str) -> Path:
    """``CVE-2026-34159`` -> ``<mirror>/cves/2026/34xxx/CVE-2026-34159.json``."""
    _, year, number = cve_id.split("-")
    bucket = (number[:-3] or "0") + "xxx"
    return mirror / "cves" / year / bucket / f"{cve_id}.json"


def _metrics(container: dict[str, Any], provider: str) -> list[cvss_mod.Cvss]:
    out: list[cvss_mod.Cvss] = []
    for metric in container.get("metrics", []) or []:
        if not isinstance(metric, dict):
            continue
        for key, version in _METRIC_KEYS.items():
            data = metric.get(key)
            if not isinstance(data, dict) or not data.get("vectorString"):
                continue
            score = data.get("baseScore")
            try:
                out.append(
                    cvss_mod.from_vector(
                        str(data["vectorString"]),
                        float(score) if score is not None else None,
                        provider,
                    )
                )
            except ValueError:
                out.append(cvss_mod.Cvss(version, str(data["vectorString"]), None, provider))
    return out


def _cwes(container: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for problem in container.get("problemTypes", []) or []:
        for desc in problem.get("descriptions", []) or []:
            cwe = desc.get("cweId")
            if cwe and cwe not in found:
                found.append(str(cwe))
    return found


def parse_record(doc: dict[str, Any], fetched_at: str | None, origin: str) -> CveRecord:
    meta = doc.get("cveMetadata") or {}
    cve_id = str(meta.get("cveId", ""))
    containers = doc.get("containers") or {}
    cna = containers.get("cna") or {}
    description = next(
        (
            d.get("value", "")
            for d in cna.get("descriptions", [])
            if d.get("lang", "").startswith("en")
        ),
        "",
    )
    if not description:
        rejected = cna.get("rejectedReasons") or []
        description = rejected[0].get("value", "") if rejected else ""
    provider = (cna.get("providerMetadata") or {}).get("shortName") or meta.get(
        "assignerShortName", "CNA"
    )
    metrics = _metrics(cna, f"CNA {provider}")
    cwes = _cwes(cna)
    for adp in containers.get("adp", []) or []:
        name = (adp.get("providerMetadata") or {}).get("shortName") or "ADP"
        metrics.extend(_metrics(adp, f"ADP {name}"))
        cwes.extend(c for c in _cwes(adp) if c not in cwes)
    refs = [str(r["url"]) for r in cna.get("references", []) or [] if r.get("url")]
    return CveRecord(
        id=cve_id,
        state=str(meta.get("state", "UNKNOWN")),
        cna=meta.get("assignerShortName"),
        published=meta.get("datePublished"),
        updated=meta.get("dateUpdated"),
        title=cna.get("title"),
        description=description,
        cvss=metrics,
        cwes=cwes,
        references=refs,
        affected=list(cna.get("affected", []) or []),
        fetched_at=fetched_at,
        origin=origin,
    )


class CveOrgClient:
    def __init__(self, feed: FeedClient, config: dict[str, Any], mirror: Path | None) -> None:
        self.feed = feed
        self.url = str(config["url"])
        self.ttl = float(config.get("ttl", 259200))
        self.interval = float(config.get("interval", 0.05))
        self.mirror = mirror if mirror is not None and mirror.is_dir() else None
        self._memo: dict[str, CveRecord | None] = {}

    def get(self, cve_id: str) -> CveRecord | None:
        """Return the record, or None when CVE.org has no such id (HTTP 404)."""
        cve_id = cve_id.strip().upper()
        if not CVE_ID.match(cve_id):
            raise ValueError(f"not a CVE id: {cve_id!r}")
        if cve_id in self._memo:
            return self._memo[cve_id]
        record = self._from_mirror(cve_id) or self._from_api(cve_id)
        self._memo[cve_id] = record
        return record

    def _from_mirror(self, cve_id: str) -> CveRecord | None:
        if self.mirror is None:
            return None
        path = mirror_path(self.mirror, cve_id)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            mtime = path.stat().st_mtime
        except (OSError, ValueError):
            return None
        fetched = iso(datetime.fromtimestamp(mtime, UTC))
        state = self.feed.state(SOURCE)
        state.status = "ok"
        state.note = f"cvelistV5 mirror {self.mirror}"
        if state.fetched_at is None or fetched < state.fetched_at:
            state.fetched_at = fetched
        return parse_record(doc, fetched, "cvelistV5 mirror")

    def _from_api(self, cve_id: str) -> CveRecord | None:
        try:
            fetched = self.feed.fetch_json(
                SOURCE,
                self.url.format(id=cve_id),
                ttl=self.ttl,
                interval=self.interval,
                not_found_ok=True,
            )
        except NetworkError:
            return None
        if fetched.data is None:
            return CveRecord(id=cve_id, state="NOT_FOUND", fetched_at=fetched.fetched_at)
        if not isinstance(fetched.data, dict):
            return None
        return parse_record(fetched.data, fetched.fetched_at, "CVE Services API")


def now() -> str:
    return iso(utc_now())
