"""Fixtures for firewall tests: a fake host (os-release, sshd, systemd) and a root context.

Nothing here touches the host firewall: every command goes through ``FakeRunner``. The only
real commands run by the suite are ``nft -c`` / ``iptables-restore --test`` inside a private
user + network namespace (``unshare -rn``), and only when that works unprivileged.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from tests.conftest import FakeRunner

OS_RELEASE = {
    "ubuntu": 'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n',
    "debian": 'ID=debian\nVERSION_ID="13"\nPRETTY_NAME="Debian GNU/Linux 13 (trixie)"\n',
    "rocky": 'ID=rocky\nID_LIKE="rhel centos fedora"\nVERSION_ID="9.6"\nPRETTY_NAME="Rocky 9.6"\n',
    "opensuse": 'ID=opensuse-leap\nID_LIKE="suse opensuse"\nVERSION_ID="16.0"\n'
    'PRETTY_NAME="openSUSE Leap 16.0"\n',
    "nixos": 'ID=nixos\nVERSION_ID="26.11"\nPRETTY_NAME="NixOS 26.11 (Zokor)"\n',
    "alpine": 'ID=alpine\nVERSION_ID=3.25.0\nPRETTY_NAME="Alpine Linux v3.25"\n',
    "arch": 'ID=arch\nPRETTY_NAME="Arch Linux"\n',
}


class Host:
    """Write files under the fake root and script the runner."""

    def __init__(self, root: Path, runner: FakeRunner) -> None:
        self.root = root
        self.runner = runner

    def write(self, absolute: str, content: str) -> Host:
        path = self.root / absolute.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return self

    def distro(self, name: str) -> Host:
        return self.write("/etc/os-release", OS_RELEASE[name])

    def tools(self, *names: str) -> Host:
        self.runner.available.update(names)
        return self

    def script(self, *argv: str, rc: int = 0, out: str = "", err: str = "") -> Host:
        self.runner.script[tuple(argv)] = (rc, out, err)
        return self

    def active(self, *units: str) -> Host:
        for unit in units:
            self.script("systemctl", "is-active", unit, out="active\n")
        return self

    def ssh_session(self, value: str) -> Host:
        self.runner.base_env = {**self.runner.base_env, "SSH_CONNECTION": value}
        return self


@pytest.fixture
def root_ctx(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> AppContext:
    """A context that believes it runs as root (still relocated under the fake root)."""
    monkeypatch.setattr(AppContext, "is_root", lambda self: True)
    app_ctx.assume_yes = True
    return app_ctx


@pytest.fixture
def host(fake_root: Path, fake_runner: FakeRunner) -> Host:
    fake_runner.base_env = {"PATH": "/usr/bin"}
    h = Host(fake_root, fake_runner)
    (fake_root / "run/systemd/system").mkdir(parents=True)
    h.distro("ubuntu").tools("systemctl", "ss")
    h.write("/etc/ssh/sshd_config", "Port 22\n")
    return h


def _netns_works(argv: list[str]) -> bool:
    if shutil.which("unshare") is None or shutil.which(argv[0]) is None:
        return False
    try:
        proc = subprocess.run(
            ["unshare", "--user", "--map-root-user", "--net", *argv],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


@pytest.fixture(scope="session")
def netns_check() -> Callable[[list[str]], bool]:
    """Probe whether a tool runs unprivileged in a private user+net namespace."""
    cache: dict[str, bool] = {}

    def works(argv: list[str]) -> bool:
        key = argv[0]
        if key not in cache:
            cache[key] = _netns_works(argv)
        return cache[key]

    return works


def run_in_netns(argv: list[str], stdin_file: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["unshare", "--user", "--map-root-user", "--net", *argv, str(stdin_file)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
