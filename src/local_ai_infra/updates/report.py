# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""E-mail report of an updates run (through :mod:`local_ai_infra.notify.mailer`).

Recipients are those of the CVE alerts (:func:`local_ai_infra.notify.cve.recipients`):
console administrators with an e-mail plus ``alerts.recipients``. ``updates.notify``:

* ``on-change``: packages changed, the run failed/aborted, or a reboot is required;
* ``always``: every run (including "no change" and notify-only runs);
* ``errors``: failed or aborted runs only.

A failed run (post-check regression, native updater error) is marked ``ACTION REQUIRED`` in
the subject: the notify module sets no priority header, so the subject carries the urgency.
Sending never raises: the outcome is stored in the report and audited
(``updates.report`` in the console audit log).
"""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.notify.templates import RenderedMail

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.notify.mailer import Mailer
    from local_ai_infra.settings.updates import UpdatesSettings

MAX_ROWS = 300
FAILED = ("failed", "aborted")


def should_notify(policy: str, report: dict[str, Any]) -> bool:
    result = report.get("result")
    if result in ("skipped", "dry-run", "refused", None):
        return False
    if result in FAILED:
        return True
    if policy == "errors":
        return False
    if policy == "always":
        return True
    pkgs = report.get("packages") or {}
    changed = any(pkgs.get(k) for k in ("upgraded", "installed", "removed"))
    return changed or bool((report.get("reboot") or {}).get("required"))


def _clean(value: Any, limit: int = 300) -> str:
    return "".join(c for c in str(value) if c >= " " and c != "\x7f")[:limit]


def subject(report: dict[str, Any], host: str) -> str:
    result = report.get("result")
    pkgs = report.get("packages") or {}
    n = sum(len(pkgs.get(k) or []) for k in ("upgraded", "installed", "removed"))
    if result == "failed":
        head = "[local-ai] ACTION REQUIRED: updates failed"
    elif result == "aborted":
        head = "[local-ai] updates aborted (pre-check)"
    elif n:
        head = f"[local-ai] {n} package(s) updated"
    elif result == "notify":
        pending = (report.get("pending") or {}).get("total")
        head = f"[local-ai] {pending if pending is not None else '?'} update(s) pending"
    else:
        head = "[local-ai] no update installed"
    if (report.get("reboot") or {}).get("required"):
        head += ", reboot required"
    return _clean(f"{head} on {host}", 200)


def lines(report: dict[str, Any], *, console_url: str) -> list[str]:  # noqa: PLR0915
    """Plain-text body (also the source of the HTML part)."""
    pkgs = report.get("packages") or {}
    reboot = report.get("reboot") or {}
    pending = report.get("pending") or {}
    out = [
        f"Run {report.get('id')} ({report.get('trigger')}"
        + (f" by {report.get('actor')}" if report.get("actor") else "")
        + f"), result: {str(report.get('result')).upper()}",
        f"Distribution: {report.get('distribution')}; mechanism: {report.get('mechanism')}; "
        f"mode: {report.get('mode')}; scope: {report.get('scope')}",
        f"Started {report.get('started')} UTC, duration {report.get('duration_s')} s",
    ]
    if report.get("errors"):
        out.append("")
        out.append("ERRORS:")
        out += [f"- {_clean(e, 500)}" for e in report["errors"]]
    regressions = [r for r in report.get("postchecks") or [] if r.get("regression")]
    if regressions:
        out.append("")
        out.append("Post-check regressions (passed before the update, fail now):")
        out += [f"- {r['name']}: {_clean(r.get('detail'))}" for r in regressions]
    if report.get("warnings"):
        out.append("")
        out.append("Warnings:")
        out += [f"- {_clean(w, 500)}" for w in report["warnings"][:30]]
    rows = []
    for item in (pkgs.get("upgraded") or [])[:MAX_ROWS]:
        rows.append(f"- {item['name']}: {item['from']} -> {item['to']}")
    for item in (pkgs.get("installed") or [])[:MAX_ROWS]:
        rows.append(f"- {item['name']}: (new) {item['to']}")
    for item in (pkgs.get("removed") or [])[:MAX_ROWS]:
        rows.append(f"- {item['name']}: {item['from']} (removed)")
    out.append("")
    out.append(f"What changed ({len(rows)}):" if rows else "What changed: nothing.")
    out += [_clean(r, 400) for r in rows]
    if report.get("advisories"):
        out.append("")
        out.append(
            "Security advisories pending before the run: " + ", ".join(report["advisories"][:40])
        )
    if pending:
        out.append("")
        out.append(
            f"Pending before the run: {pending.get('total')} update(s), {pending.get('security')} "
            f"security, {pending.get('held')} held"
        )
    if report.get("held_security"):
        out.append(
            "Held packages with a security update (install them manually in a maintenance "
            "window): " + ", ".join(report["held_security"][:30])
        )
    restarts = report.get("restarts") or {}
    if restarts.get("restarted"):
        out.append("Restarted (replaced libraries): " + ", ".join(restarts["restarted"]))
    if restarts.get("pending"):
        out.append(
            "Restart pending (runtimes, reloads the model): " + ", ".join(restarts["pending"])
        )
    out.append("")
    if reboot.get("required"):
        out.append(
            f"REBOOT REQUIRED: {reboot.get('reason')}. Action: {reboot.get('action')} "
            f"({reboot.get('detail') or '-'})"
        )
    else:
        out.append("Reboot: not required.")
    out += _component_lines(report.get("components"))
    if report.get("result") == "failed":
        out.append("")
        out.append(
            "Packages are never rolled back automatically. Recovery: "
            + _clean(report.get("recovery"), 800)
        )
    out.append("")
    out.append(f"Full report: {console_url.rstrip('/')}/updates/history/{report.get('id')}")
    if report.get("log"):
        out.append(f"Native updater log on the server: {report['log']}")
    return out


def _component_lines(comps: Any) -> list[str]:
    """``component_updates_summary`` (pinned runtimes, images, models, the tool): upgrades
    stay manual; the report only lists what is available."""
    if not isinstance(comps, dict) or not comps:
        return []
    out = ["", "Pinned components (runtimes, images, models, local-ai; manual upgrade):"]
    if comps.get("error"):
        out.append(f"- summary unavailable: {_clean(comps['error'])}")
        return out
    out.append(
        f"- {comps.get('total', 0)} update(s) available, {comps.get('security', 0)} security, "
        f"checked {_clean(comps.get('checked_at') or 'never')}"
    )
    items = comps.get("items")
    for item in (items if isinstance(items, list) else [])[:30]:
        if isinstance(item, dict):
            flag = " [security]" if item.get("security") else ""
            out.append(
                f"  {_clean(item.get('kind'))} {_clean(item.get('name'))}: "
                f"{_clean(item.get('current'))} -> {_clean(item.get('latest'))}{flag}"
            )
    return out


def render(report: dict[str, Any], *, host: str, console_url: str) -> RenderedMail:
    body = lines(report, console_url=console_url)
    text = "\n".join(body) + "\n"
    html_lines = []
    for line in body:
        if not line:
            continue
        tag = (
            "strong"
            if line.isupper() or line.startswith(("ERRORS", "REBOOT", "Post-check"))
            else "span"
        )
        html_lines.append(f"<div><{tag}>{escape(line)}</{tag}></div>")
    html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
        '<body style="font-family:sans-serif">' + "".join(html_lines) + "</body></html>"
    )
    return RenderedMail(subject(report, host), text, html)


def send_report(
    ctx: AppContext,
    report: dict[str, Any],
    settings: UpdatesSettings,
    *,
    mailer: Mailer | None = None,
) -> dict[str, Any]:
    """Send per ``settings.notify``; never raises. Returns the outcome stored in the report."""
    try:
        return _send(ctx, report, settings, mailer)
    except Exception as exc:  # noqa: BLE001 - an e-mail never fails the run
        ctx.console.warn(f"updates report e-mail skipped: {type(exc).__name__}: {exc}")
        return {"status": "error", "error": str(exc)[:300]}


def _send(
    ctx: AppContext, report: dict[str, Any], settings: UpdatesSettings, mailer: Mailer | None
) -> dict[str, Any]:
    from local_ai_infra.notify import cve
    from local_ai_infra.notify.mailer import Mailer as RealMailer
    from local_ai_infra.notify.mailer import MailError
    from local_ai_infra.notify.settings import load_alert_settings, load_smtp_settings

    if not should_notify(settings.notify, report):
        return {"status": "not-needed", "policy": settings.notify}
    try:
        smtp, alerts = load_smtp_settings(ctx.paths.etc), load_alert_settings(ctx.paths.etc)
    except LocalAIError as exc:
        return {"status": "error", "error": exc.message}
    if not smtp.enabled and mailer is None:
        return {"status": "smtp-disabled"}
    addresses = cve.recipients(ctx.paths, alerts)
    if not addresses:
        ctx.console.warn("updates report: no recipient (administrator e-mail or alerts.recipients)")
        return {"status": "no-recipients"}
    mail = render(report, host=cve.host_name(ctx), console_url=cve.console_url(ctx))
    sender = mailer or RealMailer.from_paths(ctx.paths.etc)
    sent, errors = 0, []
    for address in addresses:
        try:
            sender.send(address, mail)
            sent += 1
        except MailError as exc:
            errors.append(f"{address}: {exc.message}")
    outcome = {
        "status": "sent" if sent else "error",
        "recipients": len(addresses),
        "sent": sent,
        "subject": mail.subject,
        "error": "; ".join(errors)[:500] or None,
    }
    _audit(ctx, report, outcome, addresses)
    return outcome


def _audit(
    ctx: AppContext, report: dict[str, Any], outcome: dict[str, Any], addresses: list[str]
) -> None:
    try:
        from local_ai_infra.webadmin.stores import AuditLog, audit_file

        AuditLog(audit_file(ctx.paths)).record(
            actor=report.get("actor") or "local-ai-update",
            action="updates.report",
            result="ok" if outcome["status"] == "sent" and not outcome["error"] else "error",
            target=report.get("id"),
            recipients=len(addresses),
            addresses=addresses,
            run_result=report.get("result"),
            error=outcome.get("error"),
        )
    except (ImportError, OSError, LocalAIError):
        return


__all__ = ["lines", "render", "send_report", "should_notify", "subject"]
