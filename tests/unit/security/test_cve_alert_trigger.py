"""Every vulnerability scan e-mails new findings: CLI scan and console job paths."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from typer.testing import CliRunner

from local_ai_infra.cli import security
from local_ai_infra.core.context import AppContext
from local_ai_infra.notify import cve
from local_ai_infra.notify.settings import AlertSettings, save_alert_settings, save_smtp_settings
from local_ai_infra.security import inventory as inv_mod
from local_ai_infra.webadmin.security_view import SecurityAdapter
from tests.unit.notify.test_notify import SMTP_PASSWORD, _Server, settings_for

from .conftest import Router, official_routes
from .test_scan import inventory


@pytest.fixture
def smtp(app_ctx: AppContext) -> Iterator[_Server]:
    srv = _Server(starttls=False, password=SMTP_PASSWORD)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with app_ctx.transaction("t") as tx:
        save_smtp_settings(tx, app_ctx.paths.etc, settings_for(srv))
        save_alert_settings(tx, app_ctx.paths.etc,
                            AlertSettings(recipients=["sec@example.org"]))  # fmt: skip
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def scan_env(router: Router, monkeypatch: pytest.MonkeyPatch) -> None:
    official_routes(router, kev_extra=["CVE-2026-34159"])
    monkeypatch.setattr(inv_mod, "collect_inventory", lambda ctx, **kw: inventory())
    monkeypatch.setattr("local_ai_infra.security.scan.collect_inventory",
                        lambda ctx, **kw: inventory(), raising=False)  # fmt: skip


@pytest.mark.usefixtures("scan_env")
def test_cli_scan_sends_one_alert_then_nothing(app_ctx: AppContext, smtp: _Server) -> None:
    cli = CliRunner()
    first = cli.invoke(security.app, ["scan", "--no-models", "--fail-on", "none"], obj=app_ctx)
    assert first.exit_code == 0, first.output
    (msg,) = smtp.received.messages
    assert "new vulnerabilit" in msg["Subject"]
    assert "KEV" in msg["Subject"]
    assert "CVE-2026-34159" in msg.as_string()
    assert "CVE-2002-2439" not in msg.as_string()  # unfixed OS CVEs are not listed
    assert cve.load_state(app_ctx.paths)["last"]["status"] == "sent"
    second = cli.invoke(security.app, ["scan", "--no-models", "--fail-on", "none"], obj=app_ctx)
    assert second.exit_code == 0, second.output
    assert len(smtp.received.messages) == 1


@pytest.mark.usefixtures("scan_env")
def test_suppressed_finding_is_not_alerted(app_ctx: AppContext, smtp: _Server) -> None:
    from local_ai_infra.security import add_suppression  # noqa: PLC0415

    add_suppression(app_ctx, vuln_id="CVE-2026-34159", component="llama.cpp",
                    justification="not exposed in this setup", expires="2027-06-30",
                    actor="tester")  # fmt: skip
    result = CliRunner().invoke(security.app, ["scan", "--no-models", "--fail-on", "none"],
                                obj=app_ctx)  # fmt: skip
    assert result.exit_code == 0, result.output
    assert smtp.received.messages, "other new findings are still e-mailed"
    for msg in smtp.received.messages:
        assert "CVE-2026-34159" not in msg.as_string()


class FakeJob:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.result: dict[str, Any] = {}

    def progress(self, _pct: int, message: str) -> None:
        self.lines.append(message)

    def log(self, message: str) -> None:
        self.lines.append(message)

    def check(self) -> None:
        return None

    def set_result(self, **values: Any) -> None:
        self.result.update(values)


@pytest.mark.usefixtures("scan_env")
def test_console_job_scan_alerts_and_logs(app_ctx: AppContext, smtp: _Server) -> None:
    job = FakeJob()
    SecurityAdapter(app_ctx).scan(job, offline=False)  # type: ignore[arg-type]
    assert len(smtp.received.messages) == 1
    assert any(line.startswith("CVE alert e-mailed to 1 recipient(s)") for line in job.lines)
    latest = SecurityAdapter(app_ctx).latest()
    assert latest["cve_alerts"]["last"]["status"] == "sent"
    assert latest["cve_alerts"]["warnings"] == []
