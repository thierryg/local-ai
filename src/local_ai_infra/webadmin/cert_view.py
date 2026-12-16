# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""Console side of the TLS certificates page: port, host adapter and view model.

The page lives on its own "Certificates" entry rather than in Settings: Settings is a
read-only summary of web.yaml, while this page has live checks, per-site tables and
mutating actions (renew, upload) that each need a confirmation step and a job log.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.i18n import N_, gettext
from local_ai_infra.webadmin import certrenew, certstatus
from local_ai_infra.webadmin.certstatus import CertReport, CertStatusCache

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.web import WebSettings
    from local_ai_infra.webadmin.jobs import JobHandle

LEVEL_CLASS = {"OK": "ok", "WARNING": "warn", "CRITICAL": "crit", "UNKNOWN": "unknown"}
BANNER_LEVELS = {"WARNING": N_("WARNING"), "CRITICAL": N_("CRITICAL")}
"""Level word of the global banner (translated when the banner is built)."""
SITE_LABELS = {"console": N_("Web console"), "api": N_("API front")}
"""Translatable names of the checked sites (``certstatus.Site.label`` stays English)."""
LEVEL_LABELS = {
    "OK": N_("OK"),
    "WARNING": N_("WARNING"),
    "CRITICAL": N_("CRITICAL"),
    "UNKNOWN": N_("UNKNOWN"),
}


def level_label(level: str) -> str:
    """Level word shown on the pages (the level code stays English in records)."""
    return gettext(LEVEL_LABELS[level]) if level in LEVEL_LABELS else level


class CertPort(Protocol):
    def report(self, *, force: bool = False) -> CertReport: ...
    def peek(self) -> CertReport | None: ...
    def renew(self, job: JobHandle, actor: str, site: str, *, force: bool) -> None: ...
    def upload(self, job: JobHandle, actor: str, cert_pem: bytes, key_pem: bytes) -> None: ...
    def validate_upload(self, cert_pem: bytes, key_pem: bytes) -> dict[str, Any]: ...
    def preflight(self) -> list[str]: ...


class HostCertService:
    """Live checks in-process (no privilege); renew/upload through the root unit."""

    def __init__(
        self,
        ctx: AppContext,
        settings: WebSettings,
        *,
        requests: certrenew.CertRequests | None = None,
        check: Callable[[], CertReport] | None = None,
        preflight: Callable[[str], list[str]] | None = None,
    ) -> None:
        self.ctx = ctx
        self.settings = settings
        self.requests = requests or certrenew.CertRequests(ctx)
        self.cache = CertStatusCache(
            check or (lambda: certstatus.check_certificates(ctx, settings)),
            ttl=settings.cert_check_cache_seconds,
        )
        self._preflight = preflight

    def report(self, *, force: bool = False) -> CertReport:
        return self.cache.get(force=force)

    def peek(self) -> CertReport | None:
        return self.cache.peek()

    def _run(self, job: JobHandle, rid: str) -> None:
        job.log(f"request {rid} queued; starting {certrenew.RENEW_UNIT}")
        self.requests.start()
        result = self.requests.follow(rid, job.log, job.cancelled)
        self.cache.get(force=True)
        if not result.get("ok"):
            raise LocalAIError(str(result.get("error") or "failed"), hint=result.get("hint"))
        job.set_result(**{k: v for k, v in result.items() if isinstance(v, str | int | bool)})

    def renew(self, job: JobHandle, actor: str, site: str, *, force: bool) -> None:
        self._run(job, self.requests.submit("renew", actor, site=site, force=force))

    def upload(self, job: JobHandle, actor: str, cert_pem: bytes, key_pem: bytes) -> None:
        rid = self.requests.submit("upload", actor, cert_pem=cert_pem, key_pem=key_pem)
        self._run(job, rid)

    def validate_upload(self, cert_pem: bytes, key_pem: bytes) -> dict[str, Any]:
        return certrenew.validate_upload(cert_pem, key_pem, self.settings.domain)

    def preflight(self) -> list[str]:
        if self.settings.tls_mode != "letsencrypt" or not self.settings.domain:
            return []
        if self._preflight is not None:
            return self._preflight(self.settings.domain)
        from local_ai_infra.webadmin.caddy import letsencrypt_preflight

        return letsencrypt_preflight(self.settings.domain)


# -- view model -------------------------------------------------------------------------------
def _when(value: str | None) -> dict[str, str] | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return {
        "iso": moment.astimezone(UTC).isoformat(),
        "utc": moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "server": moment.astimezone().strftime("%Y-%m-%d %H:%M %Z"),
    }


def _issuer_kind(details: certstatus.CertDetails, mode: str) -> str:
    if details.ca_kind in ("letsencrypt", "letsencrypt-staging", "internal"):
        return details.ca_kind
    return "provided" if mode == "provided" else details.ca_kind


def view(report: CertReport | None, now: float | None = None) -> dict[str, Any]:
    """Plain data for templates (and nothing the JSON API does not already expose)."""
    if report is None:
        return {
            "level": "UNKNOWN",
            "level_label": level_label("UNKNOWN"),
            "level_class": "unknown",
            "sites": [],
            "checked": None,
        }
    moment = time.time() if now is None else now
    sites = []
    for s in report.sites:
        det = s.details
        renewal = s.renewal or {}
        sites.append(
            {
                "name": s.site.name,
                "label": gettext(SITE_LABELS[s.site.name])
                if s.site.name in SITE_LABELS
                else certstatus.localize(s.site.label),
                "port": s.site.port,
                "domain": s.site.server_name,
                "mode": s.mode,
                "level": s.level,
                "level_label": level_label(s.level),
                "level_class": LEVEL_CLASS.get(s.level, "unknown"),
                "reasons": [certstatus.localize(r) for r in s.reasons],
                "hints": s.hints,
                "notes": [certstatus.localize(n) for n in s.notes],
                "issuer": certstatus.localize(det.issuer_label) if det else None,
                "issuer_kind": _issuer_kind(det, s.mode) if det else None,
                "issuer_dn": det.issuer if det else None,
                "subject": det.subject if det else None,
                "sans": list(det.sans) if det else [],
                "serial": det.serial if det else None,
                "key": (f"{det.key_type}" + (f" {det.key_size} bits" if det.key_size else ""))
                if det
                else None,
                "signature": det.signature_algorithm if det else None,
                "sha256": det.sha256 if det else None,
                "lifetime_days": round(det.lifetime_seconds / 86400, 1) if det else None,
                "valid_from": _when(det.not_before) if det else None,
                "valid_until": _when(det.not_after) if det else None,
                "days_left": s.days_left,
                "used_pct": s.lifetime_used_pct,
                "renewal_due": _when(renewal.get("due_at")),
                "renewal_overdue": bool(renewal.get("overdue")),
                "renewal_due_now": bool(renewal.get("due")),
                "renewal_source": renewal.get("source"),
                "chain_length": s.served.chain_length,
                "chain": [certstatus.localize(c) for c in s.served.chain],
                "trusted": s.served.trusted,
                "trust_error": s.served.trust_error,
                "hostname_match": s.hostname_match,
                "error": s.served.error,
                "stored": s.stored.to_dict() if s.stored else None,
            }
        )
    worst = report.level
    return {
        "level": worst,
        "level_label": level_label(worst),
        "level_class": LEVEL_CLASS.get(worst, "unknown"),
        "mode": report.mode,
        "sites": sites,
        "local_ca": report.local_ca,
        "checked": _when(datetime.fromtimestamp(report.checked_at, UTC).isoformat()),
        "age_seconds": max(0.0, moment - report.checked_at),
    }


def banner(report: CertReport | None) -> dict[str, Any] | None:
    """Global banner when any site is WARNING or CRITICAL (texts in the request's language)."""
    if report is None or report.level not in ("WARNING", "CRITICAL"):
        return None
    worst = [s for s in report.sites if s.level == report.level]
    first = worst[0]
    reason = certstatus.localize(first.reasons[0]) if first.reasons else first.level
    level = gettext(BANNER_LEVELS[report.level])
    label = SITE_LABELS.get(first.site.name)
    return {
        "level": level,
        "kind": "error" if report.level == "CRITICAL" else "warn",
        "message": gettext(
            "TLS certificate %(level)s: %(site)s (%(server)s:%(port)s): %(reason)s",
            level=level,
            site=gettext(label) if label else first.site.label,
            server=first.site.server_name,
            port=first.site.port,
            reason=reason,
        ),
    }
