"""``local-ai doctor``: verdicts, per-section checks, read-only behavior, CLI exit codes."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import doctor as doctor_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, UsageError
from local_ai_infra.models.store import LockedFile, LockEntry, ModelLock
from local_ai_infra.runtimes import base
from local_ai_infra.services.doctor import (
    FAIL,
    OK,
    SKIP,
    WARN,
    DoctorProbes,
    DoctorReport,
    run_doctor,
)
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webadmin import certstatus
from tests.conftest import FakeRunner
from tests.unit.webadmin.certs import issue, le_chain

GIB = 1024**3
SHA = "a" * 40


def probes(**overrides: Any) -> DoctorProbes:
    values: dict[str, Any] = {
        "readiness": lambda ctx: ("ready", []),
        "listening": lambda ctx, port: [],
        "https": lambda *a: SimpleNamespace(status=200, error=None, cert_not_after=None),
        "certs": lambda ctx, settings: SimpleNamespace(sites=[]),
        "transport": httpx.MockTransport(lambda r: httpx.Response(200)),
        "disk_usage": lambda path: SimpleNamespace(free=500 * GIB),
        # security section: tests/unit/services/test_doctor_security.py
        "scan_timer": lambda ctx: None,
        # time and updates sections: tests/unit/services/test_doctor_time_updates.py
        "time_status": lambda ctx: None,
        "updates_status": lambda ctx: None,
        "cve_status": lambda ctx: {
            "enabled": False,
            "smtp": False,
            "recipients": 0,
            "warnings": [],
        },
    }
    values.update(overrides)
    return DoctorProbes(**values)


def by(report: DoctorReport, section: str) -> list[Any]:
    return [c for c in report.checks if c.section == section]


def status_of(report: DoctorReport, section: str) -> set[str]:
    return {c.status for c in by(report, section)}


@pytest.fixture
def runner(app_ctx: AppContext) -> FakeRunner:
    assert isinstance(app_ctx.runner, FakeRunner)
    return app_ctx.runner


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    def install(status: int) -> None:
        def client(timeout: float = 5.0) -> httpx.Client:
            transport = httpx.MockTransport(lambda r: httpx.Response(status, text="loading"))
            return httpx.Client(transport=transport, timeout=timeout)

        monkeypatch.setattr(base, "http_client", client)

    return install


def write_config(root: Path, text: str = "runtimes:\n  default: llama.cpp\n") -> None:
    path = root / "etc/local-ai/config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def install_llama(root: Path) -> None:
    release = root / "opt/local-ai/llama.cpp/1.1.1-cpu"
    release.mkdir(parents=True)
    (release / ".local-ai-release.json").write_text(
        json.dumps({"version": "1.1.1", "backend": "cpu"}), encoding="utf-8"
    )
    (root / "opt/local-ai/llama.cpp/current").symlink_to("1.1.1-cpu")
    unit = root / "etc/systemd/system/local-ai-llama.service"
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text("[Unit]\n", encoding="utf-8")


def test_fresh_host_is_degraded_and_read_only(
    app_ctx: AppContext, fake_root: Path, runner: FakeRunner
) -> None:
    report = run_doctor(app_ctx, probes=probes())
    assert report.verdict == "DEGRADED"
    assert report.exit_code is ExitCode.DEGRADED
    config = by(report, "config")
    assert config[0].status == WARN
    assert "defaults" in config[0].detail
    assert config[1].status == OK  # runtime pins
    assert status_of(report, "units") == {SKIP}  # no systemctl
    runtimes = by(report, "runtimes")
    assert runtimes[0].status == WARN
    assert "not installed" in runtimes[0].detail
    assert "local-ai install --runtime llama.cpp" in runtimes[0].remediation
    for section in ("api", "monitoring", "web", "models", "logs"):
        assert status_of(report, section) == {SKIP}, section
    assert status_of(report, "disk") == {OK}
    # strictly read-only: nothing written, no mutating command
    assert not any(fake_root.rglob("*.json"))
    assert all(call[:2] in {("systemctl", "is-active"), ("systemctl", "is-enabled")}
               or call[0] in {"ss"} for call in runner.calls)  # fmt: skip


def test_failed_unit_and_unhealthy_runtime_fail(
    app_ctx: AppContext, fake_root: Path, runner: FakeRunner, http: Callable[[int], None]
) -> None:
    write_config(fake_root)
    install_llama(fake_root)
    runner.available.add("systemctl")
    runner.script[("systemctl", "is-active")] = (3, "failed\n", "")
    runner.script[("systemctl", "is-enabled")] = (0, "enabled\n", "")
    http(503)
    report = run_doctor(app_ctx, probes=probes())
    assert report.verdict == "FAILED"
    assert report.exit_code is ExitCode.FAILURE
    unit = by(report, "units")[0]
    assert (unit.name, unit.status) == ("local-ai-llama.service", FAIL)
    assert "journalctl -u local-ai-llama.service" in unit.remediation
    runtime = by(report, "runtimes")[0]
    assert runtime.status == FAIL
    assert "503" in runtime.detail
    assert ("systemctl", "is-active", "local-ai-llama.service") in runner.calls


def test_healthy_installation_is_ok(
    app_ctx: AppContext, fake_root: Path, runner: FakeRunner, http: Callable[[int], None]
) -> None:
    write_config(fake_root)
    install_llama(fake_root)
    runner.available.add("systemctl")
    runner.script[("systemctl", "is-active")] = (0, "active\n", "")
    runner.script[("systemctl", "is-enabled")] = (0, "enabled\n", "")
    http(200)
    report = run_doctor(app_ctx, probes=probes())
    assert report.verdict == "OK", [c for c in report.checks if c.status != OK]
    assert report.exit_code is ExitCode.OK


def test_disabled_unit_warns(app_ctx: AppContext, fake_root: Path, runner: FakeRunner) -> None:
    install_llama(fake_root)
    runner.available.add("systemctl")
    runner.script[("systemctl", "is-active")] = (0, "active\n", "")
    runner.script[("systemctl", "is-enabled")] = (1, "disabled\n", "")
    report = run_doctor(app_ctx, sections=["units"], probes=probes())
    assert by(report, "units")[0].status == WARN
    assert "systemctl enable --now" in by(report, "units")[0].remediation


def test_invalid_config_fails_and_skips_dependent_sections(
    app_ctx: AppContext, fake_root: Path
) -> None:
    write_config(fake_root, "runtimes:\n  default: not-a-runtime\n")
    report = run_doctor(app_ctx, probes=probes())
    assert by(report, "config")[0].status == FAIL
    assert "invalid configuration" in by(report, "config")[0].detail
    assert status_of(report, "runtimes") == {SKIP}
    assert report.exit_code is ExitCode.FAILURE


def test_system_readiness_mapping(app_ctx: AppContext) -> None:
    for verdict, expected in (("ready", OK), ("ready_with_warnings", WARN), ("not_ready", FAIL)):
        report = run_doctor(
            app_ctx,
            sections=["system"],
            probes=probes(readiness=lambda ctx, v=verdict: (v, ["WARN RAM: low"])),
        )
        assert by(report, "system")[0].status == expected


def test_section_errors_never_crash(app_ctx: AppContext) -> None:
    def boom(ctx: AppContext) -> tuple[str, list[str]]:
        raise OSError("permission denied on /sys")

    report = run_doctor(app_ctx, sections=["system"], probes=probes(readiness=boom))
    check = by(report, "system")[0]
    assert check.status == FAIL
    assert "OSError" in check.detail


def test_models_quick_verification(app_ctx: AppContext, fake_root: Path) -> None:
    store = fake_root / "var/lib/local-ai/models/acme/tiny" / SHA
    store.mkdir(parents=True)
    (store / "tiny.gguf").write_bytes(b"x" * 10)
    entry = LockEntry(
        id="acme--tiny",
        source="hf",
        repo="acme/tiny",
        sha=SHA,
        files=[LockedFile(path="tiny.gguf", size=10, sha256="0" * 64)],
        installed_at="2026-12-15T00:00:00Z",
        store_path=str(store),
    )
    lock = fake_root / "var/lib/local-ai/models.lock"
    lock.write_bytes(ModelLock(lock, [entry]).to_bytes())
    # quick mode: sizes only, so the deliberately wrong digest is not read
    assert status_of(run_doctor(app_ctx, sections=["models"], probes=probes()), "models") == {OK}
    (store / "tiny.gguf").write_bytes(b"x" * 3)
    report = run_doctor(app_ctx, sections=["models"], probes=probes())
    assert by(report, "models")[0].status == FAIL
    lock.write_text("{not json", encoding="utf-8")
    report = run_doctor(app_ctx, sections=["models"], probes=probes())
    assert by(report, "models")[0].name == "models.lock"
    assert by(report, "models")[0].status == FAIL


def test_selected_but_not_installed_models_warn(app_ctx: AppContext, fake_root: Path) -> None:
    write_config(fake_root, "models:\n  selected:\n    - id: acme--tiny\n")
    report = run_doctor(app_ctx, sections=["models"], probes=probes())
    assert by(report, "models")[0].status == WARN


@pytest.mark.parametrize(("free_gib", "expected"), [(500, OK), (30, WARN), (5, FAIL)])
def test_disk_thresholds(app_ctx: AppContext, free_gib: int, expected: str) -> None:
    report = run_doctor(
        app_ctx,
        sections=["disk"],
        probes=probes(disk_usage=lambda p: SimpleNamespace(free=free_gib * GIB)),
    )
    assert by(report, "disk")[0].status == expected  # default reserve: 20 GiB


def test_recent_log_errors_are_reported_redacted(app_ctx: AppContext, fake_root: Path) -> None:
    logs = fake_root / "var/log/local-ai"
    logs.mkdir(parents=True)
    (logs / "install-1.log").write_text(
        "2026-12-15T10:00:00Z [ OK ] fine\n"
        "2026-12-15T10:00:01Z [FAIL] upstream refused token=lai_abcdefghijklmnopqrstuv\n",
        encoding="utf-8",
    )
    old = logs / "install-0.log"
    old.write_text("[FAIL] ancient\n", encoding="utf-8")
    stale = time.time() - 3 * 86400
    os.utime(old, (stale, stale))
    report = run_doctor(app_ctx, sections=["logs"], probes=probes())
    check = by(report, "logs")[0]
    assert check.status == WARN
    assert check.detail.startswith("1 error line")
    assert "lai_abcdefghijklmnopqrstuv" not in check.detail
    (logs / "install-1.log").write_text("[ OK ] fine\n", encoding="utf-8")
    assert status_of(run_doctor(app_ctx, sections=["logs"], probes=probes()), "logs") == {OK}


def test_api_front_probe(app_ctx: AppContext, fake_root: Path) -> None:
    unit = fake_root / "etc/systemd/system/local-ai-api.service"
    unit.parent.mkdir(parents=True)
    unit.write_text("[Unit]\n", encoding="utf-8")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200 if request.url.path == "/healthz" else 404)

    report = run_doctor(
        app_ctx, sections=["api"], probes=probes(transport=httpx.MockTransport(handler))
    )
    assert by(report, "api")[0].status == OK
    assert seen == ["http://127.0.0.1:8081/healthz"]
    down = httpx.MockTransport(lambda r: httpx.Response(502))
    assert status_of(run_doctor(app_ctx, sections=["api"], probes=probes(transport=down)),
                     "api") == {FAIL}  # fmt: skip


def test_monitoring_down_component_warns(app_ctx: AppContext, fake_root: Path) -> None:
    units = fake_root / "etc/systemd/system"
    units.mkdir(parents=True)
    (units / "local-ai-node-exporter.service").write_text("[Unit]\n", encoding="utf-8")
    down = httpx.MockTransport(lambda r: httpx.Response(500))
    report = run_doctor(app_ctx, sections=["monitoring"], probes=probes(transport=down))
    checks = by(report, "monitoring")
    assert [c.name for c in checks] == ["node-exporter"]
    assert checks[0].status == WARN


@pytest.mark.parametrize(("days", "expected"), [(60, OK), (10, WARN), (3, FAIL)])
def test_web_certificate_status_uses_shared_module(
    app_ctx: AppContext, fake_root: Path, days: int, expected: str
) -> None:
    (fake_root / "etc/local-ai").mkdir(parents=True)
    (fake_root / "etc/local-ai/web.yaml").write_text("tls_mode: internal\n", encoding="utf-8")
    leaf, _ = issue("localhost", le_chain()[0], days_left=days)
    calls: list[tuple[Any, ...]] = []

    def certs(ctx: AppContext, settings: WebSettings) -> Any:
        calls.append((ctx, settings))
        served = certstatus.Served(details=certstatus.parse_certificate(leaf), trusted=True)
        site = certstatus.Site("console", "Web console", settings.public_port, "localhost")
        status = certstatus.evaluate(site, settings, served, None, now=time.time())
        return certstatus.CertReport([status], time.time(), settings.tls_mode)

    report = run_doctor(app_ctx, sections=["web"], probes=probes(certs=certs))
    cert = next(c for c in by(report, "web") if c.name.startswith("certificate console"))
    assert cert.status == expected
    assert len(calls) == 1


def test_unknown_section_is_a_usage_error(app_ctx: AppContext) -> None:
    with pytest.raises(UsageError):
        run_doctor(app_ctx, sections=["nope"], probes=probes())


def _cli(app_ctx: AppContext) -> typer.Typer:
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = app_ctx

    root.add_typer(doctor_cli.app, name="doctor")
    return root


def test_cli_json_and_exit_code(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("local_ai_infra.services.doctor.DoctorProbes", probes)
    result = CliRunner().invoke(_cli(app_ctx), ["doctor", "--json", "--section", "config"])
    assert result.exit_code == int(ExitCode.DEGRADED), result.output
    out = app_ctx.console._out.getvalue()  # type: ignore[union-attr]
    payload = json.loads(out)
    assert payload["verdict"] == "DEGRADED"
    assert payload["exit_code"] == 14
    assert {c["section"] for c in payload["checks"]} == {"config"}
    result = CliRunner().invoke(_cli(app_ctx), ["doctor", "--section", "bogus"])
    assert result.exit_code == int(ExitCode.USAGE)


@pytest.mark.parametrize(("result", "status"), [("success", OK), ("exit-code", FAIL)])
def test_idle_oneshot_unit_is_ok_unless_its_last_run_failed(
    app_ctx: AppContext, fake_root: Path, runner: FakeRunner, result: str, status: str
) -> None:
    """Timer-run oneshots (updates, scans, cert checks) are 'inactive, static' between runs."""
    install_llama(fake_root)
    runner.available.add("systemctl")
    runner.script[("systemctl", "is-active")] = (3, "inactive\n", "")
    runner.script[("systemctl", "is-enabled")] = (0, "static\n", "")
    runner.script[("systemctl", "show")] = (0, f"Type=oneshot\nResult={result}\n", "")
    report = run_doctor(app_ctx, sections=["units"], probes=probes())
    assert by(report, "units")[0].status == status
