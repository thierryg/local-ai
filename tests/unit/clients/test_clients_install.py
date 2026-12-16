"""`local-ai clients install/uninstall`: selection, planning, prerequisites, scripts, idempotence.

Nothing is installed and nothing leaves the machine: commands go to ``FakeRunner`` and vendor
scripts are served by an ``httpx.MockTransport``.
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.conftest import FakeRunner
from typer.testing import CliRunner

from local_ai_infra.cli import clients_user
from local_ai_infra.cli.main import app
from local_ai_infra.clients.base import InstallKind, SupportLevel
from local_ai_infra.clients.install import (
    Action,
    Installer,
    Toolchain,
    command,
    eligibility,
    plan_client,
    prerequisites,
    select_all,
)
from local_ai_infra.clients.registry import all_adapters, get_adapter
from local_ai_infra.core.console import Console
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import AbortedError, NetworkError, PermissionDeniedError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.runner import CommandResult

SCRIPT = b"#!/bin/sh\necho installing\n"


def toolchain(**overrides: Any) -> Toolchain:
    base: dict[str, Any] = {
        "system": "linux",
        "node_version": "v22.12.0",
        "npm": True,
        "npm_prefix": Path("/usr"),
        "npm_prefix_writable": False,
        "uv": True,
        "pipx": True,
        "brew": False,
        "bash": True,
        "sh": True,
        "curl": True,
        "path_dirs": ("/usr/bin",),
    }
    base.update(overrides)
    return Toolchain(**base)


@dataclass
class InstallingRunner(FakeRunner):
    """Records commands; a successful install makes the client's binary appear."""

    binaries: dict[str, str] = field(default_factory=dict)
    scripts_seen: list[bytes] = field(default_factory=list)

    def run(self, argv: Sequence[str], **kwargs: Any) -> CommandResult:
        args = [str(a) for a in argv]
        if args and args[0] in ("bash", "sh") and len(args) > 1:
            self.scripts_seen.append(Path(args[1]).read_bytes())
        result = super().run(argv, **kwargs)
        if result.ok and not result.dry_run:
            for marker, binary in self.binaries.items():
                if marker in " ".join(args):
                    self.available.add(binary)
        return result


@pytest.fixture
def runner(console: Console) -> InstallingRunner:
    return InstallingRunner(console)


@pytest.fixture
def ctx(fake_root: Path, console: Console, runner: InstallingRunner) -> AppContext:
    return AppContext(console=console, paths=Paths(fake_root), runner=runner, interactive=False)


def script_transport(body: bytes = SCRIPT, status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body)

    return httpx.MockTransport(handler)


def installer(
    ctx: AppContext, home: Path, transport: httpx.BaseTransport | None = None
) -> Installer:
    return Installer(ctx, home=home, environ={"PATH": "/usr/bin"}, transport=transport)


# -- selection --------------------------------------------------------------------------------
def test_all_selects_native_or_experimental_terminal_clis() -> None:
    chosen, skipped = select_all(all_adapters())
    names = [a.name for a in chosen]
    assert names == [
        "claude-code",
        "opencode",
        "aider",
        "codex",
        "qwen-code",
        "goose",
        "crush",
        "cline",
        "continue",
        "kilo",
    ]
    for adapter in chosen:
        assert adapter.terminal_cli
        assert adapter.support_level in (SupportLevel.NATIVE, SupportLevel.EXPERIMENTAL)
        assert adapter.install_methods
    assert "not-supported" in skipped["gemini-cli"]
    assert "not a terminal CLI" in skipped["zed"]
    assert "not a terminal CLI" in skipped["open-webui"]
    assert "not-supported" in skipped["cursor"]
    assert set(names) | set(skipped) == {a.name for a in all_adapters()}


def test_every_install_method_is_pinned_or_documented() -> None:
    for adapter in all_adapters():
        for method in adapter.install_methods:
            assert method.docs.startswith("https://"), adapter.name
            if method.kind is InstallKind.SCRIPT:
                assert method.script_url.startswith("https://"), adapter.name
            if method.kind is not InstallKind.BREW:
                assert method.version, adapter.name
                assert method.version in adapter.version_checked, adapter.name


# -- planning ---------------------------------------------------------------------------------
def test_npm_plan_uses_user_prefix_and_pin(ctx: AppContext, home: Path) -> None:
    plan = plan_client(ctx, get_adapter("codex"), toolchain(), home)
    assert plan.action is Action.INSTALL
    assert plan.argv == [
        "npm",
        "install",
        "-g",
        "--prefix",
        str(home / ".local"),
        "@openai/codex@0.177.4",
    ]
    assert "sudo" not in plan.argv
    writable = plan_client(ctx, get_adapter("codex"), toolchain(npm_prefix_writable=True), home)
    assert writable.argv == ["npm", "install", "-g", "@openai/codex@0.177.4"]


def test_node_too_old_is_reported_with_link(ctx: AppContext, home: Path) -> None:
    plan = plan_client(ctx, get_adapter("qwen-code"), toolchain(node_version="v20.11.0"), home)
    assert plan.action is Action.BLOCKED
    assert "needs >= 22" in str(plan.missing[0])
    assert "https://nodejs.org" in str(plan.missing[0])
    no_node = plan_client(ctx, get_adapter("cline"), toolchain(node_version=None, npm=False), home)
    assert [m.what for m in no_node.missing] == ["Node.js", "npm"]


def test_python_client_prefers_uv_then_pipx(ctx: AppContext, home: Path) -> None:
    adapter = get_adapter("aider")
    uv = plan_client(ctx, adapter, toolchain(), home)
    assert uv.argv == ["uv", "tool", "install", "--python", "python3.12", "aider-chat==0.86.2"]
    pipx = plan_client(ctx, adapter, toolchain(uv=False), home)
    assert pipx.argv == ["pipx", "install", "aider-chat==0.86.2"]
    none = plan_client(ctx, adapter, toolchain(uv=False, pipx=False), home)
    assert none.action is Action.BLOCKED
    assert none.missing[0].what == "uv"
    assert "pipx install" in none.reason


def test_script_plan_and_fallbacks(ctx: AppContext, home: Path) -> None:
    goose = plan_client(ctx, get_adapter("goose"), toolchain(), home)
    assert goose.argv == ["bash", "<script>"]
    assert goose.env == {"GOOSE_VERSION": "v1.63.0", "CONFIGURE": "false"}
    claude = plan_client(ctx, get_adapter("claude-code"), toolchain(), home)
    assert claude.argv == ["bash", "<script>", "2.1.347"]
    # Codex: npm first; without Node the official script is used (pinned with --release).
    codex = plan_client(ctx, get_adapter("codex"), toolchain(node_version=None, npm=False), home)
    assert codex.method is not None
    assert codex.method.kind is InstallKind.SCRIPT
    assert codex.argv == ["sh", "<script>", "--release", "0.177.4"]
    no_curl = plan_client(ctx, get_adapter("goose"), toolchain(curl=False), home)
    assert no_curl.action is Action.BLOCKED
    assert no_curl.missing[0].what == "curl"


def test_brew_only_on_macos(ctx: AppContext, home: Path) -> None:
    crush = get_adapter("crush")
    mac = plan_client(
        ctx, crush, toolchain(system="darwin", node_version=None, npm=False, brew=True), home
    )
    assert mac.argv == ["brew", "install", "charmbracelet/tap/crush"]
    assert mac.version_label.startswith("latest")
    linux = plan_client(ctx, crush, toolchain(node_version=None, npm=False, brew=True), home)
    assert linux.action is Action.BLOCKED
    windows = plan_client(ctx, crush, toolchain(system="windows"), home)
    assert windows.action is Action.SKIP


def test_installed_client_is_left_alone(
    ctx: AppContext, home: Path, runner: InstallingRunner
) -> None:
    runner.available.add("codex")
    runner.script[("codex", "--version")] = (0, "codex-cli 0.177.4\n", "")
    plan = plan_client(ctx, get_adapter("codex"), toolchain(), home)
    assert plan.action is Action.PRESENT
    outcome = installer(ctx, home).execute(plan, toolchain())
    assert (outcome.result, outcome.version) == ("already installed", "codex-cli 0.177.4")
    assert not any(c[:2] == ("npm", "install") for c in runner.calls)


def test_ineligible_clients_are_skipped_with_reason(ctx: AppContext, home: Path) -> None:
    for name in ("zed", "gemini-cli", "chatgpt", "open-webui"):
        plan = plan_client(ctx, get_adapter(name), toolchain(), home)
        assert plan.action is Action.SKIP
        assert plan.reason == eligibility(get_adapter(name))


def test_prerequisites_of_each_kind() -> None:
    tc = toolchain(uv=False, pipx=False, brew=False, bash=False, curl=False)
    kinds = {}
    for adapter in all_adapters():
        for method in adapter.install_methods:
            kinds[method.kind] = [m.what for m in prerequisites(method, tc)]
    assert kinds[InstallKind.UV_TOOL] == ["uv"]
    assert kinds[InstallKind.PIPX] == ["pipx"]
    assert kinds[InstallKind.BREW] == ["Homebrew"]
    assert "curl" in kinds[InstallKind.SCRIPT]


# -- execution --------------------------------------------------------------------------------
def test_npm_install_reports_version(ctx: AppContext, home: Path, runner: InstallingRunner) -> None:
    runner.binaries["@kilocode/cli"] = "kilo"
    runner.script[("kilo", "--version")] = (0, "7.8.40\n", "")
    tc = toolchain(npm_prefix_writable=True)
    plan = plan_client(ctx, get_adapter("kilo"), tc, home)
    outcome = installer(ctx, home).execute(plan, tc)
    assert (outcome.result, outcome.version) == ("installed", "7.8.40")
    elsewhere = toolchain(npm_prefix_writable=True, path_dirs=("/opt/bin",))
    runner.available.discard("kilo")
    again = installer(ctx, home).execute(
        plan_client(ctx, get_adapter("kilo"), elsewhere, home), elsewhere
    )
    assert again.result == "installed, not on PATH"
    assert "add /usr/bin to PATH" in again.detail
    state = json.loads((home / ".local/state/local-ai/clients/installed.json").read_text())
    assert state["kilo"]["method"] == "npm"
    assert state["kilo"]["version"] == "7.8.40"


def test_failed_install_is_reported(ctx: AppContext, home: Path, runner: InstallingRunner) -> None:
    runner.script[("npm", "install")] = (1, "", "EACCES: permission denied")
    tc = toolchain()
    outcome = installer(ctx, home).execute(plan_client(ctx, get_adapter("cline"), tc, home), tc)
    assert outcome.result == "failed"
    assert "EACCES" in outcome.detail


def test_vendor_script_needs_confirmation(
    ctx: AppContext, home: Path, runner: InstallingRunner, console_stream: io.StringIO
) -> None:
    tc = toolchain()
    plan = plan_client(ctx, get_adapter("goose"), tc, home)
    with pytest.raises(AbortedError, match="confirmation required"):
        installer(ctx, home, script_transport()).execute(plan, tc)
    assert not any(c[0] == "bash" for c in runner.calls)
    shown = console_stream.getvalue()
    assert hashlib.sha256(SCRIPT).hexdigest() in shown
    assert "download_cli.sh" in shown


def test_vendor_script_runs_after_yes_from_a_private_temp_file(
    ctx: AppContext, home: Path, runner: InstallingRunner
) -> None:
    ctx.assume_yes = True
    runner.binaries["install.sh"] = "goose"
    runner.script[("goose", "--version")] = (0, "1.63.0\n", "")
    tc = toolchain()
    outcome = installer(ctx, home, script_transport()).execute(
        plan_client(ctx, get_adapter("goose"), tc, home), tc
    )
    assert outcome.version == "1.63.0"
    assert runner.scripts_seen == [SCRIPT]
    call = next(c for c in runner.calls if c[0] == "bash")
    assert call[1].endswith("install.sh")
    assert not Path(call[1]).exists()  # the temporary copy is removed


def test_script_download_rules(ctx: AppContext, home: Path) -> None:
    inst = installer(ctx, home, script_transport(status=404))
    with pytest.raises(NetworkError, match="HTTP 404"):
        inst.download("https://example.org/install.sh")
    with pytest.raises(NetworkError, match="non-https"):
        inst.download("http://example.org/install.sh")
    big = installer(ctx, home, script_transport(body=b"x" * (3 * 2**20)))
    with pytest.raises(NetworkError, match="larger"):
        big.download("https://example.org/install.sh")


def test_dry_run_installs_nothing(ctx: AppContext, home: Path, runner: InstallingRunner) -> None:
    ctx.dry_run = True
    runner.dry_run = True
    tc = toolchain()
    for name in ("cline", "goose"):
        outcome = installer(ctx, home).execute(plan_client(ctx, get_adapter(name), tc, home), tc)
        assert outcome.result == "dry-run"
    assert not any(c[:2] == ("npm", "install") or c[0] == "bash" for c in runner.calls)


def test_root_is_refused(ctx: AppContext, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("os.geteuid", lambda: 0)
    with pytest.raises(PermissionDeniedError, match="CURRENT user"):
        installer(ctx, home).refuse_root()


def test_install_needs_no_root(
    ctx: AppContext, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    installer(ctx, home).refuse_root()  # an ordinary user: no error, no sudo anywhere
    for adapter in all_adapters():
        for method in adapter.install_methods:
            assert "sudo" not in command(method, toolchain(), home)


# -- uninstall --------------------------------------------------------------------------------
def test_uninstall_uses_the_recorded_route(
    ctx: AppContext, home: Path, runner: InstallingRunner
) -> None:
    runner.binaries["@kilocode/cli"] = "kilo"
    tc = toolchain()
    inst = installer(ctx, home)
    inst.execute(plan_client(ctx, get_adapter("kilo"), tc, home), tc)
    argv, manual = inst.uninstall_command(get_adapter("kilo"))
    assert argv == ["npm", "uninstall", "-g", "--prefix", str(home / ".local"), "@kilocode/cli"]
    assert manual == []
    argv, manual = inst.uninstall_command(get_adapter("goose"))
    assert argv is None
    assert "goose" in manual[0]


def test_uninstall_infers_the_route_from_the_binary_path(
    ctx: AppContext, home: Path, runner: InstallingRunner, tmp_path: Path
) -> None:
    tools = tmp_path / ".local/share/uv/tools/aider-chat/bin"
    tools.mkdir(parents=True)
    (tools / "aider").write_text("#!/bin/sh\n")
    link = tmp_path / "aider"
    link.symlink_to(tools / "aider")

    class Which(InstallingRunner):
        def which(self, program: str) -> str | None:
            return str(link) if program == "aider" else None

    inferred = AppContext(
        console=ctx.console, paths=ctx.paths, runner=Which(ctx.console), interactive=False
    )
    argv, _ = installer(inferred, home).uninstall_command(get_adapter("aider"))
    assert argv == ["uv", "tool", "uninstall", "aider-chat"]


# -- CLI -----------------------------------------------------------------------------------
def test_cli_install_all_dry_run_json(
    home: Path, fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clients_user, "TRANSPORT_OVERRIDE", script_transport())
    env = {
        "HOME": str(home),
        "LOCAL_AI_ROOT": str(fake_root),
        "NO_COLOR": "1",
        "PATH": "/nonexistent",
    }
    result = CliRunner().invoke(
        app, ["--json", "clients", "install", "--all", "--dry-run"], env=env
    )
    payload = json.loads(result.stdout)
    results = {r["client"]: r["result"] for r in payload["results"]}
    # No node, uv, pipx, bash or curl on this PATH: every eligible client is blocked.
    assert results["codex"] == "missing prerequisites"
    assert results["zed"] == "skipped"
    assert result.exit_code == 4


def test_cli_rejects_names_and_all(home: Path, fake_root: Path) -> None:
    env = {"HOME": str(home), "LOCAL_AI_ROOT": str(fake_root), "NO_COLOR": "1"}
    result = CliRunner().invoke(app, ["clients", "install", "aider", "--all"], env=env)
    assert result.exit_code == 2


def test_interactive_menu(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx.interactive = True
    monkeypatch.setattr("sys.stdin", io.StringIO("3 1 3\n"))
    adapters, skipped = clients_user._install_selection(ctx, None, False)
    assert [a.name for a in adapters] == ["aider", "claude-code"]
    assert skipped == {}
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    with pytest.raises(AbortedError):
        clients_user._install_selection(ctx, None, False)
