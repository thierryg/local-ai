"""Workstation ("client mode") use: guided setup, base dependencies only, no root.

* ``clients setup`` end to end through typer's CliRunner: fake API front (MockTransport),
  a fake ``aider`` on a private PATH, temporary HOME.
* The clients CLI imports no server-only or hardware module, and works when the optional
  server extras (FastAPI, Jinja2, argon2, cryptography, NVML...) are absent.
"""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from clients_fakes import MODEL, SECRET, FakeBackend
from typer.testing import CliRunner

from local_ai_infra.cli import clients_user
from local_ai_infra.cli.main import app
from local_ai_infra.clients.profile import ProfilePaths, load_profile
from local_ai_infra.clients.service import ClientService
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError

FAKE_AIDER = f"""#!/bin/sh
if [ "${{1:-}}" = "--version" ]; then echo "aider 0.86.2"; exit 0; fi
if [ "${{OPENAI_API_KEY:-}}" = "{SECRET}" ] && [ -n "${{OPENAI_API_BASE:-}}" ]; then
    echo "LOCAL-AI-OK"
else
    echo "token not injected"
fi
"""


@pytest.fixture
def workstation(
    tmp_path: Path, home: Path, fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    backend = FakeBackend()
    monkeypatch.setattr(clients_user, "TRANSPORT_OVERRIDE", backend.transport())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aider = bin_dir / "aider"
    aider.write_text(FAKE_AIDER)
    aider.chmod(0o755)
    token = tmp_path / "token"
    token.write_text(SECRET + "\n")
    token.chmod(0o600)
    env = {
        "HOME": str(home),
        "LOCAL_AI_ROOT": str(fake_root),
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "NO_COLOR": "1",
    }
    return {"env": env, "token": token, "backend": backend}


def test_setup_end_to_end(workstation: dict[str, Any], home: Path) -> None:
    env = workstation["env"]
    args = [
        "--json",
        "clients",
        "setup",
        "--server",
        "ai.example.org",
        "--token-file",
        str(workstation["token"]),
        "--client",
        "aider",
        "--yes",
    ]
    result = CliRunner().invoke(app, args, env=env)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["model"] == MODEL  # the only model of the account: chosen automatically
    assert payload["clients"] == ["aider"]
    assert payload["tests"] == {"aider": "pass"}
    assert payload["install"][0]["result"] == "already installed"
    wrapper = home / ".local/bin/aider-local"
    assert stat.S_IMODE(wrapper.stat().st_mode) == 0o700
    assert str(workstation["token"]) in wrapper.read_text()
    assert SECRET not in wrapper.read_text()
    assert SECRET not in result.output
    profile = load_profile(ProfilePaths(home))
    assert profile is not None
    assert profile.default_model == MODEL
    assert profile.server == "https://ai.example.org:8443"

    # A second run reuses the working login (no token needed) and changes nothing.
    again = CliRunner().invoke(
        app, ["--json", "clients", "setup", "--client", "aider", "--no-test"], env=env
    )
    assert again.exit_code == 0, again.output
    assert "already signed in" in again.output


def test_setup_without_client_choice_is_refused_non_interactive(
    workstation: dict[str, Any],
) -> None:
    args = ["clients", "setup", "-s", "ai.example.org", "--token-file", str(workstation["token"])]
    result = CliRunner().invoke(app, args, env=workstation["env"])
    assert result.exit_code == 2
    assert "non-interactive" in result.output


def test_model_choice(app_ctx: AppContext, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = ClientService(app_ctx, home=home, environ={})
    with pytest.raises(UsageError, match="pass --model"):
        clients_user._pick_model(app_ctx, service, None, ["a", "b"])
    with pytest.raises(UsageError, match="not allowed"):
        clients_user._pick_model(app_ctx, service, "c", ["a", "b"])
    assert clients_user._pick_model(app_ctx, service, None, ["only"]) == "only"
    app_ctx.interactive = True
    monkeypatch.setattr("sys.stdin", io.StringIO("2\n"))
    assert clients_user._pick_model(app_ctx, service, None, ["a", "b"]) == "b"


# -- client mode: base dependencies only -----------------------------------------------------
SERVER_EXTRAS = (
    "fastapi",
    "starlette",
    "uvicorn",
    "jinja2",
    "multipart",
    "python_multipart",
    "argon2",
    "cryptography",
    "segno",
    "pynvml",
    "amdsmi",
)
SERVER_MODULES = (
    "local_ai_infra.hardware",
    "local_ai_infra.runtimes",
    "local_ai_infra.services",
    "local_ai_infra.webchat",
    "local_ai_infra.webadmin",
    "local_ai_infra.monitoring",
    "local_ai_infra.models",
    "local_ai_infra.tuning",
    "local_ai_infra.firewall",
)

PROBE = textwrap.dedent(
    """
    import importlib.abc, json, sys
    BLOCKED = set(sys.argv[1].split(","))

    class Block(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name.split(".")[0] in BLOCKED:
                raise ImportError("server extra not installed: " + name)
            return None

    sys.meta_path.insert(0, Block())
    import local_ai_infra.cli.clients  # noqa: F401
    import local_ai_infra.clients.install, local_ai_infra.clients.login  # noqa: E401,F401
    print(json.dumps(sorted(m for m in sys.modules if m.startswith("local_ai_infra"))))
    """
)


def test_clients_cli_imports_no_server_module() -> None:
    proc = subprocess.run(
        [sys.executable, "-c", PROBE, ",".join(SERVER_EXTRAS)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    loaded = json.loads(proc.stdout)
    offending = [m for m in loaded if m.startswith(SERVER_MODULES)]
    assert offending == []


def test_local_ai_clients_runs_without_server_extras(tmp_path: Path) -> None:
    """The ``local-ai`` entry point (all sub-apps) still starts without the extras, so
    ``uv tool install local-ai-infra`` (base dependencies) is enough on a workstation."""
    code = PROBE.replace(
        "import local_ai_infra.cli.clients  # noqa: F401",
        "from local_ai_infra.cli.main import app\n"
        "from typer.testing import CliRunner\n"
        "r = CliRunner().invoke(app, ['clients', 'install', '--help'])\n"
        "assert r.exit_code == 0, r.output\n"
        "r = CliRunner().invoke(app, ['clients', 'login', '--help'])\n"
        "assert r.exit_code == 0, r.output",
    )
    env = {**os.environ, "HOME": str(tmp_path), "NO_COLOR": "1"}
    proc = subprocess.run(
        [sys.executable, "-c", code, ",".join(SERVER_EXTRAS)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
