"""Security section: scan job, findings with official sources, models, SBOM, suppressions."""

from __future__ import annotations

import datetime as dt
import time

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.webadmin import security_view
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.demo import DemoSecurity, demo_scan_report

from .conftest import audit_lines, page_csrf


@pytest.fixture
def sec(web_state: WebState, tmp_path) -> DemoSecurity:  # type: ignore[no-untyped-def]
    fake = DemoSecurity(directory=tmp_path / "sbom")
    (tmp_path / "sbom").mkdir()
    web_state.services.security = fake
    return fake


def run_job(state: WebState, location: str) -> dict:
    job = state.jobs.wait(location.rsplit("/", 1)[-1], 10)
    assert job is not None
    return job.to_dict()


def test_tabs_render_before_any_scan(admin_client: TestClient, sec: DemoSecurity) -> None:
    for tab in ("overview", "findings", "models", "sbom", "suppressions"):
        response = admin_client.get(f"/admin/security?tab={tab}")
        assert response.status_code == 200
    assert "No vulnerability scan has run yet" in admin_client.get("/admin/security").text


def test_scan_job_and_official_sources(
    admin_client: TestClient, web_state: WebState, sec: DemoSecurity
) -> None:
    csrf = page_csrf(admin_client, "/admin/security")
    assert admin_client.post("/admin/security/scan", data={}).status_code == 403
    response = admin_client.post(
        "/admin/security/scan", data={"csrf_token": csrf}, follow_redirects=False
    )
    assert run_job(web_state, response.headers["location"])["status"] == "succeeded"
    overview = admin_client.get("/admin/security").text
    assert "WARN" in overview
    assert "CISA KEV" in overview
    assert "OSV.dev (aggregator)" in overview
    assert "third-party" in overview
    findings = admin_client.get("/admin/security?tab=findings").text
    confirmed, unconfirmed = findings.split("Unconfirmed (third-party)", 1)
    assert "https://www.cve.org/CVERecord?id=CVE-2026-0001" in confirmed
    assert "https://nvd.nist.gov/vuln/detail/CVE-2026-0001" in confirmed
    assert "Known exploited (CISA KEV)" in confirmed
    assert "advisory (not a CVE)" in confirmed  # GHSA without CVE alias
    assert "CNA: GitHub_M" in confirmed
    assert "PYSEC-2026-9" not in confirmed
    assert "PYSEC-2026-9" in unconfirmed
    filtered = admin_client.get("/admin/security?tab=findings&severity=medium").text
    assert "GHSA-abcd-efgh-ijkl" in filtered.split("Unconfirmed", 1)[0]
    assert "CVE-2026-0001</strong>" not in filtered
    models = admin_client.get("/admin/security?tab=models").text
    assert "Models rarely have CVE ids" in models
    assert "qwen3-8b-q4" in models
    assert any(e["action"] == "job.security-scan" for e in audit_lines(web_state))


def test_sbom_generate_download_delete(
    admin_client: TestClient, web_state: WebState, sec: DemoSecurity
) -> None:
    csrf = page_csrf(admin_client, "/admin/security")
    for fmt in ("cyclonedx", "spdx"):
        response = admin_client.post(
            "/admin/security/sbom",
            data={"csrf_token": csrf, "format": fmt, "include_os": "1"},
            follow_redirects=False,
        )
        assert run_job(web_state, response.headers["location"])["status"] == "succeeded"
    spdx, cyclonedx = sec.list_sboms()
    download = admin_client.get(f"/admin/security/sbom/{cyclonedx['id']}/download")
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("application/vnd.cyclonedx+json")
    assert "attachment" in download.headers["content-disposition"]
    api = admin_client.get(f"/admin/api/security/sbom/{spdx['id']}/download")
    assert api.headers["content-type"].startswith("application/spdx+json")
    assert admin_client.get("/admin/security/sbom/../../etc/download").status_code == 404
    assert admin_client.get("/admin/security/sbom/0123456789abcdef/download").status_code == 404
    downloads = [e for e in audit_lines(web_state) if e["action"] == "sbom.download"]
    assert len(downloads) == 2
    page = admin_client.get("/admin/security?tab=sbom").text
    assert cyclonedx["sha256"] in page
    deleted = admin_client.post(
        f"/admin/security/sbom/{cyclonedx['id']}/delete",
        data={"csrf_token": csrf, "confirmed": "1"},
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    assert [r["id"] for r in sec.list_sboms()] == [spdx["id"]]
    assert any(e["action"] == "sbom.delete" for e in audit_lines(web_state))


def test_sbom_download_requires_auth(client: TestClient, sec: DemoSecurity) -> None:
    assert client.get("/admin/api/security/sbom/0123456789abcdef/download").status_code == 401
    assert client.get("/admin/api/security/latest").status_code == 401


def test_suppression_requires_justification_and_expiry(
    admin_client: TestClient, web_state: WebState, sec: DemoSecurity
) -> None:
    csrf = page_csrf(admin_client, "/admin/security?tab=suppressions")
    expires = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    short = admin_client.post(
        "/admin/security/suppressions",
        data={
            "csrf_token": csrf,
            "vuln_id": "CVE-2026-0001",
            "justification": "short",
            "expires": expires,
            "confirmed": "1",
        },
        follow_redirects=False,
    )
    assert short.status_code == 303
    assert sec.suppressed == []
    good = admin_client.post(
        "/admin/security/suppressions",
        data={
            "csrf_token": csrf,
            "vuln_id": "CVE-2026-0001",
            "component": "demo-lib",
            "justification": "not reachable: the vulnerable parser is never used",
            "expires": expires,
            "confirmed": "1",
        },
        follow_redirects=False,
    )
    assert good.status_code == 303
    assert sec.suppressed[0]["expires"] == expires
    assert any(e["action"] == "security.suppress" for e in audit_lines(web_state))
    too_far = (dt.date.today() + dt.timedelta(days=400)).isoformat()
    with pytest.raises(Exception, match="one year"):
        security_view.validate_suppression(
            {"vuln_id": "CVE-1", "justification": "x" * 30, "expires": too_far},
            dt.date.today(),
        )


def test_api_latest_scan_and_sbom(
    admin_client: TestClient, web_state: WebState, sec: DemoSecurity
) -> None:
    csrf = page_csrf(admin_client, "/admin/security")
    headers = {"x-csrf-token": csrf}
    assert (
        admin_client.post("/admin/api/security/scan", json={}, headers=headers).status_code == 400
    )
    scan = admin_client.post("/admin/api/security/scan", json={"confirm": True}, headers=headers)
    assert scan.status_code == 202
    web_state.jobs.wait(scan.json()["job"], 10)
    latest = admin_client.get("/admin/api/security/latest").json()
    assert latest["overview"]["totals"]["high"] == 1
    assert latest["overview"]["kev"] == 1
    sbom = admin_client.post(
        "/admin/api/security/sbom", json={"confirm": True, "format": "spdx"}, headers=headers
    )
    assert sbom.status_code == 202
    bad = admin_client.post(
        "/admin/api/security/sbom", json={"confirm": True, "format": "xml"}, headers=headers
    )
    assert bad.status_code == 400


def test_dashboard_card_and_stale_alert(admin_client: TestClient, sec: DemoSecurity) -> None:
    html = admin_client.get("/admin/partials/dashboard").text
    assert "Security" in html
    assert "No vulnerability scan has run yet" in html
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 9 * 86400))
    sec.report = demo_scan_report(created_at=old)
    html = admin_client.get("/admin/partials/dashboard").text
    assert "9 days old" in html
    assert "critical <strong>0</strong>" in html


def test_finding_classification_and_links() -> None:
    ghsa_with_cve = security_view.finding_view(
        {"id": "GHSA-aaaa-bbbb-cccc", "aliases": ["CVE-2026-7"], "severity": "high"}
    )
    assert ghsa_with_cve["kind"] == "cve"
    assert ghsa_with_cve["confirmed"]
    unsafe = security_view.finding_view(
        {"id": "CVE-2026-8", "sources": [{"name": "x", "url": "javascript:alert(1)"}]}
    )
    assert unsafe["sources"][0]["url"] is None
    assert security_view.vuln_links("bad id <x>", []) == []
