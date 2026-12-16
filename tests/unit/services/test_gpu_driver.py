"""GPU driver step: plan decisions (services/gpu_driver.py) and installer integration."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, ExitCode, UsageError
from local_ai_infra.distributions.detect import Distribution, Family, classify
from local_ai_infra.services import gpu_driver as gd
from local_ai_infra.services.installer import Installer, InstallOptions
from tests.conftest import FakeRunner
from tests.unit.services.conftest import Harness

UBUNTU = classify(
    {
        "ID": "ubuntu",
        "ID_LIKE": "debian",
        "VERSION_ID": "24.04",
        "PRETTY_NAME": "Ubuntu 24.04.3 LTS",
    }
)
DEBIAN = classify({"ID": "debian", "VERSION_ID": "13", "PRETTY_NAME": "Debian GNU/Linux 13"})
FEDORA = classify({"ID": "fedora", "VERSION_ID": "44", "PRETTY_NAME": "Fedora Linux 44"})
KERNEL = "6.8.0-49-generic"
DPKG_LIST = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Package}\n")
T4 = {
    "kind": "gpu",
    "vendor": "NVIDIA Corporation",
    "model": "TU104GL [Tesla T4]",
    "pci_address": "0000:01:00.0",
    "pci_id": "10de:1eb8",
    "driver": None,
}
K2000 = {
    "kind": "gpu",
    "vendor": "NVIDIA Corporation",
    "model": "GK107GL [Quadro K2000]",
    "pci_address": "0000:01:00.0",
    "pci_id": "10de:0ffe",
    "driver": None,
}
GPGPU = (
    "nvidia-driver-535-server, (kernel modules provided by "
    "linux-modules-nvidia-535-server-generic)\n"
    "nvidia-driver-580-server\n"
    "nvidia-driver-580-server-open, (kernel modules provided by "
    "linux-modules-nvidia-580-server-open-generic)\n"
    "nvidia-driver-580-open\n"
)
KMOD = f"linux-modules-nvidia-580-server-open-{KERNEL}"
SIMULATION = (
    "NOTE: This is only a simulation!\n"
    f"Inst {KMOD} (580.95.05-0ubuntu1 Ubuntu:24.04/noble-updates [amd64])\n"
    "Inst nvidia-driver-580-server-open (580.95.05-0ubuntu1 Ubuntu:24.04/noble-updates [amd64])\n"
    "Inst libnvidia-compute-580-server (580.95.05-0ubuntu1 Ubuntu:24.04/noble-updates [amd64])\n"
    "Inst nvidia-utils-580-server (580.95.05-0ubuntu1 Ubuntu:24.04/noble-updates [amd64])\n"
    "Inst libc6 [2.39-0ubuntu8.3] (2.39-0ubuntu8.4 Ubuntu:24.04/noble-updates [amd64])\n"
    f"Conf {KMOD} (580.95.05-0ubuntu1 Ubuntu:24.04/noble-updates [amd64])\n"
)
NEW = (
    KMOD,
    "nvidia-driver-580-server-open",
    "libnvidia-compute-580-server",
    "nvidia-utils-580-server",
)


def inventory(*gpus: dict[str, Any], secure_boot: str = "disabled") -> dict[str, Any]:
    return {"accelerators": list(gpus), "software": {"kernel": KERNEL, "secure_boot": secure_boot}}


def ubuntu_host(runner: FakeRunner, *, signed: bool = True, installed: str = "") -> None:
    runner.available.add("ubuntu-drivers")
    runner.script[("ubuntu-drivers", "list", "--gpgpu")] = (0, GPGPU, "")
    candidate = "Candidate: 580.95.05-0ubuntu1" if signed else "Candidate: (none)"
    runner.script[("apt-cache", "policy")] = (0, f"pkg:\n  Installed: (none)\n  {candidate}\n", "")
    runner.script[("apt-get", "install", "-s")] = (0, SIMULATION, "")
    runner.script[DPKG_LIST] = (0, installed, "")
    runner.script[("dpkg-query", "-W", "-f=${Status}")] = (0, "install ok installed", "")


def plan(
    app_ctx: AppContext,
    distro: Distribution,
    inv: dict[str, Any],
    choice: str = "auto",
    **kwargs: Any,
) -> gd.DriverPlan:
    return gd.plan_gpu_driver(app_ctx, distro, inv, choice, **kwargs)


# -- pure planning ---------------------------------------------------------------------------
def test_kepler_is_never_installed_under_auto(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    ubuntu_host(
        fake_runner,
        installed="ii \tnvidia-driver-590\nii \tnvidia-driver-595\n"
        "ii \tnvidia-dkms-470\nii \tlibc6\n",
    )
    p = plan(app_ctx, UBUNTU, inventory(K2000))
    assert p.action == "none"
    assert not p.installs
    assert any(
        "Quadro K2000 (Kepler, compute capability 3.0, 2 GiB): not supported by current "
        "CUDA runtimes; inference stays on CPU" in w
        for w in p.warnings
    )
    assert any("--gpu-driver nvidia-driver-470-server" in n for n in p.notes)
    assert any("no NVIDIA driver bound" in w and "nvidia-dkms-470" in w for w in p.warnings)
    assert p.facts.installed == ("nvidia-dkms-470", "nvidia-driver-590", "nvidia-driver-595")
    assert not any(c[:3] == ("apt-get", "install", "-s") for c in fake_runner.calls)


def test_turing_on_ubuntu_installs_signed_server_driver(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    ubuntu_host(fake_runner)
    p = plan(app_ctx, UBUNTU, inventory(T4))
    assert p.action == "install"
    assert p.branch == 580
    assert p.module_source == "signed"
    assert p.packages == (KMOD, "nvidia-driver-580-server-open", "nvidia-utils-580-server")
    assert p.install_set == NEW
    assert p.upgrades == ("libc6",)
    assert p.remove_set == ()
    rows = {(s.item, s.action) for s in p.steps()}
    assert ("reboot", "required") in rows
    assert (KMOD, "install") in rows


def test_pre_turing_prefers_proprietary_modules(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    ubuntu_host(fake_runner)
    pascal = {**T4, "model": "GP104 [GeForce GTX 1080]", "pci_id": "10de:1b80"}
    p = plan(app_ctx, UBUNTU, inventory(pascal))
    assert p.packages[1] == "nvidia-driver-580-server"


def test_secure_boot_with_dkms_warns_mok(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    ubuntu_host(fake_runner, signed=False)
    fake_runner.script[("dpkg-query", "-W", "-f=${Status}")] = (1, "", "")  # no headers
    p = plan(app_ctx, UBUNTU, inventory(T4, secure_boot="enabled"))
    assert p.module_source == "dkms"
    assert p.packages[:2] == (f"linux-headers-{KERNEL}", "nvidia-dkms-580-server-open")
    assert any("mokutil --import /var/lib/shim-signed/mok/MOK.der" in w for w in p.warnings)


def test_secure_boot_with_signed_modules_needs_no_mok(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    ubuntu_host(fake_runner)
    p = plan(app_ctx, UBUNTU, inventory(T4, secure_boot="enabled"))
    assert not any("mokutil" in w for w in p.warnings)
    assert any("signed by Canonical" in n for n in p.notes)


def test_conflicting_branch_blocks_auto(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    ubuntu_host(fake_runner, installed="ii \tnvidia-driver-570\nii \tnvidia-dkms-570\n")
    p = plan(app_ctx, UBUNTU, inventory(T4))
    assert p.action == "blocked"
    assert p.conflicts == ("nvidia-dkms-570", "nvidia-driver-570")
    assert any("--gpu-driver-replace" in w for w in p.warnings)
    assert ("nvidia-driver-570", "keep (conflict)") in {(s.item, s.action) for s in p.steps()}


def test_conflicting_branch_explicit_is_a_conflict_error(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    ubuntu_host(fake_runner, installed="ii \tnvidia-driver-570\n")
    with pytest.raises(ConflictError):
        plan(app_ctx, UBUNTU, inventory(T4), "nvidia-driver-580-server-open")


def test_conflicting_branch_replaced_on_request(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    ubuntu_host(fake_runner, installed="ii \tnvidia-driver-570\n")
    fake_runner.script[("apt-get", "install", "-s")] = (
        0,
        SIMULATION + "Remv nvidia-driver-570 [570.1-0ubuntu1]\n",
        "",
    )
    p = plan(app_ctx, UBUNTU, inventory(T4), replace=True)
    assert p.action == "install"
    assert p.remove_set == ("nvidia-driver-570",)
    assert p.replaces
    sim = next(c for c in fake_runner.calls if c[:3] == ("apt-get", "install", "-s"))
    assert "nvidia-driver-570-" in sim


def test_apt_removal_not_announced_counts_as_conflict(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    ubuntu_host(fake_runner)
    fake_runner.script[("apt-get", "install", "-s")] = (
        0,
        SIMULATION + "Remv nvidia-driver-550 [550.1]\n",
        "",
    )
    p = plan(app_ctx, UBUNTU, inventory(T4))
    assert p.action == "blocked"
    assert p.conflicts == ("nvidia-driver-550",)


def test_explicit_legacy_package_for_kepler(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    ubuntu_host(fake_runner, installed="ii \tnvidia-dkms-470\n")
    fake_runner.script[("apt-get", "install", "-s")] = (
        0,
        "Inst nvidia-driver-470-server (470.256.02)\nInst nvidia-utils-470-server (470)\n",
        "",
    )
    p = plan(app_ctx, UBUNTU, inventory(K2000), "nvidia-driver-470-server")
    assert p.action == "install"
    assert p.branch == 470
    assert p.conflicts == ()  # same branch: kept
    assert any("monitoring/Vulkan only" in w for w in p.warnings)


def test_none_skips(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    ubuntu_host(fake_runner)
    p = plan(app_ctx, UBUNTU, inventory(T4), "none")
    assert p.action == "skip"
    assert not any(c[0] == "apt-get" for c in fake_runner.calls)


def test_debian_uses_non_free_driver(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("apt-cache", "policy")] = (0, "Candidate: 550.163.01-2\n", "")
    fake_runner.script[("apt-get", "install", "-s")] = (
        0,
        "Inst nvidia-driver (550.163.01-2)\nInst firmware-misc-nonfree (1)\n",
        "",
    )
    p = plan(app_ctx, DEBIAN, inventory(T4, secure_boot="enabled"))
    assert p.action == "install"
    assert "nvidia-driver" in p.packages
    assert "firmware-misc-nonfree" in p.packages
    assert p.branch == 550
    assert any("/var/lib/dkms/mok.pub" in w for w in p.warnings)


def test_debian_without_non_free_is_advisory(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("apt-cache", "policy")] = (0, "Candidate: (none)\n", "")
    p = plan(app_ctx, DEBIAN, inventory(T4))
    assert p.action == "advisory"
    assert "contrib non-free non-free-firmware" in (p.advisory or "")


def test_fedora_is_advisory(app_ctx: AppContext) -> None:
    p = plan(app_ctx, FEDORA, inventory(T4))
    assert p.action == "advisory"
    assert "RPM Fusion" in (p.advisory or "")
    with pytest.raises(UsageError):
        plan(app_ctx, FEDORA, inventory(T4), "akmod-nvidia")


def test_amd_and_intel_never_install(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    amd = {
        "kind": "gpu",
        "vendor": "AMD",
        "model": "Navi 31",
        "pci_id": "1002:744c",
        "pci_address": "0000:03:00.0",
        "driver": "amdgpu",
    }
    intel = {
        "kind": "gpu",
        "vendor": "Intel",
        "model": "Arc",
        "pci_id": "8086:56a0",
        "pci_address": "0000:00:02.0",
        "driver": None,
    }
    p = plan(app_ctx, UBUNTU, inventory(amd, intel))
    assert p.action == "none"
    assert any("Arc" in w and "linux-firmware" in w for w in p.warnings)
    assert not any(c[0] == "apt-get" for c in fake_runner.calls)
    with pytest.raises(UsageError):
        plan(app_ctx, UBUNTU, inventory(amd), "nvidia-driver-580-server")


def test_no_gpu(app_ctx: AppContext) -> None:
    p = plan(app_ctx, UBUNTU, {"gpus": []})
    assert p.action == "none"
    assert p.steps() == []


def test_invalid_choice() -> None:
    with pytest.raises(UsageError):
        gd.validate_choice("Bad Name; rm -rf /")
    with pytest.raises(UsageError):
        InstallOptions(gpu_driver="none", gpu_driver_replace=True)


def test_parsers() -> None:
    assert gd.ubuntu_candidates(GPGPU)[0] == (535, True, False, "nvidia-driver-535-server")
    new, removed, upgraded = gd.parse_simulation(SIMULATION + "Remv foo [1]\n")
    assert tuple(new) == NEW
    assert removed == ["foo"]
    assert upgraded == ["libc6"]
    assert gd.package_branch("linux-modules-nvidia-470-6.8.0-49-generic") == 470
    assert gd.package_branch("nvidia-driver-595-open") == 595
    assert gd.package_branch("libc6") is None


def test_driver_packages_held_by_updates() -> None:
    """The updates wrapper holds every driver package the step installs (not the headers)."""
    packages = [*NEW, "nvidia-dkms-580-server-open", "nvidia-driver", "firmware-misc-nonfree"]
    held = gd.held_by_updates(packages, Family.DEBIAN)
    assert set(held) >= {*NEW, "nvidia-dkms-580-server-open", "nvidia-driver"}


def test_reboot_pending_marker(app_ctx: AppContext) -> None:
    boot = app_ctx.paths.host(gd.BOOT_ID)
    boot.parent.mkdir(parents=True)
    boot.write_text("abc\n")
    app_ctx.paths.state.mkdir(parents=True, exist_ok=True)
    marker = app_ctx.paths.state / gd.MARKER
    marker.write_text(json.dumps({"installed": ["x"], "boot_id": "abc"}))
    assert gd.reboot_pending(app_ctx)
    boot.write_text("def\n")  # rebooted
    assert not gd.reboot_pending(app_ctx)


# -- installer integration -------------------------------------------------------------------
def with_inventory(h: Harness, inv: dict[str, Any]) -> None:
    h.fakes._collect_inventory = lambda ctx: SimpleNamespace(to_dict=lambda: inv)  # type: ignore[method-assign]


def _journal(h: Harness, op_id: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (h.root / "var/lib/local-ai/journal" / f"{op_id}.json").read_text()
    )
    return data


def _apt_install(calls: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
    return [
        c
        for c in calls
        if c[:2] == ("env", "DEBIAN_FRONTEND=noninteractive") and "install" in c and "-s" not in c
    ]


def test_install_turing_then_reboot_required(harness: Harness) -> None:
    harness.first_run_script()
    ubuntu_host(harness.runner)
    with_inventory(harness, inventory(T4))
    report = harness.run()
    assert report.exit_code in (ExitCode.OK, ExitCode.DEGRADED), report.warnings
    installs = _apt_install(harness.runner.calls)
    assert len(installs) == 1
    assert KMOD in installs[0]
    assert "nvidia-driver-580-server-open" in installs[0]
    assert "GPU driver" in report.requires_reboot
    assert any(
        s.category == "gpu-driver" and s.item == "updates.hold_gpu_stack" and s.action == "hold"
        for s in report.plan
    )
    marker = json.loads((harness.root / "var/lib/local-ai/gpu-driver.json").read_text())
    assert tuple(marker["installed"]) == NEW
    assert report.op_id is not None
    actions = _journal(harness, report.op_id)["actions"]
    undo = next(
        a["details"]["undo"]
        for a in actions
        if a.get("details", {}).get("argv") == list(installs[0])
    )
    # Undo purges exactly what the step installed (never libc6, which was only upgraded).
    assert [a for a in undo if a.endswith("_")] == [f"{p}_" for p in NEW]
    output = harness.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    assert "CPU backend until the reboot" in output


def test_kepler_install_warns_and_installs_nothing(harness: Harness) -> None:
    harness.first_run_script()
    ubuntu_host(harness.runner, installed="ii \tnvidia-driver-590\nii \tnvidia-dkms-470\n")
    with_inventory(harness, inventory(K2000))
    report = harness.run()
    assert report.exit_code is ExitCode.OK, report.warnings
    assert _apt_install(harness.runner.calls) == []
    assert any(
        "Quadro K2000 (Kepler, compute capability 3.0, 2 GiB): not supported" in w
        for w in report.warnings
    )
    assert "GPU driver" not in report.requires_reboot


def test_gpu_driver_dry_run_changes_nothing(harness: Harness) -> None:
    harness.first_run_script()
    ubuntu_host(harness.runner)
    with_inventory(harness, inventory(T4))
    harness.runner.dry_run = True
    report = harness.run(ctx=harness.make_ctx(dry_run=True))
    assert _apt_install(harness.runner.calls) == []
    assert not (harness.root / "var/lib/local-ai/gpu-driver.json").exists()
    assert any(s.category == "gpu-driver" and s.action == "install" for s in report.plan)


def test_rollback_purges_only_what_was_installed(harness: Harness) -> None:
    harness.first_run_script()
    ubuntu_host(harness.runner)
    with_inventory(harness, inventory(T4))
    harness.http_status["/health"] = 503
    with pytest.raises(Exception):  # noqa: B017,PT011 - VerificationError, rolled back
        harness.run()
    purges = [c for c in harness.runner.calls if any(a.endswith("_") for a in c)]
    assert len(purges) == 1
    assert [a for a in purges[0] if a.endswith("_")] == [f"{p}_" for p in NEW]
    assert "libc6_" not in purges[0]
    assert not (harness.root / "var/lib/local-ai/gpu-driver.json").exists()


def test_replace_is_a_critical_confirmation(harness: Harness) -> None:
    harness.first_run_script()
    ubuntu_host(harness.runner, installed="ii \tnvidia-driver-570\n")
    harness.runner.script[("apt-get", "install", "-s")] = (
        0,
        SIMULATION + "Remv nvidia-driver-570 [570.1]\n",
        "",
    )
    with_inventory(harness, inventory(T4))
    report = harness.run(gpu_driver_replace=True)
    output = harness.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    assert "critical confirmation given by --yes: Remove the installed NVIDIA driver" in output
    install = _apt_install(harness.runner.calls)[0]
    assert "nvidia-driver-570-" in install
    actions = _journal(harness, str(report.op_id))["actions"]
    undo = next(
        a["details"]["undo"] for a in actions if a.get("details", {}).get("argv") == list(install)
    )
    assert "nvidia-driver-570" in undo  # reinstalled on undo


def test_conflict_without_replace_installs_nothing(harness: Harness) -> None:
    harness.first_run_script()
    ubuntu_host(harness.runner, installed="ii \tnvidia-driver-570\n")
    with_inventory(harness, inventory(T4))
    report = harness.run()
    assert _apt_install(harness.runner.calls) == []
    assert any("--gpu-driver-replace" in w for w in report.warnings)


def test_skip_packages_skips_the_driver(harness: Harness) -> None:
    harness.first_run_script()
    ubuntu_host(harness.runner)
    with_inventory(harness, inventory(T4))
    harness.run(skip_packages=True)
    assert _apt_install(harness.runner.calls) == []


def test_interactive_question(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:

    harness.first_run_script()
    ubuntu_host(harness.runner)
    with_inventory(harness, inventory(T4))
    ctx = harness.make_ctx(assume_yes=False, interactive=True)
    answers: list[str] = []

    def ask(label: str) -> str:
        answers.append(label)
        return "none\n" if label.startswith("GPU driver") else "\n"

    inst = Installer(
        ctx,
        InstallOptions(health_timeout=0.0, catalog_refresh=False, no_web=True, no_chat=True),
        ask=ask,
    )
    monkeypatch.setattr(ctx, "confirm", lambda *a, **k: None)
    inst.run()
    assert any(a.startswith("GPU driver") for a in answers)
    assert inst.state.gpu_plan.action == "skip"
    assert _apt_install(harness.runner.calls) == []


def test_cuda_build_not_used_on_old_gpu(harness: Harness, tmp_path: Path) -> None:
    """A Pascal GPU with its driver: llama.cpp (backend auto) runs Vulkan, not CUDA 13.5."""
    harness.first_run_script()
    ubuntu_host(harness.runner)
    (harness.root / "dev").mkdir(exist_ok=True)
    (harness.root / "dev/nvidiactl").write_text("")
    pascal = {
        **T4,
        "model": "GP104 [GeForce GTX 1080]",
        "pci_id": "10de:1b80",
        "driver": "nvidia",
        "compute_capability": "6.1",
    }
    with_inventory(harness, inventory(pascal))
    report = harness.run(ctx=harness.make_ctx(dry_run=True))
    assert any("vulkan backend instead of CUDA" in w for w in report.warnings)
