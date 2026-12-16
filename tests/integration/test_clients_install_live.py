"""`local-ai clients login/install/configure/uninstall` for real, in a disposable container.

Run with ``pytest -m integration tests/integration/test_clients_install_live.py``. Needs
Docker or Podman, the ``debian:13`` image (pulled when absent, removed afterwards only then)
and Internet access from the container (Debian mirrors, PyPI, npm registry).

Inside the container, as an **unprivileged** user ``dev`` (never root):

1. ``local-ai-infra`` is installed from the wheel of this checkout into a virtual
   environment, with its base dependencies only (no server extras);
2. a fake API front (Python standard library, plain http on loopback) answers
   ``GET /v1/models`` for one token;
3. ``local-ai clients login`` (token on stdin) stores ``~/.config/local-ai``;
4. ``local-ai clients install codex cline --yes``: real npm installs, pinned versions, into
   ``~/.local`` because the system npm prefix is not writable; a second run reports
   ``already installed``;
5. ``local-ai clients configure codex`` writes ``~/.codex/config.toml`` and the
   ``codex-local`` wrapper, which runs the real binary (``--version``);
6. ``local-ai clients uninstall cline`` removes it with npm.

Not covered here: a smoke test of a real client against a fake model (Codex needs the full
Responses streaming protocol). Hygiene: the container is named ``localai-clients-test-*`` and
removed in a ``finally``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

PREFIX = "localai-clients-test-"
IMAGE = "debian:13"
REPO = Path(__file__).resolve().parents[2]
TOKEN = "lai_integration-test-token-0123456789"  # noqa: S105 - fake value

FAKE_API = textwrap.dedent(
    f"""
    import json
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Authorization") != "Bearer {TOKEN}":
                self.send_response(401); self.end_headers(); return
            body = json.dumps({{"object": "list", "data": [{{"id": "fake-model"}}]}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    HTTPServer(("127.0.0.1", 18080), Handler).serve_forever()
    """
)

SCRIPT = textwrap.dedent(
    f"""
    set -eux
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq python3 python3-venv nodejs npm curl ca-certificates >/dev/null
    useradd -m dev
    install -o dev -m 0644 /work/fake_api.py /home/dev/fake_api.py
    su - dev -c 'python3 /home/dev/fake_api.py >/dev/null 2>&1 &'
    su - dev -s /bin/bash -c '
      set -eux
      python3 -m venv ~/la
      ~/la/bin/pip install -q /work/*.whl
      export PATH=$HOME/la/bin:$HOME/.local/bin:$PATH NO_COLOR=1
      sleep 1
      echo {TOKEN} | local-ai --json clients login --server http://127.0.0.1:18080 \\
          --token-stdin > ~/login.json
      local-ai --json clients install codex cline --yes > ~/install1.json || true
      local-ai --json clients install codex cline --yes > ~/install2.json || true
      local-ai --json --yes clients configure codex --model fake-model > ~/configure.json
      ~/.local/bin/codex-local --version > ~/wrapper.txt
      local-ai --json clients uninstall cline --yes > ~/uninstall.json
      stat -c %a ~/.config/local-ai ~/.config/local-ai/token > ~/modes.txt
      ~/la/bin/python /work/check_extras.py > ~/extras.txt
      cd ~ && tar cf /out/results.tar login.json install1.json install2.json \\
          configure.json wrapper.txt uninstall.json modes.txt extras.txt .codex/config.toml
    '
    """  # noqa: S608 - a shell script, not SQL
)


def _engine() -> str | None:
    for name in ("podman", "docker"):
        path = shutil.which(name)
        if (
            path
            and subprocess.run([path, "info"], capture_output=True, check=False).returncode == 0
        ):
            return path
    return None


def test_install_and_configure_real_clients(tmp_path: Path) -> None:
    engine = _engine()
    if engine is None:
        pytest.skip("no usable container engine (podman or docker)")
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build the wheel of this checkout")
    work = tmp_path / "work"
    out = tmp_path / "out"
    work.mkdir()
    out.mkdir()
    out.chmod(0o777)
    subprocess.run([uv, "build", "--wheel", "--out-dir", str(work), str(REPO)], check=True)
    (work / "fake_api.py").write_text(FAKE_API)
    (work / "check_extras.py").write_text(
        "import importlib.util as u\n"
        "print([m for m in ('fastapi', 'jinja2', 'argon2', 'cryptography') if u.find_spec(m)])\n"
    )
    pulled = (
        subprocess.run(
            [engine, "image", "inspect", IMAGE], capture_output=True, check=False
        ).returncode
        != 0
    )
    name = PREFIX + uuid.uuid4().hex[:8]
    try:
        proc = subprocess.run(
            [
                engine,
                "run",
                "--rm",
                "--name",
                name,
                "--network",
                "host",
                "-v",
                f"{work}:/work:ro",
                "-v",
                f"{out}:/out",
                IMAGE,
                "bash",
                "-c",
                SCRIPT,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=3600,
        )
        assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-5000:]
    finally:
        subprocess.run([engine, "rm", "-f", name], capture_output=True, check=False)
        if pulled:
            subprocess.run([engine, "rmi", IMAGE], capture_output=True, check=False)
    subprocess.run(["tar", "xf", str(out / "results.tar"), "-C", str(out)], check=True)

    login = json.loads((out / "login.json").read_text())
    assert login["models"] == ["fake-model"]
    first = {r["client"]: r for r in json.loads((out / "install1.json").read_text())["results"]}
    assert first["codex"]["result"] in ("installed", "installed, not on PATH")
    assert "0.177.4" in first["codex"]["version"]
    assert first["cline"]["result"] in ("installed", "installed, not on PATH")
    second = {r["client"]: r for r in json.loads((out / "install2.json").read_text())["results"]}
    assert second["codex"]["result"] == "already installed"
    assert 'wire_api = "responses"' in (out / ".codex/config.toml").read_text()
    assert "0.177.4" in (out / "wrapper.txt").read_text()
    assert json.loads((out / "uninstall.json").read_text())["command"][:3] == [
        "npm",
        "uninstall",
        "-g",
    ]
    assert (out / "modes.txt").read_text().split() == ["700", "600"]
    assert (out / "extras.txt").read_text().strip() == "[]"
