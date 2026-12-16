# ruff: noqa: PLC0415 - optional subsystems and GPU bindings are imported inside their test
"""``local-ai self-test``: tests of the tool itself on the running host, without side effects.

Everything that writes happens in a temporary directory used as a relocated ``Paths`` root
(the same mechanism as ``LOCAL_AI_ROOT``); the host is only read. Each test reports PASS,
FAIL or SKIP with a detail and its duration.

=================  ================================================================
Test               What it proves
=================  ================================================================
imports            every subpackage imports (web console / API front: SKIP when the
                   optional ``web`` extra is not installed)
config             configuration, runtime version pins and the seed catalog load
transaction        create / update (backup) / mkdir, rollback restores everything, the
                   journal says ``rolled-back``; an unmanaged file is never overwritten
redaction          tokens (Bearer, hf_, sk-, lai_) never reach the console
package-manager    the distribution and its package manager are detected
runner             external commands run as argv (no shell) and return their output
http-loopback      the HTTP client reaches a loopback server and sends the token
gpu-nvidia         NVML binding loads when an NVIDIA driver is present
gpu-amd            amdsmi binding loads when an AMD GPU (/dev/kfd) is present
chat               web chat (when enabled): the chat service serves its login page on
                   loopback and ``/_auth/verify`` refuses a request without a session
=================  ================================================================

Exit code: 0 when no test failed, 1 (FAILURE) otherwise.
"""

from __future__ import annotations

import importlib
import io
import json
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from local_ai_infra.core.console import REDACTED, Console, Verbosity, redact
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, ExitCode, LocalAIError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"

SUBPACKAGES = (
    "core",
    "settings",
    "distributions",
    "hardware",
    "runtimes",
    "models",
    "monitoring",
    "tuning",
    "clients",
    "services",
    "security",
)
OPTIONAL_SUBPACKAGES = ("webadmin", "apifront")
OPTIONAL_DEPS = ("fastapi", "starlette", "argon2", "uvicorn")


class SkipTest(Exception):
    """Raised by a test that does not apply to this host."""


class TestFailure(Exception):
    """Raised by a test whose assertion does not hold."""


@dataclass(frozen=True)
class TestResult:
    name: str
    status: str
    detail: str
    seconds: float

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["seconds"] = round(self.seconds, 3)
        return data


@dataclass
class SelfTestReport:
    results: list[TestResult] = field(default_factory=list)

    @property
    def exit_code(self) -> ExitCode:
        return ExitCode.FAILURE if any(r.status == FAIL for r in self.results) else ExitCode.OK

    def to_dict(self) -> dict[str, Any]:
        counts = {s: sum(r.status == s for r in self.results) for s in (PASS, FAIL, SKIP)}
        return {
            "ok": self.exit_code is ExitCode.OK,
            "exit_code": int(self.exit_code),
            "counts": counts,
            "tests": [r.to_dict() for r in self.results],
        }


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise TestFailure(message)


# -- tests ------------------------------------------------------------------------------------


def test_imports(ctx: AppContext) -> str:
    for name in SUBPACKAGES:
        importlib.import_module(f"local_ai_infra.{name}")
    skipped = []
    for name in OPTIONAL_SUBPACKAGES:
        try:
            importlib.import_module(f"local_ai_infra.{name}")
        except ImportError as exc:
            missing = getattr(exc, "name", "") or ""
            if missing.split(".", 1)[0] in OPTIONAL_DEPS:
                skipped.append(f"{name} (optional dependency {missing} missing)")
                continue
            raise
    detail = f"{len(SUBPACKAGES) + len(OPTIONAL_SUBPACKAGES) - len(skipped)} subpackages"
    return detail + (f"; skipped: {', '.join(skipped)}" if skipped else "")


def test_config(ctx: AppContext) -> str:
    from local_ai_infra.models.catalog import load_seed
    from local_ai_infra.runtimes.versions import load_versions
    from local_ai_infra.settings import load_settings

    path = ctx.config_file or ctx.paths.config_file
    load_settings(path)
    pins = load_versions()
    seed = load_seed()
    origin = str(path) if path.exists() else "packaged defaults"
    return (
        f"settings from {origin}; llama.cpp pin {pins.llama_cpp.version}; {len(seed)} seed models"
    )


def test_transaction(ctx: AppContext) -> str:
    with tempfile.TemporaryDirectory(prefix="local-ai-selftest-") as tmp:
        paths = Paths(Path(tmp))
        console = Console(verbosity=Verbosity.QUIET, stream=io.StringIO(), out=io.StringIO())
        from local_ai_infra.core.runner import CommandRunner

        runner = CommandRunner(console)
        existing = paths.etc / "existing.conf"
        created = paths.etc / "created.conf"
        directory = paths.state / "selftest" / "dir"
        # Seed a managed file (the tool wrote it) so the update below is allowed.
        with Transaction(paths, console, runner, name="selftest-seed") as tx:
            tx.write_file(existing, b"original\n", mode=0o640)
        tx = Transaction(paths, console, runner, name="selftest")
        try:
            with tx:
                tx.write_file(existing, b"changed\n", mode=0o640)
                tx.write_file(created, b"new\n", mode=0o640)
                tx.mkdir(directory, mode=0o750)
                _expect(existing.read_bytes() == b"changed\n", "update not applied")
                backup = paths.backups / tx.op_id / existing.relative_to(paths.root)
                _expect(backup.read_bytes() == b"original\n", "no backup of the updated file")
                raise _Rollback  # noqa: TRY301 - forces the rollback under test
        except _Rollback:
            pass
        _expect(existing.read_bytes() == b"original\n", "rollback did not restore the file")
        _expect(not created.exists(), "rollback did not remove the created file")
        _expect(not directory.exists(), "rollback did not remove the created directory")
        journal = json.loads((paths.journal / f"{tx.op_id}.json").read_text(encoding="utf-8"))
        _expect(journal.get("status") == "rolled-back", f"journal status {journal.get('status')}")
        unmanaged = paths.etc / "operator.conf"
        unmanaged.write_text("operator\n", encoding="utf-8")
        try:
            with Transaction(paths, console, runner, name="selftest-conflict") as tx2:
                tx2.write_file(unmanaged, b"tool\n")
        except ConflictError:
            pass
        else:
            raise TestFailure("an unmanaged file was overwritten without --force")
        _expect(unmanaged.read_text(encoding="utf-8") == "operator\n", "unmanaged file changed")
    return "write/backup/mkdir, rollback, journal and conflict policy verified in a temp root"


class _Rollback(Exception):
    """Forces the self-test transaction to roll back."""


SECRETS = (
    "Authorization: Bearer abcdefghijklmnop0123456789",
    "hf_" + "A" * 34,
    "sk-" + "b" * 40,
    "lai_" + "c" * 32,
    "api_key=supersecretvalue",
)


def test_redaction(ctx: AppContext) -> str:
    stream, out = io.StringIO(), io.StringIO()
    console = Console(verbosity=Verbosity.DEBUG, json_mode=True, stream=stream, out=out)
    for secret in SECRETS:
        cleaned = redact(secret)
        _expect(REDACTED in cleaned, f"not redacted: {secret[:6]}...")
        console.info(f"value {secret}")
        console.debug(secret)
    console.result({"token": SECRETS[3], "header": SECRETS[0]})
    printed = stream.getvalue() + out.getvalue()
    for raw in ("abcdefghijklmnop0123456789", "A" * 34, "b" * 40, "c" * 32, "supersecretvalue"):
        _expect(raw not in printed, "a secret reached the console output")
    return f"{len(SECRETS)} token formats redacted in status lines and JSON results"


def test_package_manager(ctx: AppContext) -> str:
    from local_ai_infra.distributions import detect_distribution, package_manager_for

    if not ctx.paths.os_release.exists():
        raise SkipTest(f"{ctx.paths.os_release} not found")
    distro = detect_distribution(ctx.paths.os_release)
    try:
        manager = package_manager_for(ctx.cmd, distro)
    except LocalAIError as exc:
        raise SkipTest(f"{distro.pretty_name}: {exc.message}") from exc
    return f"{distro.pretty_name} ({distro.tier.value}): {manager.name}"


def test_runner(ctx: AppContext) -> str:
    result = ctx.cmd.run(
        [sys.executable, "-c", "print('local-ai')"], mutating=False, check=False, timeout=30
    )
    _expect(result.ok and result.stdout.strip() == "local-ai", f"exit {result.returncode}")
    return f"argv execution OK ({Path(sys.executable).name})"


def test_http_loopback(ctx: AppContext) -> str:
    from local_ai_infra.runtimes.base import http_get

    seen: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen["auth"] = self.headers.get("Authorization", "")
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, name="selftest-http", daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        token = "lai_selftest" + "x" * 16
        result = http_get(f"http://127.0.0.1:{port}/health", token=token, timeout=5.0)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    _expect(result.ok, f"GET failed: {result.status or result.detail}")
    _expect(seen.get("auth") == f"Bearer {token}", "Authorization header not sent")
    return f"GET 127.0.0.1:{port} -> 200, bearer token sent"


def _nvidia_present(ctx: AppContext) -> bool:
    return ctx.paths.host("/dev/nvidia0").exists() or ctx.cmd.which("nvidia-smi") is not None


def test_gpu_nvidia(ctx: AppContext) -> str:
    if not _nvidia_present(ctx):
        raise SkipTest("no NVIDIA driver (/dev/nvidia0, nvidia-smi)")
    try:
        pynvml: Any = importlib.import_module("pynvml")
    except ImportError as exc:
        raise TestFailure(
            "NVIDIA driver present but the pynvml binding is missing "
            "(pip install 'local-ai-infra[nvidia]')"
        ) from exc
    try:
        pynvml.nvmlInit()
        try:
            count = int(pynvml.nvmlDeviceGetCount())
            driver = pynvml.nvmlSystemGetDriverVersion()
        finally:
            pynvml.nvmlShutdown()
    except pynvml.NVMLError as exc:
        raise TestFailure(f"NVML: {exc}") from exc
    driver = driver.decode() if isinstance(driver, bytes) else str(driver)
    return f"NVML OK: {count} GPU(s), driver {driver}"


def test_gpu_amd(ctx: AppContext) -> str:
    if not ctx.paths.host("/dev/kfd").exists():
        raise SkipTest("no AMD GPU (/dev/kfd)")
    try:
        amdsmi: Any = importlib.import_module("amdsmi")
    except ImportError as exc:
        raise TestFailure("/dev/kfd present but the amdsmi binding is missing") from exc
    try:
        amdsmi.amdsmi_init()
        try:
            count = len(amdsmi.amdsmi_get_processor_handles())
        finally:
            amdsmi.amdsmi_shut_down()
    except amdsmi.AmdSmiException as exc:
        raise TestFailure(f"amdsmi: {exc}") from exc
    return f"amdsmi OK: {count} processor(s)"


def test_chat(ctx: AppContext) -> str:
    import httpx

    chat = ctx.settings.chat
    if not chat.enabled:
        raise SkipTest("web chat not enabled (chat.enabled: false)")
    host = f"[{chat.bind}]" if ":" in chat.bind else chat.bind
    base = f"http://{host}:{chat.internal_port}"
    headers = {"Host": "localhost", "Accept": "text/html"}
    try:
        with httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False) as client:
            login = client.get(f"{base}/_auth/login", headers=headers)
            gate = client.get(f"{base}/_auth/verify", headers=headers)
    except httpx.HTTPError as exc:
        raise TestFailure(
            f"{base}: {type(exc).__name__} (is local-ai-chat.service running?)"
        ) from exc
    _expect(login.status_code == 200, f"GET /_auth/login -> {login.status_code}")
    _expect("password" in login.text.lower(), "the login page has no password field")
    _expect(
        gate.status_code in (401, 302, 303),
        f"GET /_auth/verify without a session -> {gate.status_code} (must be refused)",
    )
    return f"{base}: login page served, /_auth/verify without a session -> {gate.status_code}"


TestFunc = Callable[[AppContext], str]
TESTS: dict[str, TestFunc] = {
    "imports": test_imports,
    "config": test_config,
    "transaction": test_transaction,
    "redaction": test_redaction,
    "package-manager": test_package_manager,
    "runner": test_runner,
    "http-loopback": test_http_loopback,
    "gpu-nvidia": test_gpu_nvidia,
    "gpu-amd": test_gpu_amd,
    "chat": test_chat,
}


def run_selftest(
    ctx: AppContext,
    *,
    only: Sequence[str] | None = None,
    tests: dict[str, TestFunc] | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> SelfTestReport:
    """Run the selected tests; every failure is reported, none aborts the run."""
    registry = tests if tests is not None else TESTS
    names: Iterable[str] = only or list(registry)
    unknown = sorted(set(names) - set(registry))
    if unknown:
        raise UsageError(
            f"unknown self-test(s): {', '.join(unknown)}", hint=f"tests: {', '.join(registry)}"
        )
    report = SelfTestReport()
    for name in names:
        start = clock()
        try:
            detail = registry[name](ctx)
            status = PASS
        except SkipTest as exc:
            status, detail = SKIP, str(exc)
        except TestFailure as exc:
            status, detail = FAIL, str(exc)
        except LocalAIError as exc:
            status, detail = FAIL, exc.message
        # A self-test must report every defect of the tool, including unexpected ones.
        except Exception as exc:  # noqa: BLE001 - reclassified as a FAIL of this test
            status, detail = FAIL, f"{type(exc).__name__}: {exc}"
        report.results.append(TestResult(name, status, redact(detail), clock() - start))
    return report


def render(ctx: AppContext, report: SelfTestReport) -> None:
    console = ctx.console
    console.table(
        "local-ai self-test",
        ("Test", "Result", "Seconds", "Detail"),
        [(r.name, r.status, f"{r.seconds:.2f}", r.detail) for r in report.results],
    )
    counts = report.to_dict()["counts"]
    summary = f"{counts[PASS]} passed, {counts[FAIL]} failed, {counts[SKIP]} skipped"
    if report.exit_code is ExitCode.OK:
        console.ok(f"self-test: {summary}")
    else:
        console.fail(f"self-test: {summary}", hint="re-run with --debug; report the failure")
    console.result(report.to_dict())
