"""NVD (NIST) CVE API 2.0: CPE-based matching and CVSS/CWE enrichment.

Matching method (never keyword search):

1. ``GET /rest/json/cves/2.0?virtualMatchString=cpe:2.3:<part>:<vendor>:<product>`` returns
   every CVE whose applicability statements mention that product (paged, 2000 per page).
   The CPE vendor/product pairs are listed in ``config/security/components.yaml`` and were
   checked in the CPE dictionary (``/rest/json/cpes/2.0``).
2. Each CVE's ``configurations`` are evaluated **locally** against the installed version:
   a ``cpeMatch`` with ``vulnerable: true`` for that vendor/product matches when its exact
   version equals ours or our version lies in ``versionStart*/versionEnd*``.

Simplification (documented): platform conditions of ``AND`` configurations (e.g. "running on
Windows") are not evaluated, except ``target_sw`` which is compared when the component
declares one; this can over-report, never under-report.

Rate limits: 5 requests / 30 s without an API key, 50 / 30 s with one; the key is sent in the
``apiKey`` header and read from ``/etc/local-ai/security/nvd-api-key`` (never logged).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.core.errors import NetworkError
from local_ai_infra.security import cvss as cvss_mod
from local_ai_infra.security.net import FeedClient
from local_ai_infra.security.versions import SCHEMES

SOURCE = "nvd"
_METRIC_KEYS = ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30")


@dataclass
class NvdCve:
    id: str
    last_modified: str | None
    published: str | None
    status: str | None
    description: str
    cvss: list[cvss_mod.Cvss] = field(default_factory=list)
    cwes: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    configurations: list[dict[str, Any]] = field(default_factory=list)
    fetched_at: str | None = None

    @property
    def url(self) -> str:
        return f"https://nvd.nist.gov/vuln/detail/{self.id}"


def parse_cve(item: dict[str, Any], fetched_at: str | None) -> NvdCve:
    cve = item.get("cve", item)
    metrics: list[cvss_mod.Cvss] = []
    for key in _METRIC_KEYS:
        for entry in (cve.get("metrics") or {}).get(key, []) or []:
            data = entry.get("cvssData") or {}
            vector = data.get("vectorString")
            if not vector:
                continue
            label = f"NVD ({entry.get('type', '').lower() or 'n/a'}: {entry.get('source', '')})"
            score = data.get("baseScore")
            try:
                metrics.append(
                    cvss_mod.from_vector(vector, float(score) if score is not None else None, label)
                )
            except ValueError:
                continue
    cwes: list[str] = []
    for weakness in cve.get("weaknesses", []) or []:
        for desc in weakness.get("description", []) or []:
            value = str(desc.get("value", ""))
            if value.startswith("CWE-") and value not in cwes:
                cwes.append(value)
    description = next(
        (d.get("value", "") for d in cve.get("descriptions", []) if d.get("lang") == "en"), ""
    )
    return NvdCve(
        id=str(cve.get("id", "")),
        last_modified=cve.get("lastModified"),
        published=cve.get("published"),
        status=cve.get("vulnStatus"),
        description=description,
        cvss=metrics,
        cwes=cwes,
        references=[str(r["url"]) for r in cve.get("references", []) or [] if r.get("url")],
        configurations=list(cve.get("configurations", []) or []),
        fetched_at=fetched_at,
    )


def _cpe_fields(criteria: str) -> list[str]:
    # cpe:2.3:part:vendor:product:version:update:edition:language:sw_edition:target_sw:...
    parts = criteria.split(":")
    return parts + ["*"] * (13 - len(parts))


def _cmp(scheme: str, a: str, b: str) -> int | None:
    """Compare, or None when the bound uses another numbering (e.g. a date vs a bNNNN build).

    An incomparable bound never yields a match: guessing would create false positives.
    """
    try:
        return SCHEMES[scheme](a, b)
    except ValueError:
        return None


def match_configurations(
    cve: NvdCve,
    cpe: str,
    version: str,
    *,
    scheme: str = "generic",
    target_sw: str | None = None,
) -> str | None:
    """Return a description of the matching range, or None when ``version`` is not affected.

    ``cpe`` is ``<part>:<vendor>:<product>`` (as in components.yaml).
    """
    part, vendor, product = cpe.split(":", 2)
    for config in cve.configurations:
        for node in config.get("nodes", []) or []:
            if node.get("negate"):
                continue
            for match in node.get("cpeMatch", []) or []:
                if not match.get("vulnerable"):
                    continue
                fields = _cpe_fields(str(match.get("criteria", "")))
                if fields[2:5] != [part, vendor, product]:
                    continue
                sw = fields[10]
                if target_sw and sw not in ("*", "-", target_sw):
                    continue
                described = _in_match(match, fields[5], version, scheme)
                if described:
                    return described
    return None


def _in_match(match: dict[str, Any], exact: str, version: str, scheme: str) -> str | None:
    bounds = {
        k: match[k]
        for k in (
            "versionStartIncluding",
            "versionStartExcluding",
            "versionEndIncluding",
            "versionEndExcluding",
        )
        if match.get(k)
    }
    if not bounds:
        if exact in ("*", "-"):
            return None  # "all versions" without a range is too vague to assert
        return f"= {exact}" if _cmp(scheme, version, exact) == 0 else None
    ops = {
        "versionStartIncluding": ">=",
        "versionStartExcluding": ">",
        "versionEndIncluding": "<=",
        "versionEndExcluding": "<",
    }
    text = []
    for key, bound in bounds.items():
        op = ops[key]
        result = _cmp(scheme, version, str(bound))
        if result is None:
            return None
        ok = {">=": result >= 0, ">": result > 0, "<=": result <= 0, "<": result < 0}[op]
        if not ok:
            return None
        text.append(f"{op} {bound}")
    return ", ".join(text)


def fixed_from(cve: NvdCve, cpe: str) -> str | None:
    _, vendor, product = cpe.split(":", 2)
    for config in cve.configurations:
        for node in config.get("nodes", []) or []:
            for match in node.get("cpeMatch", []) or []:
                fields = _cpe_fields(str(match.get("criteria", "")))
                if fields[3:5] == [vendor, product] and match.get("versionEndExcluding"):
                    return str(match["versionEndExcluding"])
    return None


class NvdClient:
    def __init__(self, feed: FeedClient, config: dict[str, Any], api_key: str | None) -> None:
        self.feed = feed
        self.url = str(config["url"])
        self.ttl = float(config.get("ttl", 86400))
        self.per_page = int(config.get("results_per_page", 2000))
        self.api_key = api_key
        self.interval = float(
            config.get("interval_with_key", 0.6)
            if api_key
            else config.get("interval_without_key", 6.0)
        )
        self.enrich_budget = int(
            config.get("enrich_max_with_key", 300)
            if api_key
            else config.get("enrich_max_without_key", 20)
        )
        self.feed.state(SOURCE).note = "API key configured" if api_key else "no API key (slow)"

    def _headers(self) -> dict[str, str]:
        return {"apiKey": self.api_key} if self.api_key else {}

    def product_cves(self, cpe: str) -> list[NvdCve]:
        """All CVEs whose configurations mention ``<part>:<vendor>:<product>``."""
        match_string = f"cpe:2.3:{cpe}"
        out: list[NvdCve] = []
        start = 0
        while True:
            params = {
                "virtualMatchString": match_string,
                "resultsPerPage": str(self.per_page),
                "startIndex": str(start),
            }
            fetched = self.feed.fetch_json(
                SOURCE,
                self.url,
                params=params,
                headers=self._headers(),
                ttl=self.ttl,
                interval=self.interval,
                cache_key=f"vms:{match_string}:{start}",
            )
            data = fetched.data if isinstance(fetched.data, dict) else {}
            items = data.get("vulnerabilities", []) or []
            out.extend(parse_cve(i, fetched.fetched_at) for i in items)
            total = int(data.get("totalResults", 0) or 0)
            start += len(items)
            if not items or start >= total:
                return out

    def cve(self, cve_id: str) -> NvdCve | None:
        """Single CVE (enrichment). Consumes the per-scan budget; None when exhausted."""
        if self.enrich_budget <= 0:
            return None
        self.enrich_budget -= 1
        try:
            fetched = self.feed.fetch_json(
                SOURCE,
                self.url,
                params={"cveId": cve_id},
                headers=self._headers(),
                ttl=self.ttl,
                interval=self.interval,
                cache_key=f"cve:{cve_id}",
            )
        except NetworkError:
            return None
        data = fetched.data if isinstance(fetched.data, dict) else {}
        items = data.get("vulnerabilities", []) or []
        return parse_cve(items[0], fetched.fetched_at) if items else None
