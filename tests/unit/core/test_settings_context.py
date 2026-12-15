from __future__ import annotations

import io
from pathlib import Path

import pytest

from local_ai_infra.core.console import Console
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import AbortedError, ConfigError, PermissionDeniedError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.runner import CommandRunner
from local_ai_infra.settings import load_settings


def test_defaults_are_secure() -> None:
    s = load_settings(None, environ={})
    assert s.server.bind_address == "127.0.0.1"
    assert s.server.is_loopback()
    assert s.security.require_token
    assert s.security.allow_pickle == ()
    assert s.runtimes.llama_cpp.port == 9931


def test_operator_file_and_env_precedence(tmp_path: Path) -> None:
    cfg = tmp_path / "c.yaml"
    cfg.write_text("server:\n  api_port: 9000\nruntimes:\n  vllm:\n    enabled: true\n")
    s = load_settings(cfg, environ={"LOCAL_AI__SERVER__API_PORT": "9100"})
    assert s.server.api_port == 9100
    assert s.runtimes.vllm.enabled


@pytest.mark.parametrize(
    "text",
    [
        "server:\n  bogus: 1\n",
        "server:\n  api_port: 70000\n",
        "server:\n  bind_address: not-an-ip\n",
        "- a list\n",
        "server: [unclosed\n",
    ],
)
def test_invalid_configuration(tmp_path: Path, text: str) -> None:
    cfg = tmp_path / "c.yaml"
    cfg.write_text(text)
    with pytest.raises(ConfigError):
        load_settings(cfg, environ={})


def test_paths_relocation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_AI_ROOT", str(tmp_path))
    p = Paths.from_env()
    assert p.etc == tmp_path / "etc/local-ai"
    assert p.models == tmp_path / "var/lib/local-ai/models"
    assert p.host("/proc/meminfo") == tmp_path / "proc/meminfo"


def _ctx(**kw: object) -> AppContext:
    console = Console(stream=io.StringIO())
    return AppContext(console=console, runner=CommandRunner(console), **kw)  # type: ignore[arg-type]


def test_confirm_non_interactive_without_yes_aborts() -> None:
    with pytest.raises(AbortedError):
        _ctx(interactive=False).confirm("proceed?")


def test_confirm_yes_and_dry_run() -> None:
    _ctx(interactive=False, assume_yes=True).confirm("proceed?", critical=True)
    _ctx(interactive=False, dry_run=True).confirm("proceed?")


def test_require_root(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(paths=Paths(Path("/")))
    monkeypatch.setattr(ctx, "is_root", lambda: False)
    with pytest.raises(PermissionDeniedError):
        ctx.require_root("install")
    ctx.dry_run = True
    ctx.require_root("install")


def test_operation_log_created(app_ctx: AppContext, fake_root: Path) -> None:
    path = app_ctx.start_operation_log("install")
    assert path is not None
    assert Path(path).parent == fake_root / "var/log/local-ai"
    app_ctx.console.ok("hello")
    app_ctx.console.detach_log()
    assert "[ OK ] hello" in Path(path).read_text()
