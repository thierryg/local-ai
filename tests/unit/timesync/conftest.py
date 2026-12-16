"""Fake hosts for the time tests: os-release, tools, systemd units and tool outputs.

Nothing here touches the real clock or time zone: every command goes to FakeRunner and every
file lives under the fake root (LOCAL_AI_ROOT).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.timesync import display
from tests.conftest import FIXTURES, FakeRunner

TIME_FIXTURES = FIXTURES / "time"


def fixture(name: str) -> str:
    return (TIME_FIXTURES / name).read_text(encoding="utf-8")


class Host:
    def __init__(self, root: Path, runner: FakeRunner) -> None:
        self.root = root
        self.runner = runner

    def write(self, absolute: str, content: str) -> Host:
        path = self.root / absolute.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return self

    def link(self, absolute: str, target: str) -> Host:
        path = self.root / absolute.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        return self

    def path(self, absolute: str) -> Path:
        return self.root / absolute.lstrip("/")

    def distro(self, name: str) -> Host:
        return self.write("/etc/os-release", (FIXTURES / "os-release" / name).read_text())

    def tools(self, *names: str) -> Host:
        self.runner.available |= set(names)
        return self

    def script(self, *argv: str, rc: int = 0, out: str = "", err: str = "") -> Host:
        self.runner.script[tuple(argv)] = (rc, out, err)
        return self

    def unit(self, unit: str, *, active: bool = False, enabled: bool = False) -> Host:
        out = (
            f"Id={unit}\nLoadState=loaded\nActiveState={'active' if active else 'inactive'}\n"
            f"UnitFileState={'enabled' if enabled else 'disabled'}\n"
        )
        return self.script("systemctl", "show", unit, out=out)

    def timedatectl(self, name: str) -> Host:
        return self.script("timedatectl", "show", out=fixture(name))

    def zoneinfo(self, *zones: str) -> Host:
        for zone in zones:
            self.write(f"/usr/share/zoneinfo/{zone}", "TZif2 fake\n")
        return self

    def mutating(self) -> list[tuple[str, ...]]:
        """Calls other than the read-only probes."""
        probes = (
            ("systemctl", "show"),
            ("timedatectl", "show"),
            ("timedatectl", "timesync-status"),
            ("chronyc", "-n"),
            ("ntpq", "-pn"),
            ("rpm", "-q"),
            ("dpkg-query",),
            ("pacman", "-Q"),
        )
        return [c for c in self.runner.calls if not any(c[: len(p)] == p for p in probes)]


@pytest.fixture(autouse=True)
def _clear_display_caches() -> None:
    display.clear_caches()


@pytest.fixture
def host(fake_root: Path, fake_runner: FakeRunner) -> Host:
    return Host(fake_root, fake_runner)


def debian_timesyncd(host: Host) -> Host:
    """Ubuntu 24.04, systemd-timesyncd active and synchronized, Europe/Paris."""
    return (
        host.distro("ubuntu-24.04")
        .tools("systemctl", "timedatectl")
        .timedatectl("timedatectl-show-synced.txt")
        .script("timedatectl", "timesync-status", out=fixture("timesync-status-synced.txt"))
        .unit("systemd-timesyncd.service", active=True, enabled=True)
    )


def el_chrony(host: Host, *, active: bool = True) -> Host:
    """Rocky 9, chronyd active, distribution chrony.conf (no confdir/include)."""
    return (
        host.distro("rocky-9")
        .tools("systemctl", "timedatectl", "chronyc", "chronyd")
        .timedatectl("timedatectl-show-synced.txt")
        .unit("chronyd.service", active=active, enabled=active)
        .script("chronyc", "-n", "tracking", out=fixture("chronyc-tracking-synced.txt"))
        .script("chronyc", "-n", "sources", out=fixture("chronyc-sources-synced.txt"))
        .write("/etc/chrony.conf", fixture("chrony-el.conf"))
    )


@pytest.fixture
def ctx(app_ctx: AppContext) -> AppContext:
    app_ctx.assume_yes = True
    return app_ctx
