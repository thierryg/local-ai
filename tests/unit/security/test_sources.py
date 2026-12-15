"""Official sources: CVE.org, NVD (CPE), CISA KEV, GHSA, distribution OVAL; HTTP cache."""

from __future__ import annotations

import io
from pathlib import Path

import httpx
import pytest

from local_ai_infra.core.console import Console
from local_ai_infra.security import config, net
from local_ai_infra.security.sources import cveorg, ghsa, kev, nvd, oval

from .conftest import FIXTURES, Router, cve_record, fixture_json, official_routes


@pytest.fixture
def feed(tmp_path: Path, console: Console, router: Router) -> net.FeedClient:
    sleeps: list[float] = []
    client = net.FeedClient(console, tmp_path / "cache", sleep=sleeps.append, retries=1)
    client.sleeps = sleeps  # type: ignore[attr-defined]
    return client


SOURCES = config.load_sources(Path("/nonexistent"))


def test_cveorg_record_parsing_and_states(feed: net.FeedClient, router: Router) -> None:
    official_routes(router)
    client = cveorg.CveOrgClient(feed, SOURCES["cve_org"], None)
    rec = client.get("cve-2026-34159")
    assert rec is not None
    assert rec.state == "PUBLISHED"
    assert rec.cna == "GitHub_M"
    assert rec.updated
    assert rec.fetched_at
    assert rec.url == "https://www.cve.org/CVERecord?id=CVE-2026-34159"
    assert rec.cvss
    assert rec.cvss[0].score is not None
    missing = client.get("CVE-2099-0001")
    assert missing is not None
    assert missing.state == "NOT_FOUND"
    rejected = client.get("CVE-2099-0002")
    assert rejected is not None
    assert rejected.state == "REJECTED"
    client.get("CVE-2026-34159")  # memoized
    assert router.count("cveawg.mitre.org") == 3
    with pytest.raises(ValueError, match="not a CVE id"):
        client.get("GHSA-xxxx-yyyy-zzzz")


def test_cveorg_offline_mirror(feed: net.FeedClient, tmp_path: Path, router: Router) -> None:
    mirror = tmp_path / "cvelistV5"
    path = cveorg.mirror_path(mirror, "CVE-2026-103663")
    assert path.parts[-3:] == ("2026", "103xxx", "CVE-2026-103663.json")
    path.parent.mkdir(parents=True)
    path.write_bytes((FIXTURES / "cveorg_CVE-2026-103663.json").read_bytes())
    client = cveorg.CveOrgClient(feed, SOURCES["cve_org"], mirror)
    rec = client.get("CVE-2026-103663")
    assert rec is not None
    assert rec.origin == "cvelistV5 mirror"
    assert router.requests == []


def test_nvd_cpe_matching_only(feed: net.FeedClient, router: Router) -> None:
    official_routes(router)
    client = nvd.NvdClient(feed, SOURCES["nvd"], None)
    cves = client.product_cves("a:ggml:llama.cpp")
    assert cves
    assert all(c.id.startswith("CVE-") for c in cves)
    request = router.requests[0]
    assert request.url.params["virtualMatchString"] == "cpe:2.3:a:ggml:llama.cpp"
    assert "keywordSearch" not in request.url.params
    assert "apiKey" not in request.headers


def test_nvd_configuration_ranges() -> None:
    def cve(**bounds: str) -> nvd.NvdCve:
        match = {"vulnerable": True, "criteria": "cpe:2.3:a:ollama:ollama:*:*:*:*:*:*:*:*"}
        match.update(bounds)
        item = {"cve": {"id": "CVE-2026-1", "configurations": [{"nodes": [{"cpeMatch": [match]}]}]}}
        return nvd.parse_cve(item, None)

    ranged = cve(versionStartIncluding="0.30.0", versionEndExcluding="0.33.0")
    assert nvd.match_configurations(ranged, "a:ollama:ollama", "0.31.2", scheme="semver") == (
        ">= 0.30.0, < 0.33.0"
    )
    assert nvd.match_configurations(ranged, "a:ollama:ollama", "0.33.0", scheme="semver") is None
    assert nvd.match_configurations(ranged, "a:other:ollama", "0.31.2", scheme="semver") is None
    assert nvd.fixed_from(ranged, "a:ollama:ollama") == "0.33.0"
    vague = cve()  # "*" without bounds: not asserted
    assert nvd.match_configurations(vague, "a:ollama:ollama", "0.31.2", scheme="semver") is None
    # Date-based bounds (some llama.cpp records) cannot be compared to bNNNN builds.
    item = fixture_json("nvd_vms_llamacpp.json")["vulnerabilities"][0]
    dated = nvd.parse_cve(item, None)
    assert nvd.match_configurations(dated, "a:ggml:llama.cpp", "b8000", scheme="llamacpp") is None


def test_nvd_api_key_header_and_throttle(feed: net.FeedClient, router: Router) -> None:
    official_routes(router)
    client = nvd.NvdClient(feed, SOURCES["nvd"], "secret-key")
    client.product_cves("a:ggml:llama.cpp")
    client.product_cves("a:vllm:vllm")
    assert router.requests[0].headers["apiKey"] == "secret-key"
    assert client.interval == pytest.approx(0.6)
    no_key = nvd.NvdClient(feed, SOURCES["nvd"], None)
    assert no_key.interval == pytest.approx(6.0)


def test_kev_lookup(feed: net.FeedClient, router: Router) -> None:
    official_routes(router, kev_extra=["CVE-2024-37032"])
    catalog = kev.load_kev(feed, SOURCES["kev"])
    entry = catalog.lookup("cve-2024-37032")
    assert entry is not None
    assert entry["date_added"] == "2026-12-01"
    assert catalog.lookup("CVE-2026-34159") is None
    assert catalog.version


def test_ghsa_mapping(feed: net.FeedClient, router: Router) -> None:
    official_routes(router)
    client = ghsa.GhsaClient(feed, SOURCES["ghsa"], "tok")
    advisories = client.advisories("pip", [("Jinja2", "3.1.4"), ("jinja2", "3.1.4")])
    assert router.requests[0].headers["Authorization"] == "Bearer tok"
    assert router.requests[0].headers["X-GitHub-Api-Version"] == "2022-11-28"
    hits = {a["ghsa_id"]: ghsa.affected_entries(a, "pip", "Jinja2", "3.1.4") for a in advisories}
    assert hits["GHSA-q2x7-8rv6-6q7h"]
    assert hits["GHSA-gmj6-6f8f-6699"]
    assert not hits["GHSA-gc5v-m9x4-r6x2"]  # requests advisory
    assert ghsa.fixed_version(hits["GHSA-q2x7-8rv6-6q7h"][0]) == "3.1.5"
    assert not ghsa.affected_entries(
        next(a for a in advisories if a["ghsa_id"] == "GHSA-q2x7-8rv6-6q7h"),
        "pip",
        "jinja2",
        "3.1.6",
    )


def test_ghsa_repo_advisories_llamacpp_builds(feed: net.FeedClient, router: Router) -> None:
    official_routes(router)
    client = ghsa.GhsaClient(feed, SOURCES["ghsa"], None)
    advisories = client.repo_advisories("ggml-org/llama.cpp")
    by_cve = {a["cve_id"]: a for a in advisories if a.get("cve_id")}
    vuln = by_cve["CVE-2026-34159"]["vulnerabilities"][0]
    assert vuln["vulnerable_version_range"] == "<= b7991"


def test_feed_cache_offline_and_stale(tmp_path: Path, console: Console) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"ok": 1})

    cache = tmp_path / "cache"
    online = net.FeedClient(console, cache, transport=httpx.MockTransport(handler))
    first = online.fetch_json("t", "https://example.test/a", ttl=3600)
    again = online.fetch_json("t", "https://example.test/a", ttl=3600)
    assert not first.from_cache
    assert again.from_cache
    assert len(calls) == 1
    assert all((p.stat().st_mode & 0o777) == 0o640 for p in cache.rglob("*.json"))
    offline = net.FeedClient(console, cache, offline=True)
    cached = offline.fetch_json("t", "https://example.test/a", ttl=0)
    assert cached.data == {"ok": 1}
    assert cached.from_cache
    with pytest.raises(net.FeedUnavailable):
        offline.fetch_json("t", "https://example.test/never", ttl=0)

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    down = net.FeedClient(
        console, cache, transport=httpx.MockTransport(broken), retries=1, sleep=lambda s: None
    )
    stale = down.fetch_json("t", "https://example.test/a", ttl=0)
    assert stale.stale
    assert stale.data == {"ok": 1}
    assert down.state("t").errors


def test_read_secret_never_logs(tmp_path: Path) -> None:
    out = io.StringIO()
    console = Console(stream=out, out=io.StringIO())
    secret = tmp_path / "nvd-api-key"
    secret.write_text("abc-123\n")
    secret.chmod(0o644)
    assert net.read_secret(secret, console) == "abc-123"
    assert "abc-123" not in out.getvalue()
    assert "0600" in out.getvalue()
    assert net.read_secret(tmp_path / "missing", console) is None


def _installed(name: str, version: str, source: str | None = None) -> oval.Installed:
    return oval.Installed(name, version, f"deb:{name}@{version}", source, version)


def test_oval_ubuntu_fixed_unfixed_and_kernel() -> None:
    feed = oval.load_feed(FIXTURES / "oval_ubuntu_jammy.xml")
    installed = [
        _installed("openssh-client", "1:8.9p1-3ubuntu0.6", "openssh"),
        _installed("gcc-arm-none-eabi", "15:10.3-2021.07-4"),
    ]
    evaluator = oval.Evaluator(feed, installed, "debian")
    hits = {h.definition.cves[0]["id"]: h for h in evaluator.evaluate()}
    assert set(hits) == {"CVE-2024-6387", "CVE-2002-2439"}
    assert hits["CVE-2024-6387"].packages[0][1] == "1:8.9p1-3ubuntu0.10"
    assert hits["CVE-2002-2439"].packages[0][1] is None  # no published fix
    assert evaluator.not_evaluated == 1  # kernel variable_test: not decidable offline
    patched = [_installed("openssh-client", "1:8.9p1-3ubuntu0.10", "openssh")]
    assert not list(oval.Evaluator(feed, patched, "debian").evaluate())


def test_oval_debian_source_packages() -> None:
    feed = oval.load_feed(FIXTURES / "oval_debian_trixie.xml")
    old = [oval.Installed("cyrus-imapd-bin", "1.5.19-19", "deb:x", "cyrus-imapd", "1.5.19-19")]
    hits = list(oval.Evaluator(feed, old, "debian").evaluate())
    assert hits
    assert hits[0].definition.cves[0]["id"] == "CVE-2004-1013"
    new = [oval.Installed("cyrus-imapd-bin", "1.5.19-20", "deb:x", "cyrus-imapd", "1.5.19-20")]
    assert not list(oval.Evaluator(feed, new, "debian").evaluate())


def test_oval_rhel_evr() -> None:
    feed = oval.load_feed(FIXTURES / "oval_rhel9.xml")
    old = [oval.Installed("wpa_supplicant", "1:2.9-5.el9", "rpm:wpa", "wpa_supplicant", None)]
    hits = list(oval.Evaluator(feed, old, "rhel").evaluate())
    assert hits
    assert hits[0].packages[0][1] == "1:2.10-2.el9"
    assert hits[0].definition.severity == "Moderate"
    new = [oval.Installed("wpa_supplicant", "1:2.10-2.el9", "rpm:wpa", "wpa_supplicant", None)]
    assert not list(oval.Evaluator(feed, new, "rhel").evaluate())


def test_cve_record_helper_shape() -> None:
    rec = cveorg.parse_record(cve_record("CVE-2026-1", cna="VulDB"), "2026-12-15T00:00:00Z", "api")
    assert rec.cna == "VulDB"
    assert rec.cvss[0].score == 7.5
