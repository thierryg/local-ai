"""Mechanism per distribution, rendered native configuration and holds."""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.distributions.detect import Family
from local_ai_infra.settings.updates import UpdatesSettings
from local_ai_infra.updates.backends import (
    APT_DROPIN,
    DNF4_CONF,
    DNF5_DROPIN,
    NEEDRESTART_DROPIN,
    AptBackend,
    Mechanism,
    backend_for,
    glob_to_regex,
    hold_patterns,
    matches_any,
    parse_apt_simulation,
    parse_zypper_locks,
)
from tests.conftest import FakeRunner
from tests.unit.updates.conftest import fixture

Make = Callable[[str], AppContext]


@pytest.mark.parametrize(
    ("name", "mechanism"),
    [
        ("debian13", Mechanism.UNATTENDED_UPGRADES),
        ("ubuntu2404", Mechanism.UNATTENDED_UPGRADES),
        ("rocky9", Mechanism.DNF_AUTOMATIC),
        ("rhel10", Mechanism.DNF_AUTOMATIC),
        ("fedora44", Mechanism.DNF5_AUTOMATIC),
        ("leap16", Mechanism.ZYPPER_PATCH),
        ("tumbleweed", Mechanism.DETECT_ONLY),
        ("arch", Mechanism.NOTIFY_ONLY),
        ("alpine", Mechanism.DETECT_ONLY),
    ],
)
def test_mechanism_per_distribution(distro: Make, name: str, mechanism: Mechanism) -> None:
    backend = backend_for(distro(name))
    assert backend.mechanism is mechanism
    if mechanism is Mechanism.DETECT_ONLY:
        assert backend.note()
        assert backend.config_files(UpdatesSettings()) == []


def test_unknown_os_is_detect_only(app_ctx: AppContext) -> None:
    assert backend_for(app_ctx).mechanism is Mechanism.DETECT_ONLY


def test_holds_default_gpu_not_kernel() -> None:
    holds = hold_patterns(Family.DEBIAN, UpdatesSettings())
    assert "nvidia-*" in holds
    assert "rocm*" in holds
    assert "nvidia-container-toolkit*" in holds
    assert "linux-image-*" not in holds
    holds = hold_patterns(Family.REDHAT, UpdatesSettings(hold_kernel=True, hold=("pg*",)))
    assert "kernel" in holds
    assert "kmod-nvidia*" in holds
    assert holds[-1] == "pg*"
    assert hold_patterns(Family.SUSE, UpdatesSettings(hold_gpu_stack=False)) == []


def test_glob_to_regex_matches_like_unattended_upgrades() -> None:
    rx = glob_to_regex("nvidia-*")
    assert rx == "^nvidia\\-.*$"
    assert re.match(rx, "nvidia-driver-580")
    assert not re.match(rx, "libnvidia")
    assert matches_any("kernel-core.x86_64", ["kernel-*"])
    assert matches_any("libcudnn9:amd64", ["libcudnn*"])
    assert not matches_any("curl.x86_64", ["kernel*"])


def test_debian_security_dropin(distro: Make) -> None:
    ctx = distro("debian13")
    files = {f.path: f.content for f in backend_for(ctx).config_files(UpdatesSettings())}
    text = files[APT_DROPIN]
    assert 'APT::Periodic::Unattended-Upgrade "0";' in text
    assert "#clear Unattended-Upgrade::Origins-Pattern;" in text
    assert "#clear Unattended-Upgrade::Allowed-Origins;" in text
    assert "codename=${distro_codename}-security,label=Debian-Security" in text
    assert 'label=Debian";' not in text  # point releases only with mode all
    assert '"^nvidia\\-.*$";' in text
    assert 'Unattended-Upgrade::Automatic-Reboot "false";' in text
    assert NEEDRESTART_DROPIN not in files  # no /etc/needrestart on this host


def test_debian_all_mode_adds_point_releases_and_updates(distro: Make) -> None:
    ctx = distro("debian13")
    text = backend_for(ctx).config_files(UpdatesSettings(mode="all"))[0].content
    assert '"origin=Debian,codename=${distro_codename},label=Debian";' in text
    assert "codename=${distro_codename}-updates" in text


def test_ubuntu_dropin_and_needrestart(distro: Make) -> None:
    ctx = distro("ubuntu2404")
    ctx.paths.host("/etc/needrestart").mkdir(parents=True)
    files = {f.path: f.content for f in backend_for(ctx).config_files(UpdatesSettings())}
    assert "origin=Ubuntu,archive=${distro_codename}-security,label=Ubuntu" in files[APT_DROPIN]
    assert "UbuntuESMApps" in files[APT_DROPIN]
    assert "-updates" not in files[APT_DROPIN]
    assert (
        "$nrconf{override_rc}{qr(^local-ai-(llama|vllm)\\.service$)} = 0;"
        in files[NEEDRESTART_DROPIN]
    )


@pytest.mark.parametrize(
    ("name", "path"), [("rocky9", DNF4_CONF), ("rhel10", DNF4_CONF), ("fedora44", DNF5_DROPIN)]
)
def test_dnf_config(distro: Make, name: str, path: str) -> None:
    backend = backend_for(distro(name))
    files = backend.config_files(UpdatesSettings(hold_kernel=True))
    assert [f.path for f in files] == [path]
    text = files[0].content
    assert "upgrade_type = security" in text
    assert "apply_updates = no" in text
    assert "reboot = never" in text
    assert "excludepkgs = " in text
    assert "kernel" in text
    assert "nvidia-*" in text
    steps = backend.run_steps(UpdatesSettings(), dry_run=False)
    assert "--installupdates" in steps[0].argv
    if name == "fedora44":
        assert steps[0].argv[:2] == ("dnf5", "automatic")
    else:
        assert steps[0].argv[:2] == ("dnf-automatic", DNF4_CONF)
    dry = backend.run_steps(UpdatesSettings(), dry_run=True)[0]
    assert not dry.mutating
    assert "--no-installupdates" in dry.argv
    all_mode = backend.config_files(UpdatesSettings(mode="all", hold_gpu_stack=False))[0].content
    assert "upgrade_type = default" in all_mode
    assert "excludepkgs" not in all_mode


def test_dnf_timers(distro: Make) -> None:
    assert "dnf-automatic-install.timer" in backend_for(distro("rocky9")).native_timers
    assert "dnf5-automatic.timer" in backend_for(distro("fedora44")).native_timers


def test_zypper_steps(distro: Make) -> None:
    backend = backend_for(distro("leap16"))
    step = backend.run_steps(UpdatesSettings(), dry_run=False)[0]
    assert step.argv == (
        "zypper",
        "--non-interactive",
        "patch",
        "--skip-not-applicable-patches",
        "--category",
        "security",
    )
    assert 103 in step.rerun_codes
    assert 102 in step.ok_codes
    dry = backend.run_steps(UpdatesSettings(mode="all"), dry_run=True)[0]
    assert "--category" not in dry.argv
    assert dry.argv[-1] == "--dry-run"
    assert backend.native_timers == ("os-update.timer",)


def test_zypper_lock_table() -> None:
    table = (
        "# | Name            | Type    | Repository | Comment\n"
        "--+-----------------+---------+------------+-----------------\n"
        "1 | kernel-default* | package | (any)      | local-ai-updates\n"
        "2 | vim             | package | (any)      | mine\n"
    )
    assert parse_zypper_locks(table) == ["kernel-default*"]


def test_apt_simulation_counts() -> None:
    pending = parse_apt_simulation(fixture("apt-simulate.txt"))
    assert pending.total == 7
    assert pending.security == 7
    assert "libc6" in pending.packages


def test_apt_reboot_required(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    backend = backend_for(ctx)
    assert isinstance(backend, AptBackend)
    assert backend.reboot_required() == (False, "no /run/reboot-required")
    flag = ctx.paths.host("/run/reboot-required")
    flag.parent.mkdir(parents=True)
    flag.write_text("*** System restart required ***\n")
    ctx.paths.host("/run/reboot-required.pkgs").write_text("linux-image-6.12.0-1-amd64\n")
    required, reason = backend.reboot_required()
    assert required
    assert "linux-image" in reason
    flag.unlink()
    fake_runner.available.add("needrestart")
    fake_runner.script[("needrestart", "-b")] = (0, "NEEDRESTART-KSTA: 3\n", "")
    assert backend.reboot_required()[0] is True


@pytest.mark.parametrize(("rc", "expected"), [(1, True), (0, False), (2, None)])
def test_dnf_reboot_required(
    distro: Make, fake_runner: FakeRunner, rc: int, expected: bool | None
) -> None:
    backend = backend_for(distro("rocky9"))
    fake_runner.script[("dnf", "-q", "needs-restarting", "-r")] = (rc, "", "")
    assert backend.reboot_required()[0] is expected


def test_zypper_reboot_required(distro: Make, fake_runner: FakeRunner) -> None:
    backend = backend_for(distro("leap16"))
    fake_runner.script[("zypper", "needs-rebooting")] = (102, "", "")
    assert backend.reboot_required()[0] is True


def test_rpm_snapshot_parsing(distro: Make) -> None:
    backend = backend_for(distro("rocky9"))
    snap = backend.parse_snapshot(
        "curl.x86_64\t0:7.76.1-44\ngpg-pubkey.(none)\t0:1-2\nopenssl.x86_64\t1:3.5-1\n"
    )
    assert snap == {"curl.x86_64": "7.76.1-44", "openssl.x86_64": "1:3.5-1"}
    argv = backend.snapshot_argv()
    assert argv is not None
    assert argv[1] == "--root"
