"""E-mail the administrators about **security-relevant** component updates.

Called after the daily check (``local-ai components check --notify``). Reuses the public
helpers of :mod:`local_ai_infra.notify.cve` (recipients = console administrators with an
e-mail + ``alerts.recipients``; SMTP settings of ``/etc/local-ai/smtp.yaml``) and never
raises: a check never fails because of an e-mail. A candidate is announced once (state in
``/var/lib/local-ai/components/notified.json``); a failed send marks nothing, so it is
retried at the next check. Each sent alert is audited (``components.alert``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from html import escape
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.cache import now_iso, state_dir
from local_ai_infra.components.model import KIND_LABELS, Status
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.notify.templates import RenderedMail

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.notify.mailer import Mailer

STATE_FILE = "notified.json"
MAX_ITEMS = 50


@dataclass
class NotifyOutcome:
    status: str
    """``sent``, ``nothing-new``, ``disabled``, ``no-recipient``, ``error``."""
    items: list[str] = field(default_factory=list)
    recipients: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "items": self.items, "recipients": self.recipients,
                "error": self.error}  # fmt: skip


def _key(status: Status, version: str) -> str:
    return f"{status.component}@{version}"


def security_items(statuses: list[Status]) -> list[tuple[Status, Any]]:
    out = []
    for status in statuses:
        for candidate in status.candidates:
            if candidate.security:
                out.append((status, candidate))
                break
    return out


def render(items: list[tuple[Status, Any]], host: str, url: str) -> RenderedMail:
    subject = f"[local-ai] {len(items)} security update(s) available on {host}"
    lines = [
        f"Security-relevant updates of managed components are available on {host}.",
        "Review them in the console (Models & components) before updating: nothing is "
        "installed automatically.",
        "",
    ]
    rows = []
    for status, cand in items[:MAX_ITEMS]:
        cves = ", ".join(cand.cves[:8]) or "security fix mentioned in the release notes"
        lines.append(f"- {status.name} ({KIND_LABELS.get(status.kind, status.kind)}): "
                     f"{status.current.version or '?'} -> {cand.version} [{cves}]")  # fmt: skip
        if cand.changelog_url:
            lines.append(f"  {cand.changelog_url}")
        link = (f'<a href="{escape(cand.changelog_url)}">notes</a>'
                if (cand.changelog_url or "").startswith("https://") else "")  # fmt: skip
        rows.append(
            f"<tr><td>{escape(status.name)}</td><td>{escape(str(status.current.version or '?'))}"
            f"</td><td>{escape(cand.version)}</td><td>{escape(cves)}</td><td>{link}</td></tr>"
        )
    lines += ["", f"Console: {url}/admin/components"]
    html = (
        f"<p>Security-relevant updates of managed components are available on "
        f"<b>{escape(host)}</b>. Nothing is installed automatically.</p>"
        "<table><tr><th>Component</th><th>Installed</th><th>Available</th><th>Security</th>"
        f"<th></th></tr>{''.join(rows)}</table>"
        f'<p><a href="{escape(url)}/admin/components">Models &amp; components</a></p>'
    )
    return RenderedMail(subject=subject, text="\n".join(lines), html=html)


def _load(ctx: AppContext) -> dict[str, Any]:
    try:
        data = json.loads((state_dir(ctx.paths) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def notify_security_updates(
    ctx: AppContext, statuses: list[Status], *, mailer: Mailer | None = None
) -> NotifyOutcome:
    """Send one digest of not-yet-announced security updates; never raises."""
    try:
        return _notify(ctx, statuses, mailer)
    except Exception as exc:  # noqa: BLE001 - an e-mail never fails the check
        ctx.console.warn(f"component update e-mail skipped: {type(exc).__name__}: {exc}")
        return NotifyOutcome("error", error=str(exc)[:300])


def _notify(ctx: AppContext, statuses: list[Status], mailer: Mailer | None) -> NotifyOutcome:
    from local_ai_infra.notify import cve  # noqa: PLC0415
    from local_ai_infra.notify.mailer import Mailer, MailError  # noqa: PLC0415
    from local_ai_infra.notify.settings import load_alert_settings, load_smtp_settings  # noqa: PLC0415

    if not ctx.settings.components.check.notify_security:
        return NotifyOutcome("disabled")
    if mailer is None:
        if not load_smtp_settings(ctx.paths.etc).enabled:
            return NotifyOutcome("disabled")
        mailer = Mailer.from_paths(ctx.paths.etc)
    state = _load(ctx)
    notified: dict[str, str] = state.get("notified") or {}
    new = [(s, c) for s, c in security_items(statuses) if _key(s, c.version) not in notified]
    if not new:
        return NotifyOutcome("nothing-new")
    addresses = cve.recipients(ctx.paths, load_alert_settings(ctx.paths.etc))
    if not addresses:
        return NotifyOutcome("no-recipient", [_key(s, c.version) for s, c in new])
    mail = render(new, cve.host_name(ctx), cve.console_url(ctx).rstrip("/"))
    sent, errors = 0, []
    for address in addresses:
        try:
            mailer.send(address, mail)
            sent += 1
        except MailError as exc:
            errors.append(f"{address}: {exc.message}")
    keys = [_key(s, c.version) for s, c in new]
    outcome = NotifyOutcome("sent" if sent else "error", keys, sent, "; ".join(errors) or None)
    if sent:
        stamp = now_iso()
        notified.update(dict.fromkeys(keys, stamp))
        state["notified"] = dict(list(notified.items())[-1000:])
        state["last"] = outcome.to_dict() | {"at": stamp}
        path = state_dir(ctx.paths) / STATE_FILE
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        atomic_write(path, json.dumps(state, indent=1).encode(), 0o640)
    _audit(ctx, outcome, addresses)
    return outcome


def _audit(ctx: AppContext, outcome: NotifyOutcome, addresses: list[str]) -> None:
    from local_ai_infra.webadmin.stores import AuditLog, audit_file  # noqa: PLC0415

    try:
        AuditLog(audit_file(ctx.paths)).record(
            actor="local-ai-component-check", action="components.alert",
            result="ok" if outcome.status == "sent" else "failed",
            recipients=len(addresses), items=outcome.items[:50], error=outcome.error,
        )  # fmt: skip
    except OSError:
        return


__all__ = ["NotifyOutcome", "notify_security_updates", "render", "security_items"]
