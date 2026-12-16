"""CVE alert e-mails (notify.cve) against a local fake SMTP server."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator
from email.message import Message
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.notify import cve
from local_ai_infra.notify.mailer import MailError
from local_ai_infra.notify.settings import (
    AlertSettings,
    SmtpSettings,
    load_alert_settings,
    load_smtp_settings,
    save_alert_settings,
    save_smtp_settings,
    set_smtp_password,
)
from local_ai_infra.webadmin.stores import AdminStore, audit_file
from tests.unit.notify.test_notify import SMTP_PASSWORD, _Server, settings_for

NOW = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.UTC)
ADMIN_PASSWORD = "a long admin passphrase 9"  # noqa: S105 - test value


@pytest.fixture
def server() -> Iterator[_Server]:
    import threading  # noqa: PLC0415

    srv = _Server(starttls=False, password=SMTP_PASSWORD)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def configure(
    ctx: AppContext, smtp: SmtpSettings, *, recipients: tuple[str, ...] = ("sec@example.org",),
    **cve_policy: Any,
) -> None:  # fmt: skip
    alerts = AlertSettings.model_validate({"recipients": list(recipients), "cve": cve_policy})
    with ctx.transaction("t") as tx:
        save_smtp_settings(tx, ctx.paths.etc, smtp)
        save_alert_settings(tx, ctx.paths.etc, alerts)
        if smtp.username:
            set_smtp_password(tx, ctx.paths.etc, SMTP_PASSWORD)


def finding(ident: str, severity: str = "high", **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": ident, "component": "openssl", "version": "3.0.2", "severity": severity,
        "score": {"critical": 9.8, "high": 7.5, "medium": 5.0, "low": 2.0}.get(severity),
        "fixed": "3.0.15", "kev": False, "confirmed": True, "suppression": None,
        "advice": "upgrade openssl to >= 3.0.15",
        "sources": [
            {"name": "CVE.org", "url": f"https://www.cve.org/CVERecord?id={ident}",
             "role": "record"},
            {"name": "OpenSSL advisory", "url": "https://openssl-library.org/news/secadv/x.txt",
             "role": "match"},
            {"name": "tracker", "url": "javascript:alert(1)", "role": "match"},
        ],
    }  # fmt: skip
    data.update(extra)
    return data


def report(*findings: dict[str, Any], models: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"created_at": "2026-12-15T11:58:00Z", "findings": list(findings),
            "models": models or []}  # fmt: skip


def body(msg: Message, subtype: str = "plain") -> str:
    for part in msg.walk():
        if part.get_content_type() == f"text/{subtype}":
            payload = part.get_payload(decode=True)
            assert isinstance(payload, bytes)
            return payload.decode()
    raise AssertionError(subtype)


def audits(ctx: AppContext) -> list[dict[str, Any]]:
    path = audit_file(ctx.paths)
    if not path.exists():
        return []
    entries = [json.loads(line) for line in path.read_text().splitlines()]
    return [e for e in entries if e["action"] == "security.alert"]


# -- selection --------------------------------------------------------------------------------
def test_new_findings_once_then_known(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server))
    scan = report(finding("CVE-2026-0001", "critical"), finding("CVE-2026-0002", "high"))
    first = cve.after_scan(app_ctx, scan, now=NOW)
    assert first.status == "sent"
    assert first.recipients == 1
    (msg,) = server.received.messages
    assert msg["To"] == "sec@example.org"
    assert msg["Subject"].startswith("[local-ai] 2 new vulnerabilities (1 critical, 1 high) on ")
    again = cve.after_scan(app_ctx, scan, now=NOW + dt.timedelta(hours=1))
    assert again.status == "nothing-new"
    assert len(server.received.messages) == 1
    # Same CVE on another installed version is a new finding.
    upgraded = report(finding("CVE-2026-0001", "critical", version="3.0.3"))
    assert cve.after_scan(app_ctx, upgraded, now=NOW + dt.timedelta(hours=2)).status == "sent"
    entry = audits(app_ctx)[-1]
    assert entry["result"] == "ok"
    assert entry["details"]["addresses"] == ["sec@example.org"]
    assert entry["details"]["findings"] == ["CVE-2026-0001"]


def test_threshold_kev_override_and_escalation(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server))
    medium = finding("CVE-2026-0003", "medium")
    assert cve.after_scan(app_ctx, report(medium), now=NOW).status == "nothing-new"
    low_kev = finding("CVE-2026-0004", "low", kev=True)
    assert cve.after_scan(app_ctx, report(low_kev), now=NOW).status == "sent"
    assert "KEV" in server.received.messages[-1]["Subject"]
    # A known finding: re-alert only when its severity rises or it enters KEV.
    high = finding("CVE-2026-0005", "high")
    cve.after_scan(app_ctx, report(high), now=NOW)
    sent = len(server.received.messages)
    assert cve.after_scan(app_ctx, report(high), now=NOW).status == "nothing-new"
    raised = cve.after_scan(app_ctx, report(finding("CVE-2026-0005", "critical")), now=NOW)
    assert raised.findings[0]["change"] == "severity raised"
    kev = cve.after_scan(app_ctx, report(finding("CVE-2026-0005", "critical", kev=True)), now=NOW)
    assert kev.findings[0]["change"] == "now known exploited (KEV)"
    assert len(server.received.messages) == sent + 2
    # With min_severity medium, the medium finding alerts at the next scan.
    current = load_alert_settings(app_ctx.paths.etc)
    alerts = current.model_copy(
        update={"cve": current.cve.model_copy(update={"min_severity": "medium"})}
    )
    with app_ctx.transaction("t") as tx:
        save_alert_settings(tx, app_ctx.paths.etc, alerts)
    assert cve.after_scan(app_ctx, report(medium), now=NOW).status == "sent"


def test_suppressed_and_unconfirmed_never_alert(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server))
    suppressed = finding("CVE-2026-0006", "critical", suppression={"reason": "not reachable"})
    unconfirmed = finding("CVE-2026-0007", "critical", confirmed=False)
    assert cve.after_scan(app_ctx, report(suppressed, unconfirmed), now=NOW).status == "nothing-new"
    assert server.received.messages == []


def test_model_findings_follow_the_policy(app_ctx: AppContext, server: _Server) -> None:
    risky = {"id": "qwen3", "repo": "Qwen/Qwen3-8B", "revision": "abc123", "source": "hf",
             "risk": "critical", "reasons": ["critical: pickle file with code"]}  # fmt: skip
    configure(app_ctx, settings_for(server), include_model_findings=False)
    assert cve.after_scan(app_ctx, report(models=[risky]), now=NOW).status == "nothing-new"
    configure(app_ctx, settings_for(server))
    out = cve.after_scan(app_ctx, report(models=[risky]), now=NOW)
    assert out.status == "sent"
    text = body(server.received.messages[-1])
    assert "AI model risk" in text
    assert "https://huggingface.co/Qwen/Qwen3-8B" in text


# -- content ----------------------------------------------------------------------------------
def test_digest_content(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server, username="mailer"))
    evil = finding("CVE-2026-0008", "critical", kev=True, component="<script>x</script>")
    cve.after_scan(app_ctx, report(evil, finding("CVE-2026-0009", "high")), now=NOW)
    (msg,) = server.received.messages
    assert msg["Subject"] == (
        f"[local-ai] 2 new vulnerabilities (1 critical, 1 high, KEV) on {cve.host_name(app_ctx)}"
    )
    text, html = body(msg), body(msg, "html")
    for expected in ("Scan time (UTC): 2026-12-15T11:58:00Z", "CVE-2026-0008", "3.0.2",
                     "fixed: 3.0.15", "CVSS 9.8", "KEV", "upgrade openssl",
                     "https://www.cve.org/CVERecord?id=CVE-2026-0008",
                     "https://openssl-library.org/news/secadv/x.txt",
                     "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
                     "/admin/security", "Full report, SBOM"):  # fmt: skip
        assert expected in text, expected
    assert "javascript:" not in text
    assert "javascript:" not in html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    # Only the sources a finding carries: no KEV link for the non-KEV finding.
    assert text.count("cisa.gov") == 1
    raw = msg.as_string()
    assert SMTP_PASSWORD not in raw
    assert "lai_" not in raw


def test_test_alert_is_marked(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server))
    out = cve.send_test_alert(app_ctx, actor="admin")
    assert out.status == "sent"
    (msg,) = server.received.messages
    assert msg["Subject"].startswith("[local-ai] TEST: 1 new vulnerability")
    assert "THIS IS A TEST ALERT" in body(msg)
    assert cve.TEST_ID in body(msg)
    assert audits(app_ctx)[-1]["target"] == "test"
    assert not cve.state_file(app_ctx.paths).exists()  # a test marks nothing as notified


# -- limits and failures ----------------------------------------------------------------------
def test_rate_limit_per_finding_mode(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server), digest=False, max_per_day=2)
    scan = report(*(finding(f"CVE-2026-01{i:02d}", "critical") for i in range(3)))
    first = cve.after_scan(app_ctx, scan, now=NOW)
    assert first.status == "sent"
    assert first.mails == 2
    assert first.deferred == 1
    assert len(server.received.messages) == 2
    assert all(m["Subject"].startswith("[local-ai] 1 new vulnerability") for m in
               server.received.messages)  # fmt: skip
    limited = cve.after_scan(app_ctx, scan, now=NOW + dt.timedelta(hours=1))
    assert limited.status == "rate-limited"
    assert limited.deferred == 1
    later = cve.after_scan(app_ctx, scan, now=NOW + dt.timedelta(hours=25))
    assert later.status == "sent"
    assert [f["id"] for f in later.findings] == ["CVE-2026-0102"]


def test_send_failure_is_retried(app_ctx: AppContext, server: _Server) -> None:
    port = server.server_address[1]
    server.shutdown()
    server.server_close()
    configure(app_ctx, settings_for(server, port=port, timeout=2.0))
    scan = report(finding("CVE-2026-0010", "critical"))
    failed = cve.after_scan(app_ctx, scan, now=NOW)
    assert failed.status == "error"
    assert failed.error
    assert "CVE-2026-0010|openssl|3.0.2" not in cve.load_state(app_ctx.paths)["notified"]
    entry = audits(app_ctx)[-1]
    assert entry["result"] == "error"
    assert entry["details"]["findings"] == ["CVE-2026-0010"]
    warnings = cve.status(app_ctx)["warnings"]
    assert any("failed" in w for w in warnings)
    # Next scan with a working server: the same finding is sent.
    srv = _Server(starttls=False, password=SMTP_PASSWORD)
    import threading  # noqa: PLC0415

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        configure(app_ctx, settings_for(srv))
        assert cve.after_scan(app_ctx, scan, now=NOW).status == "sent"
        assert len(srv.received.messages) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_no_recipients_warns(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server), recipients=())
    out = cve.after_scan(app_ctx, report(finding("CVE-2026-0011", "critical")), now=NOW)
    assert out.status == "no-recipients"
    assert server.received.messages == []
    assert cve.NO_RECIPIENT_WARNING in cve.status(app_ctx)["warnings"]
    with pytest.raises(MailError):
        cve.send_test_alert(app_ctx, actor="admin")
    # An administrator with an e-mail is a recipient.
    store = AdminStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        store.set_password(tx, "root-admin", ADMIN_PASSWORD)
        store.set_email(tx, "root-admin", "Admin@Example.org")
    assert cve.status(app_ctx)["warnings"] == []
    assert cve.after_scan(app_ctx, report(finding("CVE-2026-0011", "critical")),
                          now=NOW).status == "sent"  # fmt: skip
    assert server.received.messages[-1]["To"] == "Admin@Example.org"
    # Password change keeps the e-mail.
    with app_ctx.transaction("t") as tx:
        store.set_password(tx, "root-admin", ADMIN_PASSWORD + "x")
    assert store.load()["root-admin"].email == "Admin@Example.org"


def test_smtp_disabled_or_alerts_off(app_ctx: AppContext, server: _Server) -> None:
    scan = report(finding("CVE-2026-0012", "critical"))
    assert cve.after_scan(app_ctx, scan, now=NOW).status == "smtp-disabled"
    assert not cve.state_file(app_ctx.paths).exists()
    assert cve.status(app_ctx)["warnings"] == []  # SMTP not configured: silent
    configure(app_ctx, settings_for(server), enabled=False)
    assert cve.after_scan(app_ctx, scan, now=NOW).status == "disabled"
    assert server.received.messages == []


def test_settings_sections_are_kept(app_ctx: AppContext, server: _Server) -> None:
    configure(app_ctx, settings_for(server), min_severity="critical", max_per_day=3)
    with app_ctx.transaction("t") as tx:  # the console/installer rewrites the smtp section
        save_smtp_settings(tx, app_ctx.paths.etc, settings_for(server, from_name="AI"))
    alerts = load_alert_settings(app_ctx.paths.etc)
    assert alerts.cve.min_severity == "critical"
    assert alerts.recipients == ["sec@example.org"]
    with app_ctx.transaction("t") as tx:
        save_alert_settings(tx, app_ctx.paths.etc, AlertSettings())
    assert load_smtp_settings(app_ctx.paths.etc).from_name == "AI"
    with pytest.raises(ValueError, match="e-mail"):
        AlertSettings.model_validate({"recipients": ["a@b.org, c@d.org"]})


def test_after_scan_never_raises(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(cve, "_after_scan", boom)
    assert cve.after_scan(app_ctx, report()).status == "error"
