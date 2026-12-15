"""CISA Known Exploited Vulnerabilities catalog (official JSON feed).

Feed verified 2026-12-15: ``catalogVersion``, ``dateReleased``, ``count`` and
``vulnerabilities[]`` with ``cveID``, ``dateAdded``, ``dueDate``,
``knownRansomwareCampaignUse``, ``vulnerabilityName``, ``requiredAction``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.core.errors import NetworkError
from local_ai_infra.security.net import FeedClient

SOURCE = "cisa-kev"
CATALOG_URL = "https://www.cisa.gov/known-exploited-vulnerabilities-catalog"


@dataclass
class KevCatalog:
    version: str | None = None
    released: str | None = None
    fetched_at: str | None = None
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    available: bool = False

    def lookup(self, cve_id: str) -> dict[str, Any] | None:
        entry = self.entries.get(cve_id.upper())
        if entry is None:
            return None
        return {
            "date_added": entry.get("dateAdded"),
            "due_date": entry.get("dueDate"),
            "ransomware": entry.get("knownRansomwareCampaignUse"),
            "name": entry.get("vulnerabilityName"),
            "required_action": entry.get("requiredAction"),
            "catalog_version": self.version,
            "url": CATALOG_URL,
        }


def load_kev(feed: FeedClient, config: dict[str, Any]) -> KevCatalog:
    try:
        fetched = feed.fetch_json(SOURCE, str(config["url"]), ttl=float(config.get("ttl", 43200)))
    except NetworkError as exc:
        feed.state(SOURCE).errors.append(exc.message)
        return KevCatalog()
    data = fetched.data if isinstance(fetched.data, dict) else {}
    entries = {
        str(v["cveID"]).upper(): v
        for v in data.get("vulnerabilities", []) or []
        if isinstance(v, dict) and v.get("cveID")
    }
    feed.state(SOURCE).note = f"catalog {data.get('catalogVersion')} ({len(entries)} CVEs)"
    return KevCatalog(
        version=data.get("catalogVersion"),
        released=data.get("dateReleased"),
        fetched_at=fetched.fetched_at,
        entries=entries,
        available=True,
    )
