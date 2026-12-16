"""``local-ai self-test``: every test runs without side effects; failures set exit 1."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import selftest as selftest_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, UsageError
from local_ai_infra.core.runner import CommandResult
from local_ai_infra.services import selftest
from local_ai_infra.services.selftest import FAIL, PASS, SKIP, run_selftest
from tests.conftest import FakeRunner

UBUNTU = 'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04.3 LTS"\n'


class ExecRunner(FakeRunner):
    """FakeRunner that really executes the interpreter (runner test), nothing else."""

    def run(self, argv, **kwargs):  # type: ignore[no-untyped-def]
        if list(argv)[:1] == [sys.executable]:
            proc = subprocess.run(list(argv), capture_output=True, text=True, check=False)
            return CommandResult(tuple(argv), proc.returncode, proc.stdout, proc.stderr)
        return super().run(argv, **kwargs)


@pytest.fixture
def ctx(app_ctx: AppContext, fake_root: Path) -> AppContext:
    (fake_root / "etc").mkdir()
    (fake_root / "etc/os-release").write_text(UBUNTU, encoding="utf-8")
    app_ctx.runner = ExecRunner(app_ctx.console)
    return app_ctx


def statuses(ctx: AppContext) -> dict[str, str]:
    return {r.name: r.status for r in run_selftest(ctx).results}


def test_all_tests_pass_or_skip_without_side_effects(ctx: AppContext, fake_root: Path) -> None:
    before = sorted(p.relative_to(fake_root) for p in fake_root.rglob("*"))
    report = run_selftest(ctx)
    result = {r.name: r for r in report.results}
    assert set(result) == set(selftest.TESTS)
    for name in ("imports", "config", "transaction", "redaction", "package-manager", "runner",
                 "http-loopback"):  # fmt: skip
        assert result[name].status == PASS, (name, result[name].detail)
    assert "apt" in result["package-manager"].detail
    # no /dev/nvidia0, no nvidia-smi, no /dev/kfd under the fake root
    assert result["gpu-nvidia"].status == SKIP
    assert result["gpu-amd"].status == SKIP
    assert report.exit_code is ExitCode.OK
    after = sorted(p.relative_to(fake_root) for p in fake_root.rglob("*"))
    assert before == after  # the transaction cycle ran in a separate temporary root


def test_package_manager_skips_without_os_release(app_ctx: AppContext) -> None:
    report = run_selftest(app_ctx, only=["package-manager"])
    assert report.results[0].status == SKIP


def test_forced_failure_sets_exit_one(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_ctx: AppContext) -> str:
        raise RuntimeError("simulated defect")

    monkeypatch.setitem(selftest.TESTS, "redaction", broken)
    report = run_selftest(ctx, only=["redaction", "config"])
    assert [r.status for r in report.results] == [FAIL, PASS]
    assert "simulated defect" in report.results[0].detail
    assert report.exit_code is ExitCode.FAILURE
    assert report.to_dict()["counts"] == {PASS: 1, FAIL: 1, SKIP: 0}


def test_nvidia_driver_without_binding_fails(
    ctx: AppContext, fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (fake_root / "dev").mkdir()
    (fake_root / "dev/nvidia0").touch()
    monkeypatch.setitem(sys.modules, "pynvml", None)  # import raises ImportError
    report = run_selftest(ctx, only=["gpu-nvidia"])
    assert report.results[0].status == FAIL
    assert "pynvml" in report.results[0].detail


def test_unknown_test_is_a_usage_error(ctx: AppContext) -> None:
    with pytest.raises(UsageError):
        run_selftest(ctx, only=["nope"])


def test_cli_json_and_exit_codes(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    root = typer.Typer()

    @root.callback()
    def main(c: typer.Context) -> None:
        c.obj = ctx

    root.add_typer(selftest_cli.app, name="self-test")
    result = CliRunner().invoke(root, ["self-test", "--json", "--only", "redaction"])
    assert result.exit_code == 0, result.output
    payload = json.loads(ctx.console._out.getvalue())  # type: ignore[union-attr]
    assert payload["tests"][0]["status"] == PASS

    def broken(_ctx: AppContext) -> str:
        raise selftest.TestFailure("bad")

    monkeypatch.setitem(selftest.TESTS, "redaction", broken)
    result = CliRunner().invoke(root, ["self-test", "--only", "redaction"])
    assert result.exit_code == int(ExitCode.FAILURE)


# -- web chat ----------------------------------------------------------------------------------


def _chat_server(verify_status: int, login_body: bytes) -> Any:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path.startswith("/_auth/login"):
                status, body = 200, login_body
            elif self.path.startswith("/_auth/verify"):
                status, body = verify_status, b""
            else:
                status, body = 404, b""
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _chat_config(fake_root: Path, port: int) -> None:
    config = fake_root / "etc/local-ai/config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"chat:\n  enabled: true\n  internal_port: {port}\n")


def test_chat_skipped_when_disabled(ctx: AppContext) -> None:
    assert run_selftest(ctx, only=["chat"]).results[0].status == SKIP


@pytest.mark.parametrize(
    ("verify_status", "body", "expected"),
    [
        (401, b'<input type="password" name="password">', PASS),
        (302, b'<input type="password" name="password">', PASS),
        (200, b'<input type="password" name="password">', FAIL),  # gate open: a defect
        (401, b"<p>maintenance</p>", FAIL),
    ],
)
def test_chat_login_page_and_gate(
    ctx: AppContext, fake_root: Path, verify_status: int, body: bytes, expected: str
) -> None:
    server = _chat_server(verify_status, body)
    try:
        _chat_config(fake_root, server.server_address[1])
        result = run_selftest(ctx, only=["chat"]).results[0]
    finally:
        server.shutdown()
        server.server_close()
    assert result.status == expected, result.detail


def test_chat_service_down_fails(ctx: AppContext, fake_root: Path) -> None:
    server = _chat_server(401, b"")
    port = server.server_address[1]
    server.server_close()  # nothing listens any more
    _chat_config(fake_root, port)
    result = run_selftest(ctx, only=["chat"]).results[0]
    assert result.status == FAIL
    assert "local-ai-chat.service" in result.detail
