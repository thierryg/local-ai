"""Fixtures for the security tests: recorded official API responses and an HTTP router.

The JSON fixtures are real responses captured on 2026-12-15 (CVE.org, NVD, GitHub, CISA,
Hugging Face), trimmed; the OVAL XML files are excerpts of the real vendor feeds.
"""

from __future__ import annotations

import bz2
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_infra.security import net

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_json(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def cve_record(
    cve_id: str, *, state: str = "PUBLISHED", cna: str = "GitHub_M", score: float | None = 7.5
) -> dict[str, Any]:
    """Minimal CVE JSON 5 record shaped like cveawg.mitre.org responses."""
    metrics = []
    if score is not None:
        metrics.append(
            {
                "cvssV3_1": {
                    "baseScore": score,
                    "version": "3.1",
                    "vectorString": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N",
                }
            }
        )
    return {
        "dataType": "CVE_RECORD",
        "dataVersion": "5.2",
        "cveMetadata": {
            "cveId": cve_id,
            "state": state,
            "assignerShortName": cna,
            "datePublished": "2026-01-01T00:00:00Z",
            "dateUpdated": "2026-02-01T00:00:00Z",
        },
        "containers": {
            "cna": {
                "descriptions": [{"lang": "en", "value": f"{cve_id} test"}],
                "metrics": metrics,
                "references": [],
            }
        },
    }


Handler = Callable[[httpx.Request], httpx.Response | None]


class Router:
    """Ordered (predicate -> response) routes; records every request."""

    def __init__(self) -> None:
        self.routes: list[tuple[Callable[[httpx.Request], bool], Handler]] = []
        self.requests: list[httpx.Request] = []

    def on(self, predicate: Callable[[httpx.Request], bool], handler: Handler) -> None:
        self.routes.append((predicate, handler))

    def host(self, host: str, handler: Handler, path: str = "") -> None:
        self.on(lambda r: r.url.host == host and r.url.path.startswith(path), handler)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for predicate, handler in self.routes:
            if predicate(request):
                response = handler(request)
                if response is not None:
                    return response
        return httpx.Response(404, json={"message": "not found"})

    def count(self, host: str) -> int:
        return sum(1 for r in self.requests if r.url.host == host)


@pytest.fixture
def router(monkeypatch: pytest.MonkeyPatch) -> Iterator[Router]:
    r = Router()
    monkeypatch.setattr(net, "TRANSPORT_FACTORY", [lambda: httpx.MockTransport(r)])
    # Throttling (NVD: 6 s between requests without a key) must not slow the tests down.
    monkeypatch.setattr(net.time, "sleep", lambda seconds: None)
    return r


def ubuntu_oval_bz2() -> bytes:
    return bz2.compress(fixture_bytes("oval_ubuntu_jammy.xml"))


def official_routes(router: Router, *, kev_extra: list[str] | None = None) -> None:
    """Default responses of every official source used by a scan."""

    def cve_org(request: httpx.Request) -> httpx.Response:
        cve_id = request.url.path.rsplit("/", 1)[-1]
        path = FIXTURES / f"cveorg_{cve_id}.json"
        if path.exists():
            return httpx.Response(200, json=json.loads(path.read_text()))
        if cve_id == "CVE-2099-0001":
            return httpx.Response(404, json={"error": "CVE_RECORD_DNE"})
        if cve_id == "CVE-2099-0002":
            return httpx.Response(200, json=cve_record(cve_id, state="REJECTED"))
        return httpx.Response(200, json=cve_record(cve_id))

    def ghsa(request: httpx.Request) -> httpx.Response:
        affects = request.url.params.get("affects", "")
        if "jinja2@3.1.4" in affects.lower() or "requests@" in affects:
            return httpx.Response(200, json=fixture_json("ghsa_pip_jinja2_requests.json"))
        return httpx.Response(200, json=[])

    def repo(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=fixture_json("ghsa_repo_llamacpp.json"))

    def nvd(request: httpx.Request) -> httpx.Response:
        vms = request.url.params.get("virtualMatchString", "")
        if "ggml:llama.cpp" in vms:
            data = fixture_json("nvd_vms_llamacpp.json")
            data["totalResults"] = len(data["vulnerabilities"])
            return httpx.Response(200, json=data)
        if request.url.params.get("cveId") == "CVE-2026-34159":
            return httpx.Response(200, json=fixture_json("nvd_cve_CVE-2026-34159.json"))
        return httpx.Response(200, json={"totalResults": 0, "vulnerabilities": []})

    def kev(request: httpx.Request) -> httpx.Response:
        data = fixture_json("kev_sample.json")
        for cve_id in kev_extra or []:
            data["vulnerabilities"].append(
                {
                    "cveID": cve_id,
                    "dateAdded": "2026-12-01",
                    "dueDate": "2026-12-22",
                    "knownRansomwareCampaignUse": "Unknown",
                    "vulnerabilityName": "test entry",
                }
            )
        return httpx.Response(200, json=data)

    router.host("cveawg.mitre.org", cve_org)
    router.host("api.github.com", repo, "/repos/")
    router.host("api.github.com", ghsa, "/advisories")
    router.host("services.nvd.nist.gov", nvd)
    router.host("www.cisa.gov", kev)
    router.host(
        "security-metadata.canonical.com", lambda r: httpx.Response(200, content=ubuntu_oval_bz2())
    )
    router.host(
        "huggingface.co", lambda r: httpx.Response(200, json=fixture_json("hf_paths_info.json"))
    )
