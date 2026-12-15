"""End-to-end scans against mocked official sources (no network)."""

from __future__ import annotations

import datetime as dt
import io
import json

import httpx
import pytest
from typer.testing import CliRunner

from local_ai_infra.cli import security
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.security import add_suppression, latest_results, list_suppressions
from local_ai_infra.security import inventory as inv_mod
from local_ai_infra.security.findings import Finding
from local_ai_infra.security.report import render_markdown
from local_ai_infra.security.scan import scan_vulnerabilities
from local_ai_infra.security.types import Component, Inventory, Kind

from .conftest import Router, official_routes

TODAY = dt.date(2026, 12, 15)


def inventory() -> Inventory:
    comps = [
        Component("tool:local-ai-infra", Kind.TOOL, "local-ai-infra", "0.1.0", "application"),
        Component(
            "pypi:jinja2@3.1.4",
            Kind.PYTHON,
            "Jinja2",
            "3.1.4",
            purl="pkg:pypi/jinja2@3.1.4",
            ecosystem="pip",
            package_name="Jinja2",
        ),
        Component(
            "pypi:requests@2.33.0",
            Kind.PYTHON,
            "requests",
            "2.33.0",
            purl="pkg:pypi/requests@2.33.0",
            ecosystem="pip",
            package_name="requests",
        ),
        Component(
            "runtime:llama.cpp@b7900",
            Kind.RUNTIME,
            "llama.cpp",
            "b7900",
            "application",
            purl="pkg:github/ggml-org/llama.cpp@b7900",
        ),
        Component(
            "deb:openssh-client:amd64@1:8.9p1-3ubuntu0.6",
            Kind.OS_PACKAGE,
            "openssh-client",
            "1:8.9p1-3ubuntu0.6",
            ecosystem="deb",
            package_name="openssh-client",
            source_package="openssh",
            source_version="1:8.9p1-3ubuntu0.6",
        ),
        Component(
            "deb:gcc-arm-none-eabi:amd64@15:10.3-2021.07-4",
            Kind.OS_PACKAGE,
            "gcc-arm-none-eabi",
            "15:10.3-2021.07-4",
            ecosystem="deb",
            package_name="gcc-arm-none-eabi",
        ),
    ]
    return Inventory(
        comps, {}, {"id": "ubuntu", "version_id": "22.04", "codename": "jammy", "family": "debian"}
    )


def run(ctx: AppContext, **kwargs: object):  # type: ignore[no-untyped-def]
    kwargs.setdefault("include_models", False)
    return scan_vulnerabilities(ctx, inventory=inventory(), today=TODAY, **kwargs)  # type: ignore[arg-type]


def test_scan_official_sources(app_ctx: AppContext, router: Router) -> None:
    official_routes(router, kev_extra=["CVE-2026-34159"])
    report = run(app_ctx)
    ids = {f.id for f in report.findings}
    assert {"CVE-2024-56326", "CVE-2024-56201"} <= ids  # GHSA (pip), confirmed on CVE.org
    assert "CVE-2026-34159" in ids  # llama.cpp repository advisory + curated
    assert "CVE-2024-6387" in ids  # Ubuntu OVAL, fixed in 1:8.9p1-3ubuntu0.10
    assert "CVE-2002-2439" not in ids  # no published fix: counted apart
    assert report.unfixed
    # Unfixed OS CVEs are counted, not listed, so they are not fetched one by one.
    assert not any("CVE-2002-2439" in str(r.url) for r in router.requests)
    assert report.status == "critical"
    assert report.exceeds("high")
    assert not report.exceeds("none")
    data = report.to_dict()
    llama = next(f for f in data["findings"] if f["id"] == "CVE-2026-34159")
    assert llama["kev"] is True
    assert llama["confirmed"] is True
    assert llama["source_kind"] == "official"
    urls = {s["url"] for s in llama["sources"]}
    assert "https://www.cve.org/CVERecord?id=CVE-2026-34159" in urls
    assert any(u.startswith("https://github.com/") for u in urls)
    for src in llama["sources"]:
        assert set(src) >= {"name", "url", "last_modified", "fetched_at"}
    assert llama["cna"]
    assert llama["last_modified"]
    assert llama["fetched_at"]
    ssh = next(f for f in data["findings"] if f["id"] == "CVE-2024-6387")
    assert ssh["fixed_version"] == "1:8.9p1-3ubuntu0.10"
    assert {"cve.org", "nvd", "cisa-kev", "github-advisories", "oval-ubuntu"} <= set(
        data["sources"]
    )
    assert all(s["fetched_at"] for s in data["sources"].values() if s["status"] == "ok")
    # Persisted: JSON (0640) + CycloneDX VDR, and latest pointers.
    assert report.path is not None
    assert (report.path.stat().st_mode & 0o777) == 0o640
    vdr = json.loads(report.path.with_suffix(".vdr.cdx.json").read_text())
    assert any(v["id"] == "CVE-2026-34159" for v in vdr["vulnerabilities"])
    latest = latest_results(app_ctx)
    assert latest["report"]["status"] == "critical"
    md = render_markdown(latest["report"])
    assert "## Sources" in md
    assert "cve.org/CVERecord?id=CVE-2024-6387" in md


def test_rejected_and_unknown_ids_are_dropped(app_ctx: AppContext, router: Router) -> None:
    def ghsa(request: httpx.Request) -> httpx.Response | None:
        if "/advisories" not in request.url.path or "affects" not in request.url.params:
            return None
        return httpx.Response(
            200,
            json=[
                {
                    "ghsa_id": "GHSA-aaaa-bbbb-cccc",
                    "cve_id": "CVE-2099-0002",
                    "type": "reviewed",
                    "severity": "high",
                    "html_url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc",
                    "summary": "rejected upstream",
                    "identifiers": [],
                    "vulnerabilities": [
                        {
                            "package": {"ecosystem": "pip", "name": "requests"},
                            "vulnerable_version_range": "<= 2.33.0",
                            "first_patched_version": "2.33.1",
                        }
                    ],
                },
                {
                    "ghsa_id": "GHSA-dddd-eeee-ffff",
                    "cve_id": None,
                    "type": "reviewed",
                    "severity": "medium",
                    "html_url": "https://github.com/advisories/GHSA-dddd-eeee-ffff",
                    "summary": "no CVE assigned",
                    "identifiers": [],
                    "vulnerabilities": [
                        {
                            "package": {"ecosystem": "pip", "name": "requests"},
                            "vulnerable_version_range": "<= 2.33.0",
                            "first_patched_version": None,
                        }
                    ],
                },
            ],
        )

    router.on(lambda r: r.url.host == "api.github.com", ghsa)
    official_routes(router)
    data = run(app_ctx, include_os_packages=False).to_dict()
    ids = {f["id"]: f for f in data["findings"]}
    assert "CVE-2099-0002" not in ids  # REJECTED on CVE.org
    assert any("CVE-2099-0002" in r["id"] for r in data["rejected"])
    advisory = ids["GHSA-dddd-eeee-ffff"]
    assert advisory["kind"] == "advisory (not a CVE)"
    assert advisory["source_kind"] == "official"


def test_osv_candidates_are_confirmed_or_flagged(app_ctx: AppContext, router: Router) -> None:
    def osv(request: httpx.Request) -> httpx.Response:
        queries = json.loads(request.content)["queries"]
        results = []
        for q in queries:
            if q["package"]["purl"].startswith("pkg:pypi/requests@"):
                results.append({"vulns": [{"id": "PYSEC-2099-1"}, {"id": "CVE-2099-0001"}]})
            else:
                results.append({})
        return httpx.Response(200, json={"results": results})

    router.host("api.osv.dev", osv)
    official_routes(router)
    data = run(app_ctx, include_os_packages=False, use_osv=True).to_dict()
    unconfirmed = {f["id"]: f for f in data["unconfirmed"]}
    assert "CVE-2099-0001" in unconfirmed  # unknown to CVE.org (404)
    assert unconfirmed["CVE-2099-0001"]["confirmed"] is False
    assert unconfirmed["CVE-2099-0001"]["source_kind"] == "third-party (unconfirmed)"
    assert not data["sources"]["osv"]["official"]


def test_offline_uses_cache_and_labels_age(app_ctx: AppContext, router: Router) -> None:
    official_routes(router)
    run(app_ctx, include_os_packages=False)
    before = len(router.requests)
    report = run(app_ctx, include_os_packages=False, offline=True)
    assert len(router.requests) == before
    data = report.to_dict()
    assert data["offline"] is True
    assert all(s["from_cache"] for s in data["sources"].values() if s["status"] == "ok")


def test_no_source_at_all_is_a_network_error(app_ctx: AppContext) -> None:
    with pytest.raises(LocalAIError) as info:
        run(app_ctx, include_os_packages=False, offline=True)
    assert info.value.exit_code == 9


def test_suppression_requires_justification_and_expiry(app_ctx: AppContext, router: Router) -> None:
    app_ctx.assume_yes = True
    official_routes(router)
    with pytest.raises(LocalAIError, match="justification"):
        add_suppression(
            app_ctx,
            vuln_id="CVE-2024-56326",
            component="Jinja2",
            justification="short",
            expires="2027-01-31",
            today=TODAY,
        )
    with pytest.raises(LocalAIError, match="expir"):
        add_suppression(
            app_ctx,
            vuln_id="CVE-2024-56326",
            component="Jinja2",
            justification="templates are never user-controlled here",
            expires="2026-12-01",
            today=TODAY,
        )
    with pytest.raises(LocalAIError, match="year"):
        add_suppression(
            app_ctx,
            vuln_id="CVE-2024-56326",
            component="Jinja2",
            justification="templates are never user-controlled here",
            expires="2028-12-01",
            today=TODAY,
        )
    add_suppression(
        app_ctx,
        vuln_id="CVE-2024-56326",
        component="Jinja2",
        justification="templates are never user-controlled here",
        expires="2027-01-31",
        actor="web:admin",
        today=TODAY,
        vex_justification="code_not_reachable",
    )
    audit = (app_ctx.paths.logs / "security-audit.log").read_text()
    assert "CVE-2024-56326" in audit
    assert "web:admin" in audit
    assert list_suppressions(app_ctx, TODAY)[0]["expired"] is False
    data = run(app_ctx, include_os_packages=False).to_dict()
    sup = next(f for f in data["findings"] if f["id"] == "CVE-2024-56326")
    assert sup["suppression"]["vex_justification"] == "code_not_reachable"
    assert "CVE-2024-56326" not in json.dumps(data["totals"])
    later = scan_vulnerabilities(
        app_ctx,
        inventory=inventory(),
        include_models=False,
        include_os_packages=False,
        today=dt.date(2027, 2, 1),
    )
    assert not next(f for f in later.findings if f.id == "CVE-2024-56326").suppressed


def test_cli_scan_exit_codes(
    app_ctx: AppContext,
    router: Router,
    monkeypatch: pytest.MonkeyPatch,
    console_stream: io.StringIO,
) -> None:
    official_routes(router)
    monkeypatch.setattr(inv_mod, "collect_inventory", lambda ctx, **kw: inventory())
    monkeypatch.setattr(
        "local_ai_infra.security.scan.collect_inventory",
        lambda ctx, **kw: inventory(),
        raising=False,
    )
    cli = CliRunner()
    failing = cli.invoke(security.app, ["scan", "--no-models", "--fail-on", "high"], obj=app_ctx)
    assert failing.exit_code == 14, failing.output
    ok = cli.invoke(security.app, ["scan", "--no-models", "--fail-on", "none"], obj=app_ctx)
    assert ok.exit_code == 0, ok.output
    bad = cli.invoke(security.app, ["scan", "--fail-on", "severe"], obj=app_ctx)
    assert bad.exit_code == 2
    md = cli.invoke(security.app, ["report", "--format", "md"], obj=app_ctx)
    assert md.exit_code == 0
    assert "# local-ai vulnerability report" in md.output
    js = cli.invoke(security.app, ["report", "--format", "json"], obj=app_ctx)
    assert json.loads(js.output)["status"] in ("warn", "critical")


def test_report_without_scan(app_ctx: AppContext) -> None:
    result = CliRunner().invoke(security.app, ["report"], obj=app_ctx)
    assert result.exit_code == 2


def test_esm_only_fix_advice() -> None:
    finding = Finding(
        id="CVE-2024-35368",
        component_ref="deb:ffmpeg",
        component="ffmpeg",
        version="7:4.4.2-0ubuntu0.22.04.1",
        fixed="7:4.4.2-0ubuntu0.22.04.1+esm9",
    )
    assert "Ubuntu Pro" in finding.advice()
