"""GitHub Security Advisories (GitHub is a CNA) through the official REST API.

* Global reviewed database: ``GET https://api.github.com/advisories?ecosystem=pip&
  affects=name@version,...`` (verified 2026-12-15: the server filters by version; we still
  re-check ``vulnerable_version_range`` locally). Packages are batched; a page of 100 results
  splits the batch, so no Link-header pagination is needed.
* Repository advisories of projects without a package ecosystem (llama.cpp builds):
  ``GET https://api.github.com/repos/<owner>/<repo>/security-advisories?state=published``.

Unauthenticated limit: 60 requests/hour; a token (``GITHUB_TOKEN`` or
``/etc/local-ai/security/github-token``) is sent as ``Authorization: Bearer`` when present.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from local_ai_infra.core.errors import NetworkError
from local_ai_infra.security.net import FeedClient
from local_ai_infra.security.purl import pep503
from local_ai_infra.security.versions import ECOSYSTEM_SCHEME, in_range

SOURCE = "github-advisories"
API_VERSION = "2022-11-28"
PAGE = 100


def _norm(ecosystem: str, name: str) -> str:
    return pep503(name) if ecosystem == "pip" else name.lower()


class GhsaClient:
    def __init__(self, feed: FeedClient, config: dict[str, Any], token: str | None) -> None:
        self.feed = feed
        self.url = str(config["url"])
        self.repo_url = str(config["repo_url"])
        self.ttl = float(config.get("ttl", 86400))
        self.interval = float(config.get("interval", 1.0))
        self.batch = int(config.get("batch", 40))
        self.token = token
        self.feed.state(SOURCE).note = "token configured" if token else "anonymous (60 req/h)"

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def advisories(
        self, ecosystem: str, packages: Iterable[tuple[str, str]]
    ) -> list[dict[str, Any]]:
        """Reviewed advisories affecting any ``(name, version)`` of ``ecosystem``."""
        items = sorted({(n, v) for n, v in packages if n})
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(items), self.batch):
            for adv in self._query(ecosystem, items[i : i + self.batch]):
                out[str(adv.get("ghsa_id"))] = adv
        return list(out.values())

    def _query(self, ecosystem: str, chunk: list[tuple[str, str]]) -> list[dict[str, Any]]:
        affects = ",".join(f"{n}@{v}" if v else n for n, v in chunk)
        params = {"ecosystem": ecosystem, "affects": affects, "per_page": str(PAGE)}
        fetched = self.feed.fetch_json(
            SOURCE,
            self.url,
            params=params,
            headers=self._headers(),
            ttl=self.ttl,
            interval=self.interval,
            cache_key=f"{ecosystem}:{affects}",
        )
        data = fetched.data if isinstance(fetched.data, list) else []
        if len(data) >= PAGE and len(chunk) > 1:
            half = len(chunk) // 2
            return self._query(ecosystem, chunk[:half]) + self._query(ecosystem, chunk[half:])
        for adv in data:
            adv["_fetched_at"] = fetched.fetched_at
        return [a for a in data if isinstance(a, dict)]

    def repo_advisories(self, repo: str) -> list[dict[str, Any]]:
        try:
            fetched = self.feed.fetch_json(
                SOURCE,
                self.repo_url.format(repo=repo),
                params={"state": "published", "per_page": str(PAGE)},
                headers=self._headers(),
                ttl=self.ttl,
                interval=self.interval,
            )
        except NetworkError as exc:
            self.feed.state(SOURCE).errors.append(exc.message)
            return []
        data = fetched.data if isinstance(fetched.data, list) else []
        for adv in data:
            if isinstance(adv, dict):
                adv["_fetched_at"] = fetched.fetched_at
        return [a for a in data if isinstance(a, dict)]


def affected_entries(
    advisory: dict[str, Any], ecosystem: str, name: str, version: str, scheme: str | None = None
) -> list[dict[str, Any]]:
    """``vulnerabilities[]`` items of ``advisory`` whose range contains ``version``."""
    if advisory.get("withdrawn_at"):
        return []
    scheme = scheme or ECOSYSTEM_SCHEME.get(ecosystem, "generic")
    wanted = _norm(ecosystem, name)
    hits = []
    for vuln in advisory.get("vulnerabilities", []) or []:
        package = vuln.get("package") or {}
        eco = str(package.get("ecosystem") or "")
        if eco and eco != ecosystem:
            continue
        if _norm(ecosystem, str(package.get("name", ""))) != wanted:
            continue
        expression = str(vuln.get("vulnerable_version_range") or "")
        if not expression:
            continue
        try:
            if in_range(version, expression, scheme):
                hits.append(vuln)
        except ValueError:
            continue
    return hits


def repo_affected_entries(
    advisory: dict[str, Any], version: str, scheme: str
) -> list[dict[str, Any]]:
    """Like :func:`affected_entries` for a repository advisory.

    Repository advisories are published by the project itself; their ``package`` fields are
    free text (``ecosystem`` "" or "other", name "llama.cpp" or "ggml-org/llama.cpp", seen
    2026-12-15), so only the version range is evaluated. Ranges in another numbering (commit
    ids, "All versions before patch") never match.
    """
    if advisory.get("withdrawn_at") or advisory.get("state", "published") != "published":
        return []
    hits = []
    for vuln in advisory.get("vulnerabilities", []) or []:
        expression = str(vuln.get("vulnerable_version_range") or "").strip()
        if not expression:
            continue
        try:
            if in_range(version, expression, scheme):
                hits.append(vuln)
        except ValueError:
            continue
    return hits


def fixed_version(vuln: dict[str, Any]) -> str | None:
    first = vuln.get("first_patched_version")
    if isinstance(first, dict):
        first = first.get("identifier")
    if first:
        return str(first)
    patched = str(vuln.get("patched_versions") or "").strip()
    return patched.lstrip(">= ").strip() or None if patched else None
