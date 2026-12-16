"""CVE alert e-mails: after every vulnerability scan, warn the administrators of NEW findings.

Called by :func:`local_ai_infra.security.scan.scan_vulnerabilities` once the report is saved,
so every scan alerts, whoever started it (console job, ``local-ai security scan``, a timer).
:func:`after_scan` never raises: a scan never fails because of an e-mail.

What alerts (policy ``alerts.cve`` in ``/etc/local-ai/smtp.yaml``, :class:`CveAlertSettings`):

* a confirmed, not suppressed finding whose key (vulnerability id x component x installed
  version) was never notified, at or above ``min_severity`` -- or known exploited (CISA KEV)
  whatever its severity;
* a finding already notified whose severity rose, or that entered the KEV catalog;
* with ``include_model_findings``, an AI model rated ``high``/``critical`` risk.

Already-notified keys are kept in ``/var/lib/local-ai/security/cve-alerts.json`` (0640, owner
of the directory: ``local-ai``), so re-scans do not repeat an alert. A failed send marks
nothing: the same findings are retried at the next scan. ``max_per_day`` caps the e-mails
per rolling 24 hours (findings over the cap wait for the next scan).

Recipients: console administrators with an e-mail (``admins.json``) plus
``alerts.recipients``. No recipient: nothing is sent and the security page and ``doctor``
warn. E-mails never contain a secret or a token; each sent alert is audited
(``security.alert`` in the console audit log, with the recipients and the finding ids).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import socket
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.i18n import DEFAULT_LANGUAGE, N_, get_language, gettext, ngettext, use_language
from local_ai_infra.notify.mailer import Mailer, MailError
from local_ai_infra.notify.settings import (
    AlertSettings,
    SmtpSettings,
    load_alert_settings,
    load_smtp_settings,
)
from local_ai_infra.notify.templates import RenderedMail

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.paths import Paths

STATE_FILE = "cve-alerts.json"
LOCK_FILE = "cve-alerts.lock"
STATE_MODE = 0o640
RANK = {"unknown": 0, "none": 1, "low": 2, "medium": 3, "high": 4, "critical": 5}
MODEL_RISKS = ("high", "critical")
MAX_LINKS = 5
MAX_ROWS = 200
"""Findings listed in one e-mail (the console page has the full report)."""
HISTORY_DAYS = 400
"""Notified keys not seen for this long are forgotten (bounded state file)."""
SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
VULN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,80}$")
KEV_URL = "https://www.cisa.gov/known-exploited-vulnerabilities-catalog?search_api_fulltext={}"
TEST_ID = "CVE-0000-TEST"

# Outcome statuses.
SENT, NOTHING, DISABLED, NO_SMTP, NO_RECIPIENTS, RATE_LIMITED, ERROR = (
    "sent", "nothing-new", "disabled", "smtp-disabled", "no-recipients", "rate-limited", "error",
)  # fmt: skip


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _iso(when: dt.datetime) -> str:
    return when.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(text: Any) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    except ValueError:
        return None


# -- findings -----------------------------------------------------------------------------------
@dataclass
class AlertItem:
    key: str
    id: str
    component: str
    version: str
    severity: str
    kev: bool = False
    fixed: str | None = None
    score: float | None = None
    advice: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)
    kind: str = "vulnerability"
    change: str = "new"
    """``new``, ``severity raised`` or ``now known exploited (KEV)``."""

    def summary(self) -> dict[str, Any]:
        return {"id": self.id, "component": self.component, "version": self.version,
                "severity": self.severity, "kev": self.kev, "change": self.change}  # fmt: skip


def _https(url: Any) -> str | None:
    text = str(url or "")
    return text if text.startswith("https://") and len(text) < 500 and " " not in text else None


def _links(finding: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Official links the finding carries (its sources), plus the KEV entry when listed."""
    out: list[tuple[str, str]] = []
    for source in finding.get("sources") or []:
        if not isinstance(source, Mapping):
            continue
        url = _https(source.get("url"))
        if url and all(url != u for _, u in out):
            out.append((str(source.get("name") or "source")[:60], url))
    ident = str(finding.get("id") or "")
    if finding.get("kev") and ident.upper().startswith("CVE-") and VULN_ID_RE.match(ident):
        out.append(("CISA KEV", KEV_URL.format(ident.upper())))
    return out[:MAX_LINKS]


def items_from_report(report: Mapping[str, Any], *, include_models: bool) -> list[AlertItem]:
    """Alert candidates of a saved scan report (``ScanReport.to_dict()``): confirmed, open."""
    items: list[AlertItem] = []
    for f in report.get("findings") or []:
        if not isinstance(f, Mapping) or f.get("suppression") or f.get("confirmed") is False:
            continue
        ident, component = str(f.get("id") or ""), str(f.get("component") or "")
        version = str(f.get("version") or "")
        if not ident or not component:
            continue
        score = f.get("score")
        items.append(AlertItem(
            key=f"{ident}|{component}|{version}", id=ident, component=component,
            version=version, severity=str(f.get("severity") or "unknown").lower(),
            kev=bool(f.get("kev")), fixed=f.get("fixed") or None,
            score=float(score) if isinstance(score, int | float) else None,
            advice=str(f.get("advice") or ""), links=_links(f),
        ))  # fmt: skip
    if include_models:
        for m in report.get("models") or []:
            if not isinstance(m, Mapping) or str(m.get("risk")) not in MODEL_RISKS:
                continue
            repo, revision = str(m.get("repo") or m.get("id") or ""), str(m.get("revision") or "")
            reasons = [str(r) for r in m.get("reasons") or []]
            links = (
                [("Hugging Face", f"https://huggingface.co/{repo}")]
                if (m.get("source") in ("hf", "huggingface") and SAFE_REPO_RE.match(repo))
                else []
            )
            items.append(AlertItem(
                key=f"model|{m.get('id')}|{revision}", id="AI model risk",
                component=str(m.get("id") or repo), version=revision[:16],
                severity=str(m.get("risk")), advice=(reasons[0] if reasons else "")[:200],
                links=links, kind="model",
            ))  # fmt: skip
    return items


def select(
    items: list[AlertItem], notified: Mapping[str, Mapping[str, Any]], min_severity: str
) -> list[AlertItem]:
    """New or escalated items at/above ``min_severity`` (KEV always)."""
    floor = RANK[min_severity]
    out = []
    for item in items:
        rank = RANK.get(item.severity, 0)
        if rank < floor and not item.kev:
            continue
        seen = notified.get(item.key)
        if seen is None:
            item.change = "new"
        elif item.kev and not seen.get("kev"):
            item.change = "now known exploited (KEV)"
        elif rank > RANK.get(str(seen.get("severity")), 0):
            item.change = "severity raised"
        else:
            continue
        out.append(item)
    order = {k: -v for k, v in RANK.items()}
    out.sort(key=lambda i: (not i.kev, order.get(i.severity, 0), -(i.score or 0), i.id))
    return out


# -- e-mail ---------------------------------------------------------------------------------------
def counts(items: list[AlertItem]) -> dict[str, int]:
    result: dict[str, int] = {}
    for item in items:
        result[item.severity] = result.get(item.severity, 0) + 1
    return {k: result[k] for k in sorted(result, key=lambda k: -RANK.get(k, 0))}


SEVERITY_NAMES = {
    "critical": N_("critical"), "high": N_("high"), "medium": N_("medium"), "low": N_("low"),
}  # fmt: skip


def _severity(name: str) -> str:
    return gettext(SEVERITY_NAMES[name]) if name in SEVERITY_NAMES else name


def subject_of(
    items: list[AlertItem], host: str, *, test: bool = False, lang: str | None = None
) -> str:
    with use_language(lang):
        n = len(items)
        extra = [f"{v} {_severity(k)}" for k, v in counts(items).items()
                 if k in ("critical", "high")]  # fmt: skip
        if any(i.kev for i in items):
            extra.append("KEV")
        detail = f" ({', '.join(extra)})" if extra else ""
        text = ngettext("%(num)d new vulnerability%(detail)s on %(host)s",
                        "%(num)d new vulnerabilities%(detail)s on %(host)s", n,
                        detail=detail, host=host)  # fmt: skip
        prefix = "[local-ai] " + (gettext("TEST:") + " " if test else "")
    return (prefix + text)[:200]


def _clean(value: Any, limit: int = 300) -> str:
    return "".join(c for c in str(value) if c >= " " and c != "\x7f")[:limit]


def render_alert(
    items: list[AlertItem], *, host: str, scan_time: str, console_url: str, test: bool = False,
    lang: str | None = None,
) -> RenderedMail:  # fmt: skip
    """Plain text + HTML digest in ``lang``. Values are cleaned (one line) and HTML-escaped."""
    with use_language(lang):
        return _render_alert(items, host=host, scan_time=scan_time, console_url=console_url,
                             test=test, lang=get_language())  # fmt: skip


def _render_alert(
    items: list[AlertItem], *, host: str, scan_time: str, console_url: str, test: bool, lang: str
) -> RenderedMail:
    shown = items[:MAX_ROWS]
    tally = ", ".join(f"{v} {_severity(k)}" for k, v in counts(items).items()) or gettext(
        "no finding"
    )
    kev = sum(1 for i in items if i.kev)
    security_url = console_url.rstrip("/") + "/security"
    fixed_word = gettext("fixed:")
    advice_word = gettext("Advice:")
    head = [
        *([gettext("THIS IS A TEST ALERT: the finding below is fake (CVE-0000-TEST).")]
          if test else []),
        gettext("Server: %(host)s", host=host),
        gettext("Scan time (UTC): %(time)s", time=scan_time),
        gettext("New or changed findings: %(count)s (%(tally)s)", count=len(items), tally=tally)
        + (ngettext("; %(num)d known exploited (CISA KEV): patch it first",
                    "; %(num)d known exploited (CISA KEV): patch these first", kev)
           if kev else ""),
    ]  # fmt: skip
    rows = []
    for i in shown:
        rows.append(
            f"- {i.id} [{_severity(i.severity)}{', KEV' if i.kev else ''}"
            f"{f', CVSS {i.score}' if i.score is not None else ''}] {i.component} "
            f"{i.version or '-'} -> {fixed_word} {i.fixed or '-'} ({i.change})"
            + (f"\n  {advice_word} {_clean(i.advice)}" if i.advice else "")
            + "".join(f"\n  {name}: {url}" for name, url in i.links)
        )
    full_report = gettext("Full report, SBOM and suppressions:")
    tail = [
        *([ngettext("... and %(num)d more.", "... and %(num)d more.", len(items) - len(shown))]
          if len(items) > len(shown) else []),
        f"{full_report} {security_url}",
        gettext("This e-mail lists only findings that are new since the last alert; findings "
                "already reported are not repeated. Suppressed findings are never alerted."),
    ]  # fmt: skip
    text = "\n".join(head) + "\n\n" + "\n".join(_clean(r, 2000) for r in rows) + "\n\n"
    text += "\n".join(tail) + "\n"

    def cell(value: Any) -> str:
        return f'<td style="border:1px solid #ccc;padding:4px">{value}</td>'

    html_rows = []
    for i in shown:
        links = "<br>".join(
            f'<a href="{escape(url, quote=True)}">{escape(name)}</a>' for name, url in i.links
        )
        html_rows.append("<tr>" + "".join([
            cell(escape(_clean(i.id))),
            cell(f"{escape(_clean(i.component))}<br><small>{escape(_clean(i.change))}</small>"),
            cell(escape(_clean(i.version) or "-")),
            cell(escape(_clean(i.fixed or "-"))),
            cell(escape(_severity(i.severity)) + (f" ({i.score})" if i.score is not None else "")),
            cell("<strong>KEV</strong>" if i.kev else ""),
            cell(escape(_clean(i.advice))),
            cell(links),
        ]) + "</tr>")  # fmt: skip
    titles = (gettext("ID"), gettext("Component"), gettext("Installed"), gettext("Fixed in"),
              gettext("Severity (CVSS)"), "KEV", gettext("Advice"), gettext("Sources"))  # fmt: skip
    header = "".join(
        f'<th style="border:1px solid #ccc;padding:4px;text-align:left">{escape(h)}</th>'
        for h in titles
    )
    html = (
        f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8"></head>'
        '<body style="font-family:sans-serif">'
        + "".join(f"<p>{escape(_clean(line))}</p>" for line in head)
        + f'<table style="border-collapse:collapse"><tr>{header}</tr>{"".join(html_rows)}</table>'
        + "".join(f"<p>{escape(_clean(line))}</p>" for line in tail[:-2])
        + f'<p>{escape(full_report)} <a href="{escape(security_url, quote=True)}">'
        f"{escape(security_url)}</a></p><p><small>{escape(tail[-1])}</small></p>"
        "</body></html>"
    )
    return RenderedMail(subject_of(items, host, test=test, lang=lang), text, html)


# -- state ----------------------------------------------------------------------------------------
def state_dir(paths: Paths) -> Path:
    return paths.state / "security"


def state_file(paths: Paths) -> Path:
    return state_dir(paths) / STATE_FILE


def load_state(paths: Paths) -> dict[str, Any]:
    try:
        data = json.loads(state_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("notified", {})
    data.setdefault("sent", [])
    return data


def _inherit_owner(path: Path) -> None:
    """A file created by root takes the owner of its directory (shared with ``local-ai``)."""
    if os.geteuid() != 0:
        return
    with contextlib.suppress(OSError):
        st, parent = path.stat(), path.parent.stat()
        if (st.st_uid, st.st_gid) != (parent.st_uid, parent.st_gid):
            os.chown(path, parent.st_uid, parent.st_gid)


def save_state(paths: Paths, data: dict[str, Any]) -> None:
    path = state_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    atomic_write(path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode(), STATE_MODE)
    _inherit_owner(path)


@contextlib.contextmanager
def _locked(paths: Paths) -> Iterator[None]:
    """Serialize alerting (a console job and a CLI scan at the same time send once)."""
    lock = state_dir(paths) / LOCK_FILE
    lock.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    fd = os.open(lock, os.O_RDONLY | os.O_CREAT, 0o644)
    try:
        _inherit_owner(lock)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


# -- outcome, audit -------------------------------------------------------------------------------
@dataclass
class AlertOutcome:
    status: str
    findings: list[dict[str, Any]] = field(default_factory=list)
    recipients: int = 0
    mails: int = 0
    deferred: int = 0
    error: str | None = None
    at: str = field(default_factory=lambda: _iso(_now()))

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "findings": self.findings, "recipients": self.recipients,
                "mails": self.mails, "deferred": self.deferred, "error": self.error,
                "at": self.at}  # fmt: skip


def _audit(
    paths: Paths, actor: str, result: str, outcome: AlertOutcome, addresses: list[str],
    *, test: bool = False,
) -> None:  # fmt: skip
    from local_ai_infra.webadmin.stores import AuditLog, audit_file  # noqa: PLC0415

    path = audit_file(paths)
    existed = path.exists()
    try:
        AuditLog(path).record(
            actor=actor, action="security.alert", result=result, target="test" if test else "cve",
            recipients=len(addresses), addresses=addresses, mails=outcome.mails,
            findings=[f["id"] for f in outcome.findings][:50], deferred=outcome.deferred,
            error=outcome.error,
        )  # fmt: skip
    except OSError:
        return
    if not existed:
        _inherit_owner(path)


# -- recipients, context -------------------------------------------------------------------
def admin_addresses(paths: Paths) -> list[str]:
    from local_ai_infra.webadmin.stores import AdminStore  # noqa: PLC0415

    try:
        admins = AdminStore(paths).load()
    except (OSError, ValueError, LocalAIError):
        return []
    return [a.email for a in admins.values() if a.email]


def recipient_languages(ctx: AppContext, addresses: list[str]) -> dict[str, list[str]]:
    """``{language: [addresses]}``: an administrator's language for their address, else
    ``web.default_language`` (``alerts.recipients`` are not accounts)."""
    from local_ai_infra.notify.chat import admin_language  # noqa: PLC0415
    from local_ai_infra.webadmin.stores import AdminStore  # noqa: PLC0415

    try:
        default = admin_language(ctx)
    except (LocalAIError, OSError, ValueError):
        default = DEFAULT_LANGUAGE
    try:
        admins = AdminStore(ctx.paths).load()
    except (OSError, ValueError, LocalAIError):
        admins = {}
    by_address = {a.email.lower(): a.language for a in admins.values() if a.email}
    groups: dict[str, list[str]] = {}
    for address in addresses:
        groups.setdefault(by_address.get(address.lower()) or default, []).append(address)
    return groups


def _deliver_localized(
    ctx: AppContext, mailer: Mailer, addresses: list[str], make: Callable[[str], RenderedMail]
) -> tuple[int, list[str]]:
    """Render once per recipient language and deliver."""
    delivered, errors = 0, []
    for lang, group in recipient_languages(ctx, addresses).items():
        count, failed = _deliver(mailer, group, make(lang))
        delivered += count
        errors += failed
    return delivered, errors


def recipients(paths: Paths, alerts: AlertSettings) -> list[str]:
    out: list[str] = []
    for address in [*admin_addresses(paths), *alerts.recipients]:
        if address.lower() not in (a.lower() for a in out):
            out.append(address)
    return out


def host_name(ctx: AppContext) -> str:
    try:
        from local_ai_infra.notify.chat import _host  # noqa: PLC0415

        name = _host(ctx)
    except (LocalAIError, OSError, AttributeError):
        name = "localhost"
    return socket.gethostname() if name == "localhost" else name


def console_url(ctx: AppContext) -> str:
    from local_ai_infra.settings.web import load_web_settings  # noqa: PLC0415

    try:
        web = load_web_settings(ctx.paths.etc, ctx.settings.web.model_dump())
    except (LocalAIError, OSError):
        web = ctx.settings.web
    return web.public_url()


def cve_enabled(smtp: SmtpSettings, alerts: AlertSettings) -> bool:
    return smtp.enabled if alerts.cve.enabled is None else (alerts.cve.enabled and smtp.enabled)


def status(ctx: AppContext) -> dict[str, Any]:
    """For the security page and ``doctor``: configuration, recipients, last outcome, warnings."""
    warnings: list[str] = []
    try:
        smtp, alerts = load_smtp_settings(ctx.paths.etc), load_alert_settings(ctx.paths.etc)
    except LocalAIError as exc:
        return {"enabled": False, "recipients": 0, "last": None,
                "warnings": [f"CVE alert e-mails: invalid settings: {exc.message}"]}  # fmt: skip
    enabled = cve_enabled(smtp, alerts)
    count = len(recipients(ctx.paths, alerts))
    if enabled and count == 0:
        warnings.append(NO_RECIPIENT_WARNING)
    last = load_state(ctx.paths).get("last")
    if enabled and isinstance(last, Mapping) and last.get("status") == ERROR:
        warnings.append(
            f"The last CVE alert e-mail failed ({last.get('at')}): {last.get('error')}. "
            "It is retried at the next scan."
        )
    return {"enabled": enabled, "smtp": smtp.enabled, "recipients": count,
            "min_severity": alerts.cve.min_severity, "digest": alerts.cve.digest,
            "max_per_day": alerts.cve.max_per_day, "last": last,
            "warnings": warnings}  # fmt: skip


NO_RECIPIENT_WARNING = (
    "CVE alert e-mails are enabled but nobody receives them: set an e-mail on an "
    "administrator account (Settings or Credentials) or add alerts.recipients (/admin/smtp)."
)


# -- sending --------------------------------------------------------------------------------------
def _deliver(mailer: Mailer, addresses: list[str], mail: RenderedMail) -> tuple[int, list[str]]:
    delivered, errors = 0, []
    for address in addresses:
        try:
            mailer.send(address, mail)
            delivered += 1
        except MailError as exc:
            errors.append(f"{address}: {exc.message}")
    return delivered, errors


def after_scan(
    ctx: AppContext,
    report: Mapping[str, Any],
    *,
    actor: str | None = None,
    mailer: Mailer | None = None,
    now: dt.datetime | None = None,
) -> AlertOutcome:
    """Alert on new findings of ``report``; never raises (see the module docstring)."""
    try:
        return _after_scan(ctx, report, actor=actor, mailer=mailer, now=now or _now())
    except Exception as exc:  # noqa: BLE001 - an alert must never fail the scan
        ctx.console.warn(f"CVE alert e-mail skipped: {type(exc).__name__}: {exc}")
        return AlertOutcome(ERROR, error=str(exc)[:300])


def _after_scan(
    ctx: AppContext, report: Mapping[str, Any], *, actor: str | None, mailer: Mailer | None,
    now: dt.datetime,
) -> AlertOutcome:  # fmt: skip
    if ctx.dry_run:
        return AlertOutcome(DISABLED)
    etc = ctx.paths.etc
    try:
        smtp, alerts = load_smtp_settings(etc), load_alert_settings(etc)
    except LocalAIError as exc:
        ctx.console.warn(f"CVE alert e-mails: {exc.message}")
        return AlertOutcome(ERROR, error=exc.message)
    if not smtp.enabled:
        return AlertOutcome(NO_SMTP)
    if not cve_enabled(smtp, alerts):
        return AlertOutcome(DISABLED)
    who = actor or ("cli" if os.geteuid() == 0 else "local-ai")
    policy = alerts.cve
    with _locked(ctx.paths):
        state = load_state(ctx.paths)
        notified: dict[str, Any] = state["notified"]
        items = items_from_report(report, include_models=policy.include_model_findings)
        chosen = select(items, notified, policy.min_severity)
        if not chosen:
            outcome = AlertOutcome(NOTHING)
            ctx.console.verbose("CVE alerts: no new finding to report")
            return outcome
        addresses = recipients(ctx.paths, alerts)
        if not addresses:
            ctx.console.warn(NO_RECIPIENT_WARNING)
            outcome = AlertOutcome(NO_RECIPIENTS, [i.summary() for i in chosen])
            state["last"] = outcome.to_dict()
            save_state(ctx.paths, state)
            return outcome
        day_ago = now - dt.timedelta(days=1)
        sent = [s for s in state["sent"] if (_parse(s) or now) > day_ago]
        slots = policy.max_per_day - len(sent)
        if slots <= 0:
            outcome = AlertOutcome(RATE_LIMITED, [i.summary() for i in chosen],
                                   len(addresses), deferred=len(chosen))  # fmt: skip
            ctx.console.warn(
                f"CVE alerts: {len(chosen)} new finding(s) not e-mailed: max_per_day "
                f"({policy.max_per_day}) reached; retried at the next scan"
            )
            state["last"] = outcome.to_dict()
            save_state(ctx.paths, state)
            _audit(ctx.paths, who, "skipped", outcome, addresses)
            return outcome
        batches = [chosen] if policy.digest else [[i] for i in chosen][:slots]
        scan_time = str(report.get("created_at") or "") or _iso(now)
        done, errors, mails = _send_batches(
            ctx, mailer or Mailer.from_paths(etc), addresses, batches, scan_time
        )
        sent += [_iso(now)] * mails
        state["sent"] = sent
        stamp = _iso(now)
        for item in done:
            notified[item.key] = {"severity": item.severity, "kev": item.kev, "at": stamp}
        _forget_old(notified, now)
        outcome = AlertOutcome(
            SENT if done else ERROR, [i.summary() for i in (done or chosen)], len(addresses),
            mails=mails, deferred=len(chosen) - len(done) if done else 0, at=_iso(now),
            error="; ".join(errors)[:500] or None,
        )  # fmt: skip
        state["last"] = outcome.to_dict()
        save_state(ctx.paths, state)
    _audit(ctx.paths, who, "ok" if done and not errors else "error", outcome, addresses)
    _report(ctx, outcome, addresses, errors)
    return outcome


def _report(
    ctx: AppContext, outcome: AlertOutcome, addresses: list[str], errors: list[str]
) -> None:
    done = outcome.findings if outcome.status == SENT else []
    deferred = outcome.deferred
    if done:
        ctx.console.ok(
            f"CVE alert e-mailed to {len(addresses)} recipient(s): {len(done)} new finding(s)"
            + (f"; {deferred} deferred (max_per_day)" if deferred else "")
        )
    if errors:
        ctx.console.warn(
            "CVE alert e-mail failed for " + "; ".join(errors)[:500]
            + ("" if done else " -- retried at the next scan")
        )  # fmt: skip


def _send_batches(
    ctx: AppContext, mailer: Mailer, addresses: list[str], batches: list[list[AlertItem]],
    scan_time: str,
) -> tuple[list[AlertItem], list[str], int]:  # fmt: skip
    """(items delivered to at least one recipient, errors, e-mails sent)."""
    host, url = host_name(ctx), console_url(ctx)
    done: list[AlertItem] = []
    errors: list[str] = []
    mails = 0
    for batch in batches:

        def make(lang: str, batch: list[AlertItem] = batch) -> RenderedMail:
            return render_alert(batch, host=host, scan_time=scan_time, console_url=url,
                                lang=lang)  # fmt: skip

        delivered, failed = _deliver_localized(ctx, mailer, addresses, make)
        errors += failed
        if delivered:
            mails += 1
            done += batch
    return done, errors, mails


def _forget_old(notified: dict[str, Any], now: dt.datetime) -> None:
    limit = now - dt.timedelta(days=HISTORY_DAYS)
    for key in [k for k, v in notified.items() if (_parse(v.get("at")) or now) < limit]:
        del notified[key]


def fake_finding() -> AlertItem:
    return AlertItem(
        key="test", id=TEST_ID, component="example-component (TEST)", version="1.0.0",
        severity="critical", kev=True, fixed="1.0.1", score=9.8,
        advice="TEST ALERT: nothing to do; this finding is fake.",
        links=[("CVE.org", "https://www.cve.org/")], change="test",
    )  # fmt: skip


def send_test_alert(
    ctx: AppContext, *, actor: str, to: str | None = None, mailer: Mailer | None = None
) -> AlertOutcome:
    """Send a clearly marked fake alert to ``to`` or to every recipient; raises MailError."""
    alerts = load_alert_settings(ctx.paths.etc)
    addresses = [to] if to else recipients(ctx.paths, alerts)
    if not addresses:
        raise MailError("no recipient: set an administrator e-mail or alerts.recipients")
    mailer = mailer or Mailer.from_paths(ctx.paths.etc)
    item = fake_finding()
    host, url, when = host_name(ctx), console_url(ctx), _iso(_now())

    def make(lang: str) -> RenderedMail:
        return render_alert([item], host=host, scan_time=when, console_url=url, test=True,
                            lang=lang)  # fmt: skip

    delivered, errors = _deliver_localized(ctx, mailer, addresses, make)
    outcome = AlertOutcome(SENT if delivered else ERROR, [item.summary()], len(addresses),
                           mails=1 if delivered else 0,
                           error="; ".join(errors)[:500] or None)  # fmt: skip
    _audit(ctx.paths, actor, "ok" if not errors else "error", outcome, addresses, test=True)
    if errors:
        raise MailError("test CVE alert not sent: " + "; ".join(errors)[:400])
    return outcome
