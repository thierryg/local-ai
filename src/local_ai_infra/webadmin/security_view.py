# ruff: noqa: PLC0415 - the security subsystem is imported lazily (optional, heavy)
"""Security section: CVE scan of every installed component, AI model checks, SBOMs.

The scanning itself belongs to ``local_ai_infra.security`` (built separately); this module
is the adapter (port) the web console talks to, plus presentation helpers. Contract::

    generate_sbom(ctx, fmt=SbomFormat.CYCLONEDX|SPDX, include_os_packages=True,
                  engine="builtin") -> SbomResult(.path .format .component_count
                                                  .created_at .sha256)
    scan_vulnerabilities(ctx, sbom=None, offline=False, engine="builtin") -> ScanReport
    scan_models(ctx, offline=False) -> list[ModelSecurityReport]
    latest_results(ctx) -> dict
    list_sboms(ctx) -> list[SbomResult]
"""

from __future__ import annotations

import builtins
import datetime as dt
import importlib
import re
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.i18n import N_, gettext, ngettext, translate_known
from local_ai_infra.webadmin.services import ServiceUnavailable

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webadmin.jobs import JobHandle

SEVERITIES = ("critical", "high", "medium", "low", "unknown")
SBOM_FORMATS = {"cyclonedx": "CycloneDX (JSON)", "spdx": "SPDX (JSON)"}
SBOM_MEDIA_TYPES = {
    "cyclonedx": "application/vnd.cyclonedx+json",
    "spdx": "application/spdx+json",
}
STALE_SCAN_SECONDS = 7 * 86400
MODELS_NOTE = N_(
    "Models rarely have CVE ids; these checks cover format, provenance, scan status and "
    "the vulnerabilities of the runtime that parses them."
)
SBOM_ID_RE = re.compile(r"^[0-9a-f]{16}$")
VULN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,80}$")


class SecurityUnavailable(ServiceUnavailable):
    """The security subsystem is not installed or failed."""


def to_data(obj: Any) -> Any:
    """Plain JSON-like data from the security module's result objects."""
    if obj is None or isinstance(obj, str | int | float | bool):
        return obj
    if isinstance(obj, Enum):
        return to_data(obj.value)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dt.datetime | dt.date):
        return obj.isoformat()
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        return to_data(to_dict())
    if is_dataclass(obj) and not isinstance(obj, type):
        return to_data(asdict(obj))
    if isinstance(obj, Mapping):
        return {str(k): to_data(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple | set | frozenset):
        return [to_data(v) for v in obj]
    return str(obj)


def sbom_id(sha256: str | None, path: str) -> str:
    """Stable identifier of a generated SBOM (no file path in URLs)."""
    import hashlib

    source = sha256 or hashlib.sha256(path.encode()).hexdigest()
    return str(source)[:16].lower()


def sbom_row(result: Any) -> dict[str, Any]:
    data = to_data(result)
    if not isinstance(data, dict):
        data = {}
    path = str(data.get("path") or getattr(result, "path", ""))
    fmt = str(data.get("format") or "cyclonedx").lower()
    fmt = "spdx" if "spdx" in fmt else "cyclonedx"
    sha = str(data.get("sha256") or "") or None
    return {
        "id": sbom_id(sha, path),
        "path": path,
        "name": Path(path).name or "sbom.json",
        "format": fmt,
        "format_label": SBOM_FORMATS[fmt],
        "component_count": data.get("component_count"),
        "created_at": data.get("created_at"),
        "sha256": sha,
    }


def severity_of(finding: Mapping[str, Any]) -> str:
    value = str(finding.get("severity") or "unknown").lower()
    return value if value in SEVERITIES else "unknown"


OFFICIAL_HOSTS = (
    "cve.org",
    "www.cve.org",
    "nvd.nist.gov",
    "www.cisa.gov",
    "github.com",
    "security-tracker.debian.org",
    "ubuntu.com",
    "access.redhat.com",
    "osv.dev",
)


def _safe_url(url: Any) -> str | None:
    """Only https links are rendered (no javascript:, no plain http)."""
    text = str(url or "")
    return text if text.startswith("https://") and len(text) < 500 else None


def vuln_links(vuln_id: str, aliases: builtins.list[str]) -> builtins.list[tuple[str, str]]:
    """(label, url) official links for ids; ids are validated (no arbitrary URLs)."""
    links: builtins.list[tuple[str, str]] = []
    for ident in [vuln_id, *aliases]:
        if not ident or not VULN_ID_RE.match(ident):
            continue
        upper = ident.upper()
        if upper.startswith("CVE-"):
            links.append((f"{upper} (CVE.org)", f"https://www.cve.org/CVERecord?id={upper}"))
            links.append((f"{upper} (NVD)", f"https://nvd.nist.gov/vuln/detail/{upper}"))
        elif upper.startswith("GHSA-"):
            links.append((ident, f"https://github.com/advisories/{ident}"))
        else:
            links.append((ident, f"https://osv.dev/vulnerability/{ident}"))
    return links


def _ids(finding: Mapping[str, Any]) -> tuple[str, builtins.list[str]]:
    ident = str(finding.get("id") or finding.get("vuln_id") or finding.get("cve") or "")
    aliases = [str(a) for a in finding.get("aliases") or [] if a]
    return ident, aliases


def is_cve(finding: Mapping[str, Any]) -> bool:
    ident, aliases = _ids(finding)
    return any(i.upper().startswith("CVE-") for i in [ident, *aliases])


def is_confirmed(finding: Mapping[str, Any]) -> bool:
    """Confirmed = backed by an official publisher (CVE record, NVD, CNA, distro tracker)."""
    if finding.get("confirmed") is False or finding.get("unconfirmed") is True:
        return False
    kind = str(finding.get("source_kind") or finding.get("provenance") or "").lower()
    return not any(word in kind for word in ("third", "aggregat", "unconfirmed"))


def finding_view(finding: Mapping[str, Any]) -> dict[str, Any]:
    """Normalized row: ids, classification, official sources, KEV flag, dates."""
    ident, aliases = _ids(finding)
    sources = []
    for src in finding.get("sources") or []:
        if isinstance(src, Mapping):
            url = _safe_url(src.get("url"))
            sources.append(
                {
                    "name": str(src.get("name") or src.get("kind") or "source"),
                    "url": url,
                    "last_modified": src.get("last_modified"),
                    "fetched_at": src.get("fetched_at"),
                }
            )
        elif _safe_url(src):
            sources.append(
                {
                    "name": str(src).split("/")[2],
                    "url": str(src),
                    "last_modified": None,
                    "fetched_at": None,
                }
            )
    if not sources:
        sources = [
            {"name": label, "url": url, "last_modified": None, "fetched_at": None}
            for label, url in vuln_links(ident, aliases)
        ]
    kind = "cve" if is_cve(finding) else "advisory"
    return {
        **{k: v for k, v in finding.items() if k not in ("sources",)},
        "id": ident,
        "aliases": aliases,
        "severity": severity_of(finding),
        "kind": kind,
        "kind_label": "CVE" if kind == "cve" else N_("advisory (not a CVE)"),
        "confirmed": is_confirmed(finding),
        "kev": bool(
            finding.get("kev") or finding.get("known_exploited") or finding.get("cisa_kev")
        ),
        "cna": finding.get("cna") or finding.get("assigner"),
        "last_modified": finding.get("last_modified") or finding.get("record_last_modified"),
        "fetched_at": finding.get("fetched_at"),
        "sources": sources,
        "links": vuln_links(ident, aliases),
    }


def feed_rows(report: Mapping[str, Any], now: float) -> builtins.list[dict[str, Any]]:
    """Freshness of each data feed (CVE.org, NVD, CISA KEV, GHSA, distro trackers...)."""
    raw = report.get("sources") or {}
    items: builtins.list[tuple[str, Any]] = (
        list(raw.items())
        if isinstance(raw, Mapping)
        else [(str(r.get("name", "feed")), r) for r in raw if isinstance(r, Mapping)]
    )
    rows = []
    for name, raw_info in items:
        info = raw_info if isinstance(raw_info, Mapping) else {"fetched_at": raw_info}
        fetched = info.get("fetched_at") or info.get("updated_at")
        age = info.get("age_seconds")
        if age is None and fetched:
            age = _age(fetched, now)
        rows.append(
            {
                "name": str(info.get("name") or name),
                "url": _safe_url(info.get("url")),
                "fetched_at": fetched,
                "age": age,
                "official": info.get("official", True) is not False,
                "status": "warn" if age is None or float(age) > 2 * 86400 else "ok",
                "detail": info.get("detail") or info.get("error") or "",
            }
        )
    return rows


def _age(value: Any, now: float) -> float | None:
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.UTC)
    return max(0.0, now - stamp.timestamp())


def filter_findings(
    findings: builtins.list[Mapping[str, Any]], severity: str | None, component: str | None
) -> builtins.list[Mapping[str, Any]]:
    out = []
    needle = (component or "").strip().lower()
    for f in findings:
        if severity and severity in SEVERITIES and severity_of(f) != severity:
            continue
        if needle and needle not in str(f.get("component") or f.get("package") or "").lower():
            continue
        out.append(f)
    order = {s: i for i, s in enumerate(SEVERITIES)}
    return sorted(out, key=lambda f: (order[severity_of(f)], str(f.get("component", ""))))


def status_class(status: str | None) -> str:
    return {"ok": "ok", "warn": "warn", "critical": "crit"}.get(
        str(status or "").lower(), "unknown"
    )


# -- port -----------------------------------------------------------------------------------
class SecurityPort(Protocol):
    def latest(self) -> dict[str, Any]: ...

    def scan(self, job: JobHandle, *, offline: bool) -> dict[str, Any]: ...

    def generate_sbom(self, job: JobHandle, *, fmt: str, include_os: bool) -> dict[str, Any]: ...

    def list_sboms(self) -> builtins.list[dict[str, Any]]: ...

    def find_sbom(self, sbom: str) -> dict[str, Any]: ...

    def delete_sbom(self, tx: Transaction, sbom: str) -> dict[str, Any]: ...

    def suppressions(self) -> builtins.list[dict[str, Any]]: ...

    def add_suppression(
        self,
        tx: Transaction,
        *,
        vuln_id: str,
        component: str,
        justification: str,
        expires: str,
        actor: str,
    ) -> None: ...


class SecurityAdapter:
    """``local_ai_infra.security`` behind the SecurityPort."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def _module(self) -> Any:
        try:
            return importlib.import_module("local_ai_infra.security")
        except ImportError as exc:  # pragma: no cover - depends on the installation
            raise SecurityUnavailable(f"security module not available: {exc}") from exc

    def _fn(self, name: str) -> Any:
        fn = getattr(self._module(), name, None)
        if not callable(fn):
            raise SecurityUnavailable(f"local_ai_infra.security.{name} is not available yet")
        return fn

    def latest(self) -> dict[str, Any]:
        data = to_data(self._fn("latest_results")(self.ctx))
        data = data if isinstance(data, dict) else {}
        data["cve_alerts"] = cve_alert_status(self.ctx)
        return data

    def scan(self, job: JobHandle, *, offline: bool) -> dict[str, Any]:
        job.progress(5, "scanning installed components (SBOM + vulnerability databases)")
        report = to_data(self._fn("scan_vulnerabilities")(self.ctx, offline=offline))
        job.check()
        job.progress(70, "checking AI models (format, provenance, scan status, runtime)")
        models = to_data(self._fn("scan_models")(self.ctx, offline=offline))
        totals = (report or {}).get("totals", {}) if isinstance(report, dict) else {}
        status = (report or {}).get("status") if isinstance(report, dict) else None
        alert = (report or {}).get("alert") if isinstance(report, dict) else None
        if isinstance(alert, dict):
            job.log(alert_line(alert))
        job.set_result(status=status, totals=totals, models=len(models or []))
        job.progress(100, f"scan finished: {status or 'unknown'}")
        return {"report": report, "models": models}

    def generate_sbom(self, job: JobHandle, *, fmt: str, include_os: bool) -> dict[str, Any]:
        if fmt not in SBOM_FORMATS:
            raise UsageError(f"unknown SBOM format: {fmt!r}")
        enum = getattr(self._module(), "SbomFormat", None)
        value: Any = fmt
        if enum is not None:
            value = next((m for m in enum if str(getattr(m, "value", m)).lower() == fmt), fmt)
        job.progress(10, f"generating a {SBOM_FORMATS[fmt]} SBOM on the server")
        result = self._fn("generate_sbom")(self.ctx, fmt=value, include_os_packages=include_os)
        row = sbom_row(result)
        job.set_result(**{k: row[k] for k in ("id", "format", "component_count", "sha256")})
        job.progress(100, f"SBOM ready: {row['component_count']} components")
        return row

    def list_sboms(self) -> builtins.list[dict[str, Any]]:
        rows = [sbom_row(r) for r in self._fn("list_sboms")(self.ctx) or []]
        return sorted(rows, key=lambda r: str(r.get("created_at") or ""), reverse=True)

    def find_sbom(self, sbom: str) -> dict[str, Any]:
        if not SBOM_ID_RE.match(sbom):
            raise UsageError("invalid SBOM id")
        row = next((r for r in self.list_sboms() if r["id"] == sbom), None)
        if row is None:
            raise UsageError(f"no such SBOM: {sbom}")
        return row

    def delete_sbom(self, tx: Transaction, sbom: str) -> dict[str, Any]:
        row = self.find_sbom(sbom)
        tx.remove_file(Path(row["path"]))
        return row

    def suppressions(self) -> builtins.list[dict[str, Any]]:
        module = self._module()
        lister = getattr(module, "list_suppressions", None)
        data = to_data(lister(self.ctx)) if callable(lister) else None
        if data is None:
            data = self.latest().get("suppressions", [])
        return [d for d in data or [] if isinstance(d, dict)]

    def add_suppression(
        self,
        tx: Transaction,
        *,
        vuln_id: str,
        component: str,
        justification: str,
        expires: str,
        actor: str,
    ) -> None:
        adder = getattr(self._module(), "add_suppression", None)
        if not callable(adder):
            raise SecurityUnavailable(
                "creating suppressions from the console is not supported by this version",
                hint="use the CLI: local-ai security suppress ...",
            )
        adder(
            self.ctx,
            tx=tx,
            vuln_id=vuln_id,
            component=component,
            justification=justification,
            expires=expires,
            actor=actor,
        )


def validate_suppression(form: Mapping[str, str], today: dt.date) -> dict[str, str]:
    """Mandatory justification and expiry (at most one year ahead)."""
    vuln_id = form.get("vuln_id", "").strip()
    component = form.get("component", "").strip()
    justification = " ".join(form.get("justification", "").split())
    expires = form.get("expires", "").strip()
    if not VULN_ID_RE.match(vuln_id):
        raise UsageError(N_("vulnerability id: e.g. CVE-2026-12345 or GHSA-xxxx-xxxx-xxxx"))
    if len(justification) < 20:
        raise UsageError(N_("a justification of at least 20 characters is mandatory"))
    if len(justification) > 1000 or len(component) > 200:
        raise UsageError(N_("justification or component too long"))
    try:
        date = dt.date.fromisoformat(expires)
    except ValueError as exc:
        raise UsageError(N_("expiry date: YYYY-MM-DD")) from exc
    if not today < date <= today + dt.timedelta(days=366):
        raise UsageError(N_("the expiry must be in the future and at most one year ahead"))
    return {
        "vuln_id": vuln_id,
        "component": component or "*",
        "justification": justification,
        "expires": date.isoformat(),
    }


def cve_alert_status(ctx: AppContext) -> dict[str, Any]:
    """``notify.cve.status`` (never raises: the security page must render)."""
    try:
        from local_ai_infra.notify.cve import status

        return status(ctx)
    except (ImportError, LocalAIError, OSError) as exc:
        return {"enabled": False, "recipients": 0, "last": None,
                "warnings": [f"CVE alert e-mails: status unavailable ({exc})"]}  # fmt: skip


def alert_line(alert: Mapping[str, Any]) -> str:
    """One job-log line for the outcome of the CVE alert e-mail of a scan (no address)."""
    status = str(alert.get("status"))
    n = len(alert.get("findings") or [])
    lines = {
        "sent": f"CVE alert e-mailed to {alert.get('recipients')} recipient(s): {n} finding(s)",
        "nothing-new": "CVE alert: no new finding since the last alert",
        "disabled": "CVE alert e-mails are disabled (alerts.cve.enabled)",
        "smtp-disabled": "CVE alert: SMTP not configured, no e-mail",
        "no-recipients": f"CVE alert NOT sent: no recipient for {n} new finding(s)",
        "rate-limited": f"CVE alert deferred: max_per_day reached ({n} finding(s))",
    }
    return lines.get(status, f"CVE alert e-mail FAILED: {alert.get('error')} (retried next scan)")


def overview(latest: Mapping[str, Any], now: float) -> dict[str, Any]:
    """Status, totals, ages and alerts for the overview and the dashboard card."""
    report = latest.get("report") or latest.get("vulnerabilities") or latest
    report = report if isinstance(report, Mapping) else {}
    totals = {s: int((report.get("totals") or {}).get(s, 0) or 0) for s in SEVERITIES}
    created = report.get("created_at") or latest.get("created_at")
    age = _age(created, now) if created else None
    status = str(report.get("status") or ("unknown" if not created else "ok")).lower()
    # "alerts": English (JSON API); "alert_texts": the same in the page's language.
    alerts, texts = [], []
    if created is None:
        alerts.append("No vulnerability scan has run yet: click Scan now.")
        texts.append(gettext("No vulnerability scan has run yet: click Scan now."))
    elif age is not None and age > STALE_SCAN_SECONDS:
        days = int(age // 86400)
        alerts.append(f"The last vulnerability scan is {days} days old (> 7 days).")
        texts.append(gettext("The last vulnerability scan is %(days)s days old (> 7 days).",
                             days=days))  # fmt: skip
    findings = [finding_view(f) for f in report.get("findings") or [] if isinstance(f, Mapping)]
    kev = sum(1 for f in findings if f["kev"] and f["confirmed"])
    if kev:
        alerts.append(f"{kev} finding(s) are known exploited (CISA KEV): patch first.")
        texts.append(
            ngettext(
                "%(num)d finding is known exploited (CISA KEV): patch first.",
                "%(num)d findings are known exploited (CISA KEV): patch first.",
                kev,
            )
        )
    models = latest.get("models") or report.get("models") or []
    cve_alerts = latest.get("cve_alerts")
    if isinstance(cve_alerts, Mapping):
        warnings = [str(w) for w in cve_alerts.get("warnings") or []]
        alerts.extend(warnings)
        texts.extend(translate_known(w) for w in warnings)  # notify.cve diagnostics
    return {
        "alert_texts": texts,
        "cve_alerts": cve_alerts if isinstance(cve_alerts, Mapping) else None,
        "status": status,
        "status_class": status_class(status),
        "totals": totals,
        "created_at": created,
        "age": age,
        "sources_age": report.get("sources_age"),
        "alerts": alerts,
        "findings": [f for f in findings if f["confirmed"]],
        "unconfirmed": [f for f in findings if not f["confirmed"]],
        "kev": kev,
        "feeds": feed_rows(report, now),
        "models": [m for m in models if isinstance(m, Mapping)],
        "scanned": created is not None,
    }


__all__ = [
    "MODELS_NOTE",
    "SBOM_FORMATS",
    "SBOM_MEDIA_TYPES",
    "SEVERITIES",
    "SecurityAdapter",
    "SecurityPort",
    "SecurityUnavailable",
    "filter_findings",
    "finding_view",
    "overview",
    "sbom_row",
    "validate_suppression",
    "vuln_links",
]
