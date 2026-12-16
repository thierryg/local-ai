"""Vulnerability scan: match components against the sources of record, then confirm/enrich.

Pipeline (default engine ``builtin``, official sources only)::

    inventory (SBOM) ─┬─ GitHub advisories (pip, go; repository advisories) ─┐
                      ├─ NVD CPE matching (runtimes, monitoring, Caddy, GPU driver)
                      ├─ distribution OVAL (OS packages, kernel package)
                      ├─ curated AI-runtime advisories (CVE.org-verified)
                      └─ [optional] OSV / grype / osv-scanner candidates (third-party)
                                     │
                merge by (component, CVE id) ── CVE.org record (state, CNA, dates, CVSS)
                                     │          ── NVD (CVSS/CWE when missing) ── CISA KEV
                       suppressions (VEX) ── totals / status ── JSON + Markdown + VDR
"""

from __future__ import annotations

import contextlib
import datetime as dt
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError, NetworkError, UsageError
from local_ai_infra.models.store import ModelLock
from local_ai_infra.security import advisories as curated
from local_ai_infra.security import cvss as cvss_mod
from local_ai_infra.security import cyclonedx, store, suppressions
from local_ai_infra.security.config import load_components, load_sources
from local_ai_infra.security.cvss import Severity
from local_ai_infra.security.findings import Finding, SourceRef
from local_ai_infra.security.inventory import HardwareProbe, collect_inventory, pin_components
from local_ai_infra.security.models_check import ModelSecurityReport, check_model
from local_ai_infra.security.net import FeedClient, iso, read_secret, utc_now
from local_ai_infra.security.sbom import generate_sbom
from local_ai_infra.security.sources import cveorg, ghsa, kev, nvd, oval, thirdparty
from local_ai_infra.security.types import Component, Inventory, Kind, SbomFormat, SbomResult

ENGINES = ("builtin", "grype", "osv-scanner")
SEVERITY_KEYS = ("critical", "high", "medium", "low", "unknown")
OFFICIAL = {
    cveorg.SOURCE: "CVE Program (CVE.org)",
    nvd.SOURCE: "NVD (NIST)",
    kev.SOURCE: "CISA KEV",
    ghsa.SOURCE: "GitHub Security Advisories (CNA)",
    "huggingface-scan": "Hugging Face scanners",
}
VENDOR_CVE_PAGE = {
    "ubuntu": ("Canonical (Ubuntu CVE OVAL)", "https://ubuntu.com/security/{id}"),
    "debian": ("Debian Security Team (OVAL)", "https://security-tracker.debian.org/tracker/{id}"),
    "rhel": ("Red Hat (OVAL v2)", "https://access.redhat.com/security/cve/{id}"),
}
THIRD_PARTY = {"osv": "OSV.dev (third-party index)"}
UNFIXED_LIST_MAX = 100


@dataclass
class ScanReport:
    created_at: str
    status: str
    totals: dict[str, int]
    findings: list[Finding]
    unconfirmed: list[Finding] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    unfixed: list[Finding] = field(default_factory=list)
    pins: list[Finding] = field(default_factory=list)
    models: list[ModelSecurityReport] = field(default_factory=list)
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    sources_age: dict[str, int | None] = field(default_factory=dict)
    sbom: SbomResult | None = None
    component_count: int = 0
    engine: str = "builtin"
    offline: bool = False
    fail_on: str = "high"
    notes: list[str] = field(default_factory=list)
    path: Path | None = None
    alert: dict[str, Any] | None = None
    """Outcome of the CVE alert e-mail sent after the scan (``notify.cve``); not persisted."""

    @property
    def active(self) -> list[Finding]:
        return [f for f in self.findings if not f.suppressed]

    def exceeds(self, threshold: str) -> bool:
        if threshold == "none":
            return False
        level = Severity[threshold.upper()]
        return any(f.severity >= level for f in self.active)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": 1,
            "created_at": self.created_at,
            "status": self.status,
            "totals": self.totals,
            "kev_count": sum(1 for f in self.active if f.kev),
            "component_count": self.component_count,
            "engine": self.engine,
            "offline": self.offline,
            "findings": [f.to_dict() for f in self.findings],
            "unconfirmed": [f.to_dict() for f in self.unconfirmed],
            "rejected": self.rejected,
            "unfixed_count": len(self.unfixed),
            "unfixed": [f.to_dict() for f in self.unfixed[:UNFIXED_LIST_MAX]],
            "pins": [f.to_dict() for f in self.pins],
            "models": [m.to_dict() for m in self.models],
            "sources": self.sources,
            "sources_age": self.sources_age,
            "sbom": self.sbom.to_dict() if self.sbom else None,
            "notes": self.notes,
            "path": str(self.path) if self.path else None,
            "alert": self.alert,
        }


# -- helpers ------------------------------------------------------------------------------------
def _key(comp_ref: str, vid: str) -> tuple[str, str]:
    return comp_ref, vid.upper()


class _Collector:
    """Merge matches from every source into one Finding per (component, id)."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], Finding] = {}

    def add(
        self,
        comp: Component,
        ids: list[str],
        *,
        matched_by: str,
        source: SourceRef | None,
        summary: str = "",
        affected: str | None = None,
        fixed: str | None = None,
        severity: str | None = None,
        cvss: list[cvss_mod.Cvss] | None = None,
        cwes: list[str] | None = None,
        references: list[str] | None = None,
        unfixed: bool = False,
        parses_models: bool = False,
        third_party: bool = False,
    ) -> Finding:
        ids = [i for i in ids if i]
        cves = [i for i in ids if i.upper().startswith("CVE-")]
        primary = cves[0].upper() if cves else ids[0]
        key = _key(comp.bom_ref, primary)
        finding = self.items.get(key)
        if finding is None:
            finding = Finding(
                primary, comp.bom_ref, comp.name, comp.version, third_party_only=third_party
            )
            self.items[key] = finding
        elif not third_party:
            finding.third_party_only = False
        for other in ids:
            finding.add_alias(other)
        if matched_by not in finding.matched_by:
            finding.matched_by.append(matched_by)
        if source is not None:
            finding.add_source(source)
        finding.summary = finding.summary or summary
        finding.affected = finding.affected or affected
        finding.fixed = finding.fixed or fixed
        finding.severity_label = finding.severity_label or severity
        finding.cvss.extend(c for c in cvss or [] if c not in finding.cvss)
        finding.cwes.extend(c for c in cwes or [] if c not in finding.cwes)
        finding.references.extend(r for r in references or [] if r not in finding.references)
        finding.unfixed = finding.unfixed or (unfixed and not finding.fixed)
        finding.parses_models = finding.parses_models or parses_models
        return finding


def _ghsa_cvss(adv: dict[str, Any]) -> list[cvss_mod.Cvss]:
    out = []
    for key in ("cvss_v4", "cvss_v3"):
        item = (adv.get("cvss_severities") or {}).get(key) or {}
        vector, score = item.get("vector_string"), item.get("score")
        if vector:
            try:
                out.append(
                    cvss_mod.from_vector(vector, float(score) if score else None, "GitHub (CNA)")
                )
            except ValueError:
                continue
    return out


def _ghsa_ref(adv: dict[str, Any]) -> SourceRef:
    return SourceRef(
        "GitHub Security Advisories (CNA)",
        str(adv.get("html_url") or f"https://github.com/advisories/{adv.get('ghsa_id')}"),
        "match",
        last_modified=adv.get("updated_at"),
        fetched_at=adv.get("_fetched_at"),
    )


# -- matchers -----------------------------------------------------------------------------------
def match_ghsa(
    client: ghsa.GhsaClient, comps: list[Component], mapping: dict[str, Any], out: _Collector
) -> None:
    pip = [c for c in comps if c.ecosystem == "pip" and c.package_name and c.version]
    if pip:
        # The API's `affects` filter is case-sensitive on the advisory's package name
        # ("Jinja2" vs "jinja2", verified 2026-12-15): query every spelling we know.
        queries = {
            (name, c.version or "")
            for c in pip
            for name in (c.package_name or "", c.name, c.name.lower())
            if name
        }
        advisories = client.advisories("pip", sorted(queries))
        _apply_ghsa(advisories, "pip", pip, out)
    go_targets: dict[str, list[Component]] = {}
    for comp in comps:
        conf = mapping.get(comp.name) or {}
        spec = conf.get("ghsa") if isinstance(conf, dict) else None
        if spec and spec.get("ecosystem") == "go" and comp.version:
            go_targets.setdefault(str(spec["package"]), []).append(comp)
    for package, targets in go_targets.items():
        # Go: query by module name only (ranges are re-checked locally).
        advisories = client.advisories("go", [(package, "")])
        _apply_ghsa(advisories, "go", targets, out, package=package)
    for comp in comps:
        conf = mapping.get(comp.name) or {}
        repo = conf.get("ghsa_repo") if isinstance(conf, dict) else None
        if repo and comp.version:
            scheme = str(conf.get("scheme", "generic"))
            for adv in client.repo_advisories(str(repo)):
                for vuln in ghsa.repo_affected_entries(adv, comp.version, scheme):
                    _add_ghsa(out, comp, adv, vuln)


def _apply_ghsa(
    advisories: list[dict[str, Any]],
    ecosystem: str,
    comps: list[Component],
    out: _Collector,
    package: str | None = None,
) -> None:
    for adv in advisories:
        for comp in comps:
            name = package or comp.package_name or comp.name
            version = comp.version or ""
            for vuln in ghsa.affected_entries(adv, ecosystem, name, version):
                _add_ghsa(out, comp, adv, vuln)


def _add_ghsa(out: _Collector, comp: Component, adv: dict[str, Any], vuln: dict[str, Any]) -> None:
    ids = [str(adv.get("cve_id") or ""), str(adv.get("ghsa_id") or "")]
    out.add(
        comp,
        ids,
        matched_by="github-advisories",
        source=_ghsa_ref(adv),
        summary=str(adv.get("summary") or ""),
        affected=str(vuln.get("vulnerable_version_range") or ""),
        fixed=ghsa.fixed_version(vuln),
        severity=adv.get("severity"),
        cvss=_ghsa_cvss(adv),
        cwes=[str(c.get("cwe_id")) for c in adv.get("cwes") or [] if c.get("cwe_id")],
        references=[str(r) for r in adv.get("references") or []][:10],
    )


def match_nvd(
    client: nvd.NvdClient, comps: list[Component], mapping: dict[str, Any], out: _Collector
) -> None:
    by_cpe: dict[str, list[tuple[Component, dict[str, Any]]]] = {}
    for comp in comps:
        conf = mapping.get(comp.name)
        if isinstance(conf, dict) and conf.get("cpe") and comp.version:
            by_cpe.setdefault(str(conf["cpe"]), []).append((comp, conf))
    for cpe, targets in sorted(by_cpe.items()):
        try:
            cves = client.product_cves(cpe)
        except NetworkError as exc:
            client.feed.state(nvd.SOURCE).errors.append(exc.message)
            continue
        for comp, conf in targets:
            if not comp.cpe:
                comp.cpe = f"cpe:2.3:{cpe}:{comp.version}:*:*:*:*:*:*:*"
            for cve in cves:
                described = nvd.match_configurations(
                    cve,
                    cpe,
                    comp.version or "",
                    scheme=str(conf.get("scheme", "generic")),
                    target_sw=conf.get("target_sw"),
                )
                if not described:
                    continue
                out.add(
                    comp,
                    [cve.id],
                    matched_by="nvd-cpe",
                    source=SourceRef(
                        "NVD (NIST)",
                        cve.url,
                        "match",
                        last_modified=cve.last_modified,
                        fetched_at=cve.fetched_at,
                    ),
                    summary=cve.description,
                    affected=f"{cpe} {described}",
                    fixed=nvd.fixed_from(cve, cpe),
                    cvss=cve.cvss,
                    cwes=cve.cwes,
                    references=cve.references[:10],
                )


def match_oval(
    ctx: AppContext,
    feed: FeedClient,
    config: dict[str, Any],
    distro: dict[str, str],
    comps: list[Component],
    *,
    out: _Collector,
    notes: list[str],
) -> None:
    os_pkgs = [c for c in comps if c.kind is Kind.OS_PACKAGE and c.version]
    if not os_pkgs:
        return
    family = (config.get("family") or {}).get(distro.get("id", ""))
    template = (config.get("feeds") or {}).get(family or "")
    if not family or not template:
        notes.append(
            f"no official OVAL feed implemented for {distro.get('id') or 'this distribution'}: "
            "OS packages were not checked"
        )
        return
    url = str(template).format(
        codename=distro.get("codename", ""), major=distro.get("version_id", "").split(".")[0]
    )
    name = f"oval-{family}"
    ctx.console.step(f"distribution feed: {url}")
    try:
        path, fetched_at, _stale = feed.download(
            name, url, ttl=float(config.get("ttl", 86400)), suffix=".xml.bz2"
        )
    except NetworkError as exc:
        notes.append(f"{name}: {exc.message}")
        return
    ctx.console.step("parsing the OVAL definitions (large file, may take a minute)")
    parsed = oval.load_feed(path)
    installed = [
        oval.Installed(
            c.package_name or c.name, c.version or "", c.bom_ref, c.source_package, c.source_version
        )
        for c in os_pkgs
    ]
    by_ref = {c.bom_ref: c for c in os_pkgs}
    evaluator = oval.Evaluator(parsed, installed, family)
    label, page = VENDOR_CVE_PAGE[family]
    feed.state(name).note = f"{parsed.product or label} generated {parsed.generated or '?'}"
    for hit in evaluator.evaluate():
        definition = hit.definition
        for cve in definition.cves:
            cve_id = str(cve["id"])
            vec, score = cve.get("cvss_vector"), cve.get("cvss_score")
            metrics = []
            if vec:
                with contextlib.suppress(ValueError):
                    metrics.append(
                        cvss_mod.from_vector(str(vec), float(score) if score else None, label)
                    )
            for pkg, fixed in hit.packages:
                out.add(
                    by_ref[pkg.ref],
                    [cve_id],
                    matched_by=name,
                    source=SourceRef(
                        label,
                        page.format(id=cve_id),
                        "match",
                        last_modified=parsed.generated,
                        fetched_at=fetched_at,
                    ),
                    summary=definition.title,
                    affected=f"< {fixed}" if fixed else "all versions (no fix published)",
                    fixed=fixed,
                    severity=cve.get("priority") or definition.severity,
                    cvss=metrics,
                    unfixed=fixed is None,
                    references=[u for _, u in definition.advisory_refs if u][:5],
                )
    esm = {f.id for f in out.items.values() if f.fixed and "esm" in f.fixed}
    if esm:
        notes.append(
            f"{name}: {len(esm)} CVE(s) are fixed only in Ubuntu Pro (ESM) packages; "
            "the regular archive has no update for them"
        )
    if evaluator.not_evaluated:
        notes.append(
            f"{name}: {evaluator.not_evaluated} definitions not evaluated (running-kernel "
            "checks need the live kernel; the kernel package itself is evaluated)"
        )


def match_curated(comps: list[Component], out: _Collector) -> None:
    for adv, comp in curated.match(curated.load_advisories(), comps):
        out.add(
            comp,
            [adv.id, *adv.aliases],
            matched_by="curated",
            source=SourceRef(
                "local-ai curated advisories (CVE.org-verified "
                f"{adv.verification.get('checked', '')})",
                "https://www.cve.org/CVERecord?id=" + adv.id,
                "match",
            ),
            summary=adv.summary,
            affected=adv.affected,
            fixed=adv.fixed,
            severity=adv.severity,
            parses_models=adv.parses_models,
        )


def match_thirdparty(
    candidates: list[thirdparty.Candidate],
    comps: list[Component],
    out: _Collector,
) -> None:
    by_ref = {c.bom_ref: c for c in comps}
    by_purl = {c.purl: c for c in comps if c.purl}
    for cand in candidates:
        comp = by_ref.get(cand.component_ref) or by_purl.get(cand.component_ref)
        if comp is None or not cand.id:
            continue
        out.add(
            comp,
            [*cand.cve_ids(), cand.id, *cand.aliases],
            matched_by=cand.origin,
            source=SourceRef(f"{cand.origin} (third-party aggregator)", cand.url, "candidate"),
            summary=cand.summary,
            fixed=cand.fixed,
            severity=cand.severity,
            third_party=True,
        )


# -- confirmation / enrichment --------------------------------------------------------------------
def confirm_and_enrich(
    findings: list[Finding],
    records: cveorg.CveOrgClient,
    nvd_client: nvd.NvdClient | None,
    kev_catalog: kev.KevCatalog,
    progress: Callable[[str], None],
) -> list[dict[str, Any]]:
    """Fetch the CVE.org record of every CVE; returns the REJECTED ones (dropped)."""
    rejected = []
    cve_findings = [f for f in findings if f.is_cve]
    unique = sorted({f.id for f in cve_findings})
    progress(f"confirming {len(unique)} CVE id(s) against CVE.org")
    record_of: dict[str, cveorg.CveRecord | None] = {cid: records.get(cid) for cid in unique}
    nvd_cache: dict[str, nvd.NvdCve | None] = {}
    for finding in cve_findings:
        record = record_of.get(finding.id)
        if record is None:
            finding.notes.append("CVE.org record could not be fetched (network/cache)")
        elif record.state == "NOT_FOUND":
            finding.record_state = "NOT_FOUND"
            finding.notes.append("no CVE.org record (reserved or not yet published)")
        else:
            finding.record_state = record.state
            finding.cna = record.cna
            finding.record_updated = record.updated
            finding.record_published = record.published
            if not finding.summary:
                finding.summary = record.title or record.description[:300]
            finding.cvss.extend(c for c in record.cvss if c not in finding.cvss)
            finding.cwes.extend(c for c in record.cwes if c not in finding.cwes)
            finding.references.extend(r for r in record.references if r not in finding.references)
            finding.add_source(
                SourceRef(
                    "CVE.org",
                    record.url,
                    "record",
                    last_modified=record.updated,
                    fetched_at=record.fetched_at,
                )
            )
        if not any(s.name == "NVD (NIST)" for s in finding.sources):
            enrichment = None
            if finding.best_cvss is None and nvd_client is not None and finding.record_state:
                if finding.id not in nvd_cache:
                    nvd_cache[finding.id] = nvd_client.cve(finding.id)
                enrichment = nvd_cache[finding.id]
            if enrichment is not None:
                finding.cvss.extend(c for c in enrichment.cvss if c not in finding.cvss)
                finding.cwes.extend(c for c in enrichment.cwes if c not in finding.cwes)
                finding.add_source(
                    SourceRef(
                        "NVD (NIST)",
                        enrichment.url,
                        "enrichment",
                        last_modified=enrichment.last_modified,
                        fetched_at=enrichment.fetched_at,
                    )
                )
            else:
                finding.add_source(
                    SourceRef(
                        "NVD (NIST)", f"https://nvd.nist.gov/vuln/detail/{finding.id}", "reference"
                    )
                )
        entry = kev_catalog.lookup(finding.id)
        if entry is not None:
            finding.kev = entry
            finding.add_source(
                SourceRef(
                    "CISA KEV",
                    kev.CATALOG_URL,
                    "enrichment",
                    last_modified=kev_catalog.released,
                    fetched_at=kev_catalog.fetched_at,
                )
            )
    for finding in list(findings):
        if finding.record_state == "REJECTED":
            findings.remove(finding)
            rejected.append(
                {"id": finding.id, "component": finding.component, "matched_by": finding.matched_by}
            )
    return rejected


# -- status -------------------------------------------------------------------------------------
def totals_of(findings: list[Finding]) -> dict[str, int]:
    totals = dict.fromkeys(SEVERITY_KEYS, 0)
    for f in findings:
        label = f.severity.label
        label = "low" if label == "none" else label
        totals[label if label in totals else "unknown"] += 1
    return totals


def status_of(findings: list[Finding]) -> str:
    """OK: nothing open. WARN: open findings below critical. CRITICAL: a critical or a
    known-exploited (CISA KEV) finding is open."""
    if any(f.severity is Severity.CRITICAL or f.kev for f in findings):
        return "critical"
    if findings:
        return "warn"
    return "ok"


def _token(env_name: str, path: Path, ctx: AppContext) -> str | None:
    value = os.environ.get(env_name, "").strip()
    return value or read_secret(path, ctx.console)


def _relocate(ctx: AppContext, absolute: str) -> Path:
    return ctx.paths.host(absolute) if absolute.startswith("/") else Path(absolute)


# -- entry point --------------------------------------------------------------------------------
@dataclass
class ScanOptions:
    offline: bool = False
    engine: str = "builtin"
    use_osv: bool = False
    include_unfixed: bool = False
    include_os_packages: bool = True
    include_models: bool = True
    fail_on: str = "high"


def _inventory_from_sbom(sbom: SbomResult) -> Inventory:
    if sbom.format is not SbomFormat.CYCLONEDX:
        raise UsageError("the scanner reads CycloneDX SBOMs", hint="--format cyclonedx")
    doc = store.load_json(sbom.path) or {}
    props = {p["name"]: p["value"] for p in (doc.get("metadata") or {}).get("properties", [])}
    distro = {
        k.removeprefix("local-ai:os:"): v for k, v in props.items() if k.startswith("local-ai:os:")
    }
    return Inventory(cyclonedx.components_from_bom(doc), {}, distro)


def _run_matchers(
    ctx: AppContext,
    feed: FeedClient,
    inv: Inventory,
    *,
    opts: ScanOptions,
    sbom: SbomResult,
    notes: list[str],
) -> tuple[_Collector, _Collector, nvd.NvdClient]:
    config = load_sources(ctx.paths.etc)
    mapping = load_components()
    comps = inv.components
    pins = pin_components(notes)
    collector, pin_collector = _Collector(), _Collector()
    gh_token = _token("GITHUB_TOKEN", _relocate(ctx, config["ghsa"]["token_file"]), ctx)
    gh = ghsa.GhsaClient(feed, config["ghsa"], gh_token)
    nvd_key = _token("NVD_API_KEY", _relocate(ctx, config["nvd"]["api_key_file"]), ctx)
    nvd_client = nvd.NvdClient(feed, config["nvd"], nvd_key)

    def oval_step() -> None:
        match_oval(ctx, feed, config["oval"], inv.distro, comps, out=collector, notes=notes)

    def pin_step() -> None:
        match_curated(pins, pin_collector)
        match_ghsa(gh, pins, mapping, pin_collector)

    steps: list[tuple[str, Callable[[], None]]] = [
        ("GitHub advisories", lambda: match_ghsa(gh, comps, mapping, collector)),
        ("NVD CPE matching", lambda: match_nvd(nvd_client, comps, mapping, collector)),
        ("distribution OVAL", oval_step),
        ("curated advisories", lambda: match_curated(comps, collector)),
        ("version pins", pin_step),
    ]
    for label, step in steps:
        ctx.console.step(label)
        try:
            step()
        except NetworkError as exc:
            notes.append(f"{label}: {exc.message}")
            ctx.console.warn(f"{label}: {exc.message}")
    if opts.use_osv:
        ctx.console.step("OSV.dev candidate discovery (third-party, confirmed against CVE.org)")
        candidates = thirdparty.osv_candidates(feed, config["osv"], comps)
        match_thirdparty(candidates, comps, collector)
        feed.state(thirdparty.OSV_SOURCE).note = "third-party index (not a source of record)"
    if opts.engine != "builtin":
        ctx.console.step(f"{opts.engine} (third-party engine, confirmed against CVE.org)")
        match_thirdparty(thirdparty.run_engine(ctx, opts.engine, sbom.path), comps, collector)
    return collector, pin_collector, nvd_client


def _models(
    ctx: AppContext, feed: FeedClient, findings: list[Finding], notes: list[str]
) -> list[ModelSecurityReport]:
    try:
        lock = ModelLock.load(ctx.paths)
    except LocalAIError as exc:
        notes.append(f"models: {exc.message}")
        return []
    runtime = [f for f in findings if f.component in ("llama.cpp", "ollama", "vllm", "torch")]
    return [check_model(ctx, e, feed=feed, runtime_findings=runtime) for e in lock.entries]


def _sources(feed: FeedClient) -> dict[str, dict[str, Any]]:
    sources = {}
    for name, state in sorted(feed.states.items()):
        data = state.to_dict()
        data["official"] = name in OFFICIAL or name.startswith("oval-")
        vendor = VENDOR_CVE_PAGE.get(name.removeprefix("oval-"))
        data["label"] = (
            OFFICIAL.get(name) or (vendor[0] if vendor else None) or THIRD_PARTY.get(name, name)
        )
        data["detail"] = state.note
        sources[name] = data
    if sources and not any(s["status"] == "ok" for s in sources.values()):
        raise NetworkError(
            "no vulnerability source could be reached and nothing is cached",
            hint="check network access (HTTPS_PROXY) or run once online, then use --offline",
        )
    return sources


def scan_vulnerabilities(
    ctx: AppContext,
    sbom: SbomResult | None = None,
    offline: bool = False,
    engine: str = "builtin",
    *,
    use_osv: bool = False,
    include_unfixed: bool = False,
    include_os_packages: bool = True,
    include_models: bool = True,
    fail_on: str = "high",
    inventory: Inventory | None = None,
    hardware: HardwareProbe | None = None,
    feed: FeedClient | None = None,
    today: dt.date | None = None,
) -> ScanReport:
    """Scan this installation; persist JSON + CycloneDX VDR; return the report."""
    opts = ScanOptions(
        offline, engine, use_osv, include_unfixed, include_os_packages, include_models, fail_on
    )
    if engine not in ENGINES:
        raise UsageError(f"unknown scan engine {engine!r}", hint=", ".join(ENGINES))
    if fail_on not in ("critical", "high", "medium", "low", "none"):
        raise UsageError("--fail-on must be critical, high, medium, low or none")
    created_at = iso(utc_now())
    notes: list[str] = []
    if sbom is not None:
        inv = _inventory_from_sbom(sbom)
    else:
        inv = inventory or collect_inventory(
            ctx, include_os_packages=include_os_packages, hardware=hardware
        )
        sbom = generate_sbom(ctx, SbomFormat.CYCLONEDX, include_os_packages, inventory=inv)
        notes.extend(inv.notes)
    own_feed = feed is None
    feed = feed or FeedClient(ctx.console, ctx.paths.cache / "security", offline=offline)
    try:
        collector, pin_collector, nvd_client = _run_matchers(
            ctx, feed, inv, opts=opts, sbom=sbom, notes=notes
        )
        config = load_sources(ctx.paths.etc)
        mirror = _relocate(ctx, str(config["cve_org"].get("mirror", "")))
        records = cveorg.CveOrgClient(feed, config["cve_org"], mirror)
        kev_catalog = kev.load_kev(feed, config["kev"])
        findings = list(collector.items.values())
        # OS CVEs without a published fix are only counted (thousands on a desktop install):
        # they are confirmed on CVE.org only when listed (--include-unfixed).
        deferred = [] if include_unfixed else [f for f in findings if f.unfixed]
        for finding in deferred:
            finding.notes.append(
                "not re-checked on CVE.org (no published fix; listed only with --include-unfixed)"
            )
        deferred_ids = {id(f) for f in deferred}
        checked = [f for f in findings if id(f) not in deferred_ids]
        rejected = confirm_and_enrich(checked, records, nvd_client, kev_catalog, ctx.console.step)
        findings = [f for f in findings if f.record_state != "REJECTED"]
        pin_findings = list(pin_collector.items.values())
        confirm_and_enrich(pin_findings, records, None, kev_catalog, ctx.console.verbose)
        models = _models(ctx, feed, findings, notes) if include_models else []
        sources = _sources(feed)
    finally:
        if own_feed:
            feed.close()
    suppressions.apply(
        findings, suppressions.load(ctx.paths), today or dt.datetime.now(dt.UTC).date()
    )
    confirmed = [f for f in findings if f.confirmed]
    unfixed = [f for f in confirmed if f.unfixed and f.is_cve]
    listed = confirmed if include_unfixed else [f for f in confirmed if not f.unfixed]
    order = {k: i for i, k in enumerate(SEVERITY_KEYS)}
    listed.sort(
        key=lambda f: (order.get(f.severity.label, 4), -(f.score or 0.0), f.component, f.id)
    )
    active = [f for f in listed if not f.suppressed]
    report = ScanReport(
        created_at=created_at,
        status=status_of(active),
        totals=totals_of(active),
        findings=listed,
        unconfirmed=[f for f in findings if not f.confirmed],
        rejected=rejected,
        unfixed=[] if include_unfixed else unfixed,
        pins=[f for f in pin_findings if f.confirmed],
        models=models,
        sources=sources,
        sources_age={k: v["age_seconds"] for k, v in sources.items()},
        sbom=sbom,
        component_count=len(inv.components),
        engine=engine,
        offline=offline,
        fail_on=fail_on,
        notes=notes,
    )
    vdr = cyclonedx.render(inv, created_at=created_at, findings=listed)
    report.path = store.save_scan(ctx.paths, report.to_dict(), vdr)
    report.alert = _alert_new_findings(ctx, report)
    return report


def _alert_new_findings(ctx: AppContext, report: ScanReport) -> dict[str, Any] | None:
    """E-mail the administrators about NEW findings (``notify.cve``), whatever started the
    scan (console job, CLI, timer). Best effort: never fails the scan."""
    try:
        from local_ai_infra.notify.cve import after_scan  # noqa: PLC0415 - optional, lazy
    except ImportError:  # pragma: no cover - partial installation
        return None
    return after_scan(ctx, report.to_dict()).to_dict()
