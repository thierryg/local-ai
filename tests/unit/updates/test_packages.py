"""Pending-list and changelog parsers (fixtures captured from real distributions)."""

from __future__ import annotations

from collections.abc import Callable

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.updates import UpdatesSettings
from local_ai_infra.updates import packages
from local_ai_infra.updates.backends import backend_for
from local_ai_infra.updates.packages import PendingPackage
from tests.conftest import FakeRunner
from tests.unit.updates.conftest import fixture

Make = Callable[[str], AppContext]


def test_apt_upgradable() -> None:
    pkgs = packages.parse_apt_upgradable(fixture("apt-list-upgradable.txt"))
    assert len(pkgs) == 7
    libc = next(p for p in pkgs if p.name == "libc6")
    assert (libc.installed, libc.candidate, libc.arch) == (
        "2.41-12+deb13u5",
        "2.41-12+deb13u6",
        "amd64",
    )
    assert libc.security is True
    assert libc.repository == "stable-security"
    login = next(p for p in pkgs if p.name == "login.defs")
    assert login.installed == "1:4.17.4-2"


def test_dnf4_lists() -> None:
    pkgs = packages.parse_dnf_check_update(fixture("dnf4-check-update.txt"))
    names = [p.name for p in pkgs]
    assert "curl-minimal" in names
    assert "openssl" in names
    openssl = next(p for p in pkgs if p.name == "openssl")
    assert openssl.candidate == "1:3.5.10-1.el9_9"
    assert openssl.arch == "x86_64"
    advisories = packages.parse_dnf_updateinfo(fixture("dnf4-updateinfo.txt"))
    assert advisories["glibc"] == ["RLSA-2026:110819"]
    assert advisories["openssl"] == ["RLSA-2026:111466"]


def test_dnf5_lists() -> None:
    pkgs = packages.parse_dnf_check_update(fixture("dnf5-check-update.txt"))
    assert pkgs[0].name == "audit-libs"
    assert "Upgrades" not in [p.name for p in pkgs]
    advisories = packages.parse_dnf_updateinfo(fixture("dnf5-updateinfo.txt"))
    assert advisories["curl"] == ["FEDORA-2026-3ba6e77d46"]
    assert advisories["pcre2-syntax"] == ["FEDORA-2026-450395b11f"]
    assert "Name" not in advisories


def test_zypper_lists() -> None:
    pkgs = packages.parse_zypper_list_updates(fixture("zypper-list-updates.txt"))
    assert [p.name for p in pkgs] == ["patterns-base-fips", "patterns-base-minimal_base"]
    assert pkgs[0].installed == "20241218-lp160.5.1"
    assert pkgs[0].security is None
    patches = packages.parse_zypper_patches(fixture("zypper-list-patches.txt"))
    assert patches[0]["name"] == "openSUSE-Leap-16.0-500"
    assert patches[0]["category"] == "recommended"


def test_checkupdates() -> None:
    pkgs = packages.parse_checkupdates(
        "linux 6.17.1.arch1-1 -> 6.17.2.arch1-1\nvim 9.1-1 -> 9.1-2\n"
    )
    assert pkgs[0].name == "linux"
    assert pkgs[0].installed == "6.17.1.arch1-1"


def test_advisory_urls() -> None:
    assert (
        packages.advisory_url("RLSA-2026:100686")
        == "https://errata.rockylinux.org/RLSA-2026:100686"
    )
    assert (
        packages.advisory_url("RHSA-2026:1234") == "https://access.redhat.com/errata/RHSA-2026:1234"
    )
    assert packages.advisory_url(
        "FEDORA-2026-3ba6e77d46",
    ).endswith("/updates/FEDORA-2026-3ba6e77d46")
    assert packages.advisory_url("USN-7000-1") == "https://ubuntu.com/security/notices/USN-7000-1"
    assert packages.advisory_url("openSUSE-Leap-16.0-500") is None
    assert packages.advisory_url("javascript:alert(1)") is None


def test_debian_changelog_filter() -> None:
    text = fixture("debian-changelog-libc6.txt")
    kept = packages.filter_debian_changelog(text, "2.41-12+deb13u4")
    assert "deb13u5" in kept
    assert "(2.41-12+deb13u4)" not in kept
    assert packages.filter_debian_changelog(text, "") == text


def test_list_pending_dnf_marks_holds_and_security(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("rocky9")
    out = fixture("dnf4-check-update.txt") + "kmod-nvidia-open.x86_64   580.1-1   cuda\n"
    fake_runner.script[("dnf", "-q", "check-update")] = (100, out, "")
    fake_runner.script[("dnf", "-q", "updateinfo")] = (0, fixture("dnf4-updateinfo.txt"), "")
    fake_runner.script[("rpm",)] = (0, "glibc.x86_64\t2.34-200.el9\n", "")
    result = packages.list_pending(backend_for(ctx), UpdatesSettings())
    by = {p.name: p for p in result.packages}
    assert by["glibc"].security
    assert by["glibc"].installed == "2.34-200.el9"
    assert by["glibc"].reboot_hint
    assert by["gnupg2"].security is False
    assert by["kmod-nvidia-open"].held
    assert "GPU stack" in by["kmod-nvidia-open"].hold_reason
    data = result.to_dict()
    assert data["held"] == 1
    assert data["security"] >= 7
    assert any(
        link["url"].startswith("https://errata.rockylinux.org/")
        for link in data["packages"][3]["advisory_links"]
    )


def test_list_pending_apt_error(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("apt", "list", "--upgradable")] = (100, "", "E: boom")
    assert packages.list_pending(backend_for(ctx), UpdatesSettings()).error == "E: boom"


def test_list_pending_detect_only(distro: Make) -> None:
    assert packages.list_pending(backend_for(distro("alpine")), UpdatesSettings()).error


def test_changelog_dnf(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("rocky9")
    fake_runner.script[("dnf", "-q", "changelog")] = (0, fixture("dnf4-changelog.txt"), "")
    fake_runner.script[("dnf", "-q", "updateinfo", "info")] = (
        0,
        "Update ID: RLSA-2026:100686\n",
        "",
    )
    pkg = PendingPackage("curl-minimal", "7.76.1-44.el9_9.1", advisories=["RLSA-2026:100686"])
    data = packages.fetch_changelog(backend_for(ctx), pkg)
    assert data["error"] is None
    assert "CVE-2026-5545" in data["cves"]
    assert "Update ID: RLSA-2026:100686" in data["text"]
    assert ("dnf", "-q", "changelog", "--upgrades", "curl-minimal") in fake_runner.calls


def test_changelog_dnf5_filters_banner(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("fedora44")
    fake_runner.script[("dnf", "-q", "changelog")] = (0, fixture("dnf5-changelog.txt"), "")
    data = packages.fetch_changelog(backend_for(ctx), PendingPackage("curl", "8.18.0-17.fc44"))
    assert not data["text"].startswith("Listing only new")
    assert data["filtered"]


def test_changelog_apt_network_failure(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("apt-get", "changelog")] = (0, "", fixture("apt-changelog-error.txt"))
    data = packages.fetch_changelog(backend_for(ctx), PendingPackage("libc6", "2.41-12+deb13u6"))
    assert data["error"]
    assert "network" in data["error"]
    assert data["text"] == ""


def test_changelog_apt_ok_and_truncated(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    big = fixture("debian-changelog-libc6.txt") + ("x" * 100 + "\n") * 1000
    fake_runner.script[("apt-get", "changelog")] = (0, big, "")
    data = packages.fetch_changelog(
        backend_for(ctx), PendingPackage("libc6", "u6", installed="nope")
    )
    assert data["truncated"]
    assert len(data["text"].encode()) < packages.MAX_CHANGELOG + 100
    assert "CVE-2026-6238" in data["cves"]


def test_changelog_zypper_patch_notes(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("leap16")
    fake_runner.script[("zypper", "--non-interactive", "-q", "list-patches")] = (
        0,
        fixture("zypper-list-patches.txt"),
        "",
    )
    info = (
        fixture("zypper-patch-info.txt")
        + "Conflicts : [1]\n    patterns-base-fips < 20241218+leap\n"
    )
    fake_runner.script[("zypper", "--non-interactive", "-q", "info")] = (0, info, "")
    data = packages.fetch_changelog(backend_for(ctx), PendingPackage("patterns-base-fips", "x"))
    assert data["error"] is None
    assert "Recommended update" in data["text"]
    data = packages.fetch_changelog(backend_for(ctx), PendingPackage("vim", "x"))
    assert data["error"]


def test_install_steps(distro: Make) -> None:
    apt = backend_for(distro("debian13"))
    step = packages.install_steps(apt, ["libc6", "libc-bin"], [])[0]
    assert step.argv[:4] == ("apt-get", "install", "--only-upgrade", "-y")
    assert step.argv[-3:] == (
        "--",
        "libc6",
        "libc-bin",
    )
    fed = backend_for(distro("fedora44"))
    assert packages.install_steps(fed, ["curl"], [])[0].argv == (
        "dnf5",
        "upgrade",
        "-y",
        "--",
        "curl",
    )
    suse = backend_for(distro("leap16"))
    steps = packages.install_steps(suse, ["kernel-default"], ["kernel-default*"])
    assert steps[0].argv[-2:] == ("removelock", "kernel-default*")
    assert packages.zypper_relock_steps(["kernel-default*"])[0].argv[-3:] == (
        "--comment",
        "local-ai-updates",
        "kernel-default*",
    )
    assert packages.install_steps(backend_for(distro("arch")), ["vim"], []) == []
