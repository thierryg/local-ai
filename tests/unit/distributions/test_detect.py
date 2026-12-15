from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_infra.core.errors import UnsupportedError
from local_ai_infra.distributions import (
    Family,
    Tier,
    detect_distribution,
    package_manager_for,
)
from local_ai_infra.distributions.os_release import parse_os_release
from local_ai_infra.distributions.packages import Apt, Dnf, Pacman, Zypper
from tests.conftest import FIXTURES, FakeRunner

OS = FIXTURES / "os-release"


@pytest.mark.parametrize(
    ("fixture", "family", "tier", "major"),
    [
        ("ubuntu-24.04", Family.DEBIAN, Tier.TIER1, "24.04"),
        ("debian-13", Family.DEBIAN, Tier.TIER1, "13"),
        ("rocky-9", Family.REDHAT, Tier.TIER1, "9"),
        ("leap-16", Family.SUSE, Tier.TIER2, "16"),
        ("mint-22", Family.DEBIAN, Tier.TIER2, "22"),
        ("arch", Family.ARCH, Tier.TIER2, ""),
        ("alpine", Family.ALPINE, Tier.TIER3, "3"),
        ("nixos", Family.NIXOS, Tier.TIER3, "26"),
        ("debian-11", Family.DEBIAN, Tier.UNSUPPORTED, "11"),
        ("unknown-rhel-like", Family.REDHAT, Tier.UNSUPPORTED, "1"),
    ],
)
def test_classification(fixture: str, family: Family, tier: Tier, major: str) -> None:
    distro = detect_distribution(OS / fixture)
    assert distro.family is family
    assert distro.tier is tier
    assert distro.major == major


def test_parse_handles_quotes_comments_and_garbage() -> None:
    data = parse_os_release('# c\nNAME="A \\"B\\""\nBAD LINE\nX=\'y z\'\n$(rm)=1\nEMPTY=\n')
    assert data == {"NAME": 'A "B"', "X": "y z", "EMPTY": ""}


def test_missing_os_release(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedError):
        detect_distribution(tmp_path / "nope")


def test_installable_policy() -> None:
    detect_distribution(OS / "rocky-9").require_installable()
    alpine = detect_distribution(OS / "alpine")
    with pytest.raises(UnsupportedError):
        alpine.require_installable()
    alpine.require_installable(allow_unsupported=True)
    with pytest.raises(UnsupportedError):
        detect_distribution(OS / "debian-11").require_installable(allow_unsupported=True)


@pytest.mark.parametrize(
    ("fixture", "cls"),
    [("ubuntu-24.04", Apt), ("rocky-9", Dnf), ("leap-16", Zypper), ("arch", Pacman)],
)
def test_factory(fake_runner: FakeRunner, fixture: str, cls: type) -> None:
    assert isinstance(package_manager_for(fake_runner, detect_distribution(OS / fixture)), cls)


def test_factory_refuses_nixos(fake_runner: FakeRunner) -> None:
    with pytest.raises(UnsupportedError):
        package_manager_for(fake_runner, detect_distribution(OS / "nixos"))


def test_apt_installs_only_missing(fake_runner: FakeRunner) -> None:
    fake_runner.script[("dpkg-query", "-W", "-f=${Status}", "curl")] = (
        0,
        "install ok installed",
        "",
    )
    fake_runner.script[("dpkg-query",)] = (1, "", "not installed")
    pm = package_manager_for(fake_runner, detect_distribution(OS / "ubuntu-24.04"))
    installed = pm.install(["curl", "pciutils"])
    assert installed == ["pciutils"]
    assert fake_runner.calls[-1][-2:] == ("--no-install-recommends", "pciutils")
    assert all(c[0] != "sh" for c in fake_runner.calls)


def test_pacman_never_partial_upgrade(fake_runner: FakeRunner) -> None:
    fake_runner.script[("pacman", "-Q")] = (1, "", "")
    pm = package_manager_for(fake_runner, detect_distribution(OS / "arch"))
    pm.install(["curl"])
    assert fake_runner.calls[-1][:2] == ("pacman", "-Syu")


def test_unknown_logical_package_is_an_error(fake_runner: FakeRunner) -> None:
    pm = package_manager_for(fake_runner, detect_distribution(OS / "rocky-9"))
    with pytest.raises(UnsupportedError, match="no package mapping"):
        pm.resolve(["does-not-exist"])
