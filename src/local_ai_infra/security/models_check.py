# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""Security report for installed AI models.

Models almost never receive CVE ids: a CVE names a vulnerable *product version*, and a
weights file is data. What can be checked instead, per installed revision:

a. serialization risk of every file (extension AND magic bytes: safetensors / GGUF are data
   formats; pickle / zip (PyTorch) / 7z can execute code on load);
b. Hugging Face's own scanners for the pinned revision (``securityFileStatus`` from
   ``POST /api/models/<repo>/paths-info/<sha>`` with ``expand=true``; cached; ``unknown``
   offline);
c. custom code (``*.py`` files, ``auto_map`` in ``config.json`` = ``trust_remote_code``);
d. vulnerabilities of the runtimes that parse the model (GGUF -> llama.cpp / Ollama,
   safetensors -> vLLM), from the scan findings and the curated advisories;
e. integrity: every file re-hashed against ``models.lock``;
f. license class and gating (informational);
g. known-malicious advisories: no CVE/GHSA/OSV database covers Hugging Face model repos,
   so the only signal is HF's scanner verdict in (b); stated explicitly in the report.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError, NetworkError
from local_ai_infra.core.transaction import sha256_file
from local_ai_infra.models import policy
from local_ai_infra.models.store import LockEntry, ModelLock, store_dir
from local_ai_infra.security.findings import Finding
from local_ai_infra.security.net import FeedClient

RISK_ORDER = ("low", "info", "medium", "high", "critical")
MALICIOUS_NOTE = (
    "No public vulnerability database (CVE, GHSA, OSV) covers Hugging Face model "
    "repositories; malicious-content detection relies on Hugging Face's scanners (b)."
)
PARSERS = {"gguf": ("llama.cpp", "ollama"), "safetensors": ("vllm",), "pickle": ("torch", "vllm")}


@dataclass
class FileRisk:
    path: str
    extension_class: str
    magic: str
    risk: str
    hf_status: str = "unknown"
    hf_scans: dict[str, str] = field(default_factory=dict)
    integrity: str = "not-checked"


@dataclass
class ModelSecurityReport:
    id: str
    repo: str
    revision: str
    source: str
    risk: str = "low"
    files: list[FileRisk] = field(default_factory=list)
    remote_code: bool = False
    remote_code_reasons: list[str] = field(default_factory=list)
    allowlisted: list[str] = field(default_factory=list)
    hf_scan: str = "unknown"
    hf_scan_fetched_at: str | None = None
    parsers: list[str] = field(default_factory=list)
    parser_findings: list[dict[str, Any]] = field(default_factory=list)
    integrity: str = "not-checked"
    integrity_problems: list[str] = field(default_factory=list)
    license: str | None = None
    license_class: str | None = None
    gated: str | None = None
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=lambda: [MALICIOUS_NOTE])

    def raise_risk(self, level: str, reason: str) -> None:
        if RISK_ORDER.index(level) > RISK_ORDER.index(self.risk):
            self.risk = level
        self.reasons.append(f"{level}: {reason}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "repo": self.repo,
            "revision": self.revision,
            "source": self.source,
            "risk": self.risk,
            "reasons": self.reasons,
            "files": [vars(f) for f in self.files],
            "formats": sorted({f.magic for f in self.files}),
            "remote_code": self.remote_code,
            "remote_code_reasons": self.remote_code_reasons,
            "allowlisted": self.allowlisted,
            "hf_scan": self.hf_scan,
            "hf_scan_fetched_at": self.hf_scan_fetched_at,
            "parsers": self.parsers,
            "parser_findings": self.parser_findings,
            "integrity": self.integrity,
            "integrity_problems": self.integrity_problems,
            "license": self.license,
            "license_class": self.license_class,
            "gated": self.gated,
            "notes": self.notes,
        }


def file_risk(path: Path, rel: str) -> FileRisk:
    decision = policy.classify_path(rel)
    try:
        with path.open("rb") as handle:
            head = handle.read(policy.SNIFF_BYTES)
        magic = policy.sniff_format(head)
    except OSError:
        magic = "missing"
    if magic in policy.DANGEROUS_FORMATS or decision in (
        policy.Decision.PICKLE,
        policy.Decision.REMOTE_CODE,
    ):
        risk = "high"
    elif magic in ("gguf", "safetensors"):
        risk = "low"
    else:
        risk = "info"
    return FileRisk(rel, decision, magic, risk)


def hf_security_status(
    feed: FeedClient, endpoint: str, repo: str, sha: str, paths: list[str]
) -> tuple[dict[str, dict[str, Any]], str | None]:
    """path -> securityFileStatus (verified live 2026-12-15 on paths-info)."""
    if not paths:
        return {}, None
    url = f"{endpoint.rstrip('/')}/api/models/{repo}/paths-info/{sha}"
    try:
        fetched = feed.fetch_json(
            "huggingface-scan",
            url,
            method="POST",
            data={"paths": paths, "expand": "true"},
            cache_key=f"paths-info:{repo}@{sha}:{','.join(sorted(paths))}",
        )
    except NetworkError as exc:
        feed.state("huggingface-scan").errors.append(exc.message)
        return {}, None
    out = {}
    for item in fetched.data or []:
        if isinstance(item, dict) and item.get("path"):
            out[str(item["path"])] = item.get("securityFileStatus") or {}
    return out, fetched.fetched_at


def _integrity(entry: LockEntry, base: Path, report: ModelSecurityReport, rehash: bool) -> None:
    if entry.source != "hf":
        report.integrity = "see 'local-ai models verify' (Ollama blobs)"
        return
    problems = []
    by_path = {f.path: f for f in report.files}
    for f in entry.files:
        path = base / f.path
        state = "ok"
        if not path.exists():
            state = "missing"
        elif path.stat().st_size != f.size:
            state = "size-mismatch"
        elif rehash and sha256_file(path) != f.sha256:
            state = "sha256-mismatch"
        if state != "ok":
            problems.append(f"{f.path}: {state}")
        if f.path in by_path:
            by_path[f.path].integrity = state if rehash or state != "ok" else "size-ok"
    report.integrity_problems = problems
    report.integrity = "failed" if problems else ("ok" if rehash else "size-ok")
    if problems:
        report.raise_risk("critical", "files differ from models.lock: " + "; ".join(problems[:3]))


def _format_checks(
    ctx: AppContext, entry: LockEntry, base: Path, report: ModelSecurityReport
) -> None:
    """(a) serialization risk and (c) custom code."""
    sec = ctx.settings.security
    pickle_ok = policy.is_excepted(sec.allow_pickle, entry.repo, entry.sha)
    code_ok = policy.is_excepted(sec.allow_remote_code, entry.repo, entry.sha)
    for f in report.files:
        if f.magic in policy.DANGEROUS_FORMATS or f.extension_class == policy.Decision.PICKLE:
            if pickle_ok:
                report.allowlisted.append(f"pickle: {f.path}")
                report.raise_risk("medium", f"{f.path}: pickle-bearing file (allowlisted repo@sha)")
            else:
                report.raise_risk("high", f"{f.path}: pickle-bearing file can execute code on load")
        if f.extension_class == policy.Decision.REMOTE_CODE:
            report.remote_code = True
            report.remote_code_reasons.append(f.path)
    config = base / "config.json"
    with contextlib.suppress(OSError):
        if config.is_file() and policy.config_json_has_auto_map(config.read_bytes()):
            report.remote_code = True
            report.remote_code_reasons.append("config.json: auto_map (trust_remote_code)")
    if report.remote_code:
        if code_ok:
            report.allowlisted.append("remote code")
            report.raise_risk("medium", "custom code present (allowlisted repo@sha)")
        else:
            report.raise_risk(
                "high", "custom code present: " + ", ".join(report.remote_code_reasons)
            )


def _hf_checks(
    ctx: AppContext, entry: LockEntry, feed: FeedClient, report: ModelSecurityReport
) -> None:
    """(b) Hugging Face scanners for the pinned revision."""
    statuses, fetched_at = hf_security_status(
        feed,
        ctx.settings.models.hf_endpoint,
        entry.repo,
        entry.sha,
        [f.path for f in entry.files],
    )
    report.hf_scan_fetched_at = fetched_at
    verdicts = []
    for f in report.files:
        status = statuses.get(f.path)
        if not status:
            continue
        f.hf_status = str(status.get("status", "unknown"))
        f.hf_scans = {k: str(v.get("status")) for k, v in status.items() if isinstance(v, dict)}
        verdicts.append(f.hf_status)
    if "unsafe" in verdicts or "malicious" in verdicts:
        report.hf_scan = "unsafe"
        report.raise_risk("critical", "Hugging Face scanners flag at least one file as unsafe")
    elif verdicts and all(v == "safe" for v in verdicts):
        report.hf_scan = "safe"
    elif verdicts:
        report.hf_scan = "partial"
    else:
        report.hf_scan = "unknown"


def _parser_checks(
    entry: LockEntry, runtime_findings: list[Finding], report: ModelSecurityReport
) -> None:
    """(d) vulnerabilities of the runtimes that parse this model."""
    formats = {f.magic for f in report.files}
    parsers = sorted({p for fmt in formats for p in PARSERS.get(fmt, ())})
    if entry.source == "ollama":
        parsers = ["ollama"]
    report.parsers = parsers
    for finding in runtime_findings:
        if finding.suppressed or finding.component.lower() not in parsers:
            continue
        report.parser_findings.append(
            {
                "id": finding.id,
                "component": finding.component,
                "version": finding.version,
                "severity": finding.severity.label,
                "parses_models": finding.parses_models,
                "fixed": finding.fixed,
            }
        )
        if finding.parses_models and finding.severity.label in ("high", "critical"):
            report.raise_risk(
                "high", f"{finding.component} {finding.version} has model-parser bug {finding.id}"
            )


def check_model(
    ctx: AppContext,
    entry: LockEntry,
    *,
    feed: FeedClient | None,
    runtime_findings: list[Finding],
    rehash: bool = True,
) -> ModelSecurityReport:
    report = ModelSecurityReport(
        entry.id,
        entry.repo,
        entry.sha,
        entry.source,
        license=entry.license,
        license_class=entry.license_class,
    )
    base = (
        Path(entry.store_path)
        if entry.store_path
        else (
            store_dir(ctx.paths, entry.repo, entry.sha)
            if entry.source == "hf"
            else Path("/nonexistent")
        )
    )
    rels = [f.path for f in entry.files]
    if base.is_dir():
        extra = sorted(str(p.relative_to(base)) for p in base.rglob("*") if p.is_file())
        rels = sorted(set(rels) | set(extra))
    report.files = [file_risk(base / rel, rel) for rel in rels]
    _format_checks(ctx, entry, base, report)
    _integrity(entry, base, report, rehash)
    if entry.source == "hf" and feed is not None:
        _hf_checks(ctx, entry, feed, report)
    elif entry.source != "hf":
        report.hf_scan = "not-applicable (Ollama registry)"
    _parser_checks(entry, runtime_findings, report)
    # (f) license / gating (informational)
    with contextlib.suppress(LocalAIError, ImportError):
        from local_ai_infra.models import load_catalog

        catalog_entry = load_catalog(ctx).find(entry.id)
        if catalog_entry is not None and catalog_entry.gated:
            report.gated = str(catalog_entry.gated)
    if not report.reasons:
        report.reasons.append("low: data-only formats, integrity verified, no custom code")
    return report


def scan_models(
    ctx: AppContext,
    offline: bool = False,
    *,
    feed: FeedClient | None = None,
    runtime_findings: list[Finding] | None = None,
    rehash: bool = True,
) -> list[ModelSecurityReport]:
    """Model-focused report (no CVE database involved; see the module docstring)."""
    lock = ModelLock.load(ctx.paths)
    if runtime_findings is None:
        runtime_findings = _runtime_findings(ctx)
    own = feed is None
    if feed is None:
        feed = FeedClient(ctx.console, ctx.paths.cache / "security", offline=offline)
    try:
        return [
            check_model(ctx, e, feed=feed, runtime_findings=runtime_findings, rehash=rehash)
            for e in lock.entries
        ]
    finally:
        if own:
            feed.close()


def _runtime_findings(ctx: AppContext) -> list[Finding]:
    """Runtime findings: curated advisories (offline) + the latest scan if any."""
    from local_ai_infra.security import advisories, inventory, store
    from local_ai_infra.security.findings import SourceRef

    notes: list[str] = []
    comps = inventory.runtime_components(ctx, notes)
    out = []
    for adv, comp in advisories.match(advisories.load_advisories(), comps):
        out.append(
            Finding(
                adv.id,
                comp.bom_ref,
                comp.name,
                comp.version,
                summary=adv.summary,
                affected=adv.affected,
                fixed=adv.fixed,
                severity_label=adv.severity,
                parses_models=adv.parses_models,
                sources=[SourceRef("curated (CVE.org-verified)", adv.urls[0], "match")],
            )
        )
    latest = store.load_json(store.read_pointers(ctx.paths).get("scan", {}).get("path"))
    for item in (latest or {}).get("findings", []) or []:
        if item.get("component") in ("llama.cpp", "ollama", "vllm", "torch") and not any(
            f.id == item.get("id") for f in out
        ):
            out.append(
                Finding(
                    str(item["id"]),
                    str(item.get("component_ref", "")),
                    str(item["component"]),
                    item.get("version"),
                    severity_label=item.get("severity"),
                    fixed=item.get("fixed"),
                    parses_models=bool(item.get("parses_models")),
                )
            )
    return out
