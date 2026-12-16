"""Web-OS shell of both web UIs: the notification shade (top) and the status bar (bottom).

Pure functions that turn data the apps already have into display items, so the routes stay
small and the rules are testable without a server:

* :func:`admin_notices` (console): active alerts of the metrics snapshot, security scan
  warnings, the TLS and OS-updates banners, pending OS package updates, finished or failed
  background jobs of the last 24 hours;
* :func:`chat_notices` (chat): account notices only (second factor, model service), never
  host internals (least privilege);
* :func:`runtime_dot`, :func:`gpu_summary`: compact values of the console status bar.

Every notice has a stable ``id`` (hash of its level and text) so the browser shows a toast
only for a notice it has not seen yet in this tab (``lai-shell.js``). Texts are translated
here (plain text, escaped by the templates).
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from local_ai_infra.i18n import gettext, ngettext

LEVELS = ("crit", "warn", "info", "ok")
"""Display order (most urgent first); also the CSS modifier of an item."""
MFA_HINT = "Not enabled. A second factor protects your account if your password leaks."
JOB_WINDOW = 24 * 3600.0
MAX_JOBS = 5


@dataclass(frozen=True)
class Notice:
    level: str
    text: str
    href: str | None = None
    when: float | None = None

    @property
    def id(self) -> str:
        digest = hashlib.sha256(f"{self.level}\x00{self.text}".encode()).hexdigest()
        return digest[:16]


def _sorted(notices: Iterable[Notice]) -> list[Notice]:
    seen: set[str] = set()
    unique = []
    for notice in notices:
        if notice.id not in seen:
            seen.add(notice.id)
            unique.append(notice)
    return sorted(unique, key=lambda n: (LEVELS.index(n.level), -(n.when or 0.0)))


def admin_notices(
    *,
    snapshot: Mapping[str, Any] | None = None,
    security: Mapping[str, Any] | None = None,
    banners: Iterable[Mapping[str, Any] | None] = (),
    pending: Mapping[str, Any] | None = None,
    jobs: Iterable[Mapping[str, Any]] = (),
    now: float | None = None,
) -> list[Notice]:
    """Notices of the console shade, most urgent first."""
    now = time.time() if now is None else now
    found: list[Notice] = []
    for alert in (snapshot or {}).get("alerts") or []:
        if not isinstance(alert, Mapping):
            continue
        level = "crit" if alert.get("severity") == "critical" else "warn"
        text = str(alert.get("summary") or alert.get("name") or "")
        if text:
            found.append(Notice(level, text, "/admin/"))
    if security:
        if security.get("error"):
            found.append(Notice("warn", str(security["error"]), "/admin/security"))
        for text in security.get("alert_texts") or []:
            found.append(Notice("warn", str(text), "/admin/security"))
    for banner in banners:
        if banner and banner.get("message"):
            level = "warn" if banner.get("kind") == "warn" else "crit"
            found.append(Notice(level, str(banner["message"]), str(banner.get("href") or "")))
    total = (pending or {}).get("total")
    if isinstance(total, int) and total > 0:
        text = ngettext("%(num)d package update is pending.",
                        "%(num)d package updates are pending.", total)  # fmt: skip
        security_count = (pending or {}).get("security")
        if isinstance(security_count, int) and security_count > 0:
            text += " " + ngettext("%(num)d of them is a security update.",
                                   "%(num)d of them are security updates.",
                                   security_count)  # fmt: skip
        found.append(Notice("warn" if security_count else "info", text, "/admin/updates"))
    recent = [j for j in jobs if j.get("finished") and now - float(j["finished"]) < JOB_WINDOW]
    recent.sort(key=lambda j: -float(j["finished"]))
    for job in recent[:MAX_JOBS]:
        title, status = str(job.get("title") or job.get("kind") or ""), job.get("status")
        href = f"/admin/jobs/{job.get('id')}"
        when = float(job["finished"])
        if status == "succeeded":
            found.append(Notice("ok", gettext("Job finished: %(title)s", title=title), href, when))
        elif status in ("failed", "interrupted"):
            found.append(Notice("crit", gettext("Job failed: %(title)s", title=title), href, when))
    return _sorted(found)


def chat_notices(
    *, mfa_policy: str, mfa_enabled: bool, model_error: str | None = None
) -> list[Notice]:
    """Notices of the chat shade: the account and the model service, nothing of the host."""
    found: list[Notice] = []
    if model_error:
        found.append(Notice("crit", gettext("Models unavailable: %(error)s", error=model_error)))
    if mfa_policy != "off" and not mfa_enabled:
        text = gettext(MFA_HINT)
        found.append(Notice("info", text, "/_auth/account"))
    return _sorted(found)


def field(row: Any, name: str, default: Any = None) -> Any:
    """``row[name]`` or ``row.name`` (runtime rows are dicts or objects)."""
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def runtime_dot(runtime: Any) -> str:
    """Status class of a runtime for the status bar dot (same rules as ``runtime_status``)."""
    if not field(runtime, "available", True):
        return "unknown"
    state, healthy = field(runtime, "state", ""), field(runtime, "healthy")
    if state == "active":
        return "warn" if healthy is False else "ok"
    if state in ("activating", "reloading", "deactivating"):
        return "run"
    if state == "failed":
        return "crit"
    return "off"


def served_model(runtimes: Iterable[Any]) -> str | None:
    """Model served by the first active runtime that names one."""
    for runtime in runtimes:
        if field(runtime, "state") == "active" and field(runtime, "served_model"):
            return str(field(runtime, "served_model"))
    return None


def gpu_summary(snapshot: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Mean utilization and total VRAM use of the GPUs of a snapshot (``None``: no GPU)."""
    gpus = [g for g in (snapshot or {}).get("gpus") or [] if isinstance(g, Mapping)]
    if not gpus:
        return None
    utils = [float(g["util"]) for g in gpus if isinstance(g.get("util"), int | float)]
    used = sum(float(g.get("mem_used") or 0) for g in gpus)
    total = sum(float(g.get("mem_total") or 0) for g in gpus)
    return {
        "count": len(gpus),
        "util": sum(utils) / len(utils) if utils else None,
        "vram_percent": 100.0 * used / total if total else None,
    }
