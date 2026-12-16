"""Installer: public copy of Caddy's local CA after the console checks (services.localca)."""

from __future__ import annotations

from types import SimpleNamespace

from local_ai_infra.core.errors import ExitCode
from tests.unit.services.conftest import Harness

PATH = "/etc/local-ai/public/local-ca.pem"
FP = "AA:BB:CC"


def _output(h: Harness) -> str:
    text: str = h.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    return text


def test_exported_after_the_console_and_fingerprint_in_the_summary(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.local_ca = SimpleNamespace(status="written", path=PATH, fingerprint=FP,
                                             detail="")  # fmt: skip
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK, report.warnings
    calls = harness.fakes.calls
    assert calls.index("export_for_console") > calls.index("install_web_console")
    assert f"{PATH} SHA-256 {FP}" in _output(harness)


def test_missing_ca_is_a_warning_only(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.local_ca = SimpleNamespace(status="missing", path=PATH, fingerprint=None,
                                             detail="root.crt not created yet")  # fmt: skip
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK
    assert any("local CA not exported (missing)" in w for w in report.warnings)


def test_error_is_never_fatal(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.local_ca = OSError("permission denied")
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK
    assert any("local CA not exported: permission denied" in w for w in report.warnings)


def test_not_called_without_console_or_in_dry_run(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(no_web=True)
    assert "export_for_console" not in harness.fakes.calls
    harness.runner.dry_run = True
    harness.run(ctx=harness.make_ctx(dry_run=True))
    assert "export_for_console" not in harness.fakes.calls
