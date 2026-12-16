"""Fixtures of the updates tests: a fake root with a chosen distribution."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from tests.conftest import FakeRunner

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "updates"

OS_RELEASE = {
    "debian13": (
        "ID=debian\n"
        'VERSION_ID="13"\n'
        "VERSION_CODENAME=trixie\n"
        'PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\n'
    ),
    "ubuntu2404": (
        'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04.3 LTS"\n'
    ),
    "rocky9": (
        'ID="rocky"\n'
        'ID_LIKE="rhel centos fedora"\n'
        'VERSION_ID="9.6"\n'
        'PRETTY_NAME="Rocky Linux 9.6"\n'
    ),
    "rhel10": (
        'ID="rhel"\n'
        'ID_LIKE="fedora"\n'
        'VERSION_ID="10.1"\n'
        'PRETTY_NAME="Red Hat Enterprise Linux 10.1"\n'
    ),
    "fedora44": ('ID=fedora\nVERSION_ID=44\nPRETTY_NAME="Fedora Linux 44"\n'),
    "leap16": (
        'ID="opensuse-leap"\n'
        'ID_LIKE="suse opensuse"\n'
        'VERSION_ID="16.0"\n'
        'PRETTY_NAME="openSUSE Leap 16.0"\n'
    ),
    "tumbleweed": (
        'ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\nPRETTY_NAME="openSUSE Tumbleweed"\n'
    ),
    "arch": ('ID=arch\nPRETTY_NAME="Arch Linux"\n'),
    "alpine": ('ID=alpine\nVERSION_ID=3.22.1\nPRETTY_NAME="Alpine Linux v3.22"\n'),
}

TOOLS = {
    "debian13": {"unattended-upgrade", "systemctl", "apt-get", "dpkg"},
    "ubuntu2404": {"unattended-upgrade", "systemctl", "apt-get", "dpkg"},
    "rocky9": {"dnf-automatic", "systemctl", "dnf", "rpm"},
    "rhel10": {"dnf-automatic", "systemctl", "dnf", "rpm"},
    "fedora44": {"dnf5", "dnf", "systemctl", "rpm"},
    "leap16": {"zypper", "systemctl", "rpm"},
    "tumbleweed": {"zypper", "systemctl", "rpm"},
    "arch": {"checkupdates", "systemctl", "pacman"},
    "alpine": {"apk"},
}


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def distro(app_ctx: AppContext, fake_runner: FakeRunner) -> Callable[[str], AppContext]:
    """``distro("debian13")`` writes os-release and the available tools, returns the ctx."""

    def make(name: str) -> AppContext:
        etc = app_ctx.paths.host("/etc")
        etc.mkdir(parents=True, exist_ok=True)
        (etc / "os-release").write_text(OS_RELEASE[name], encoding="utf-8")
        fake_runner.available = set(TOOLS[name])
        if name == "fedora44":
            vendor = app_ctx.paths.host("/usr/share/dnf5/dnf5-plugins/automatic.conf")
            vendor.parent.mkdir(parents=True, exist_ok=True)
            vendor.write_text("[commands]\n", encoding="utf-8")
        return app_ctx

    return make
