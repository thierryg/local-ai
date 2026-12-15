"""Platform, OS, configuration sections; DIMMs/ECC; PCIe link state."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import time

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware import AcceleratorKind, Status, collect_inventory, evaluate_readiness
from local_ai_infra.hardware.deployment import REDACTED, probe_config, redact_settings
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.machine import mask, probe_platform
from local_ai_infra.hardware.memory import parse_dmidecode_memory, probe_memory
from local_ai_infra.hardware.osinfo import probe_os, redact_cmdline
from local_ai_infra.settings import Settings
from tests.conftest import FakeRunner
from tests.unit.hardware import conftest as sc
from tests.unit.hardware.conftest import HW, HostTree

DMI = "/sys/class/dmi/id"


def _dmi(tree: HostTree) -> None:
    for name, value in {
        "sys_vendor": "Dell Inc.",
        "product_name": "Precision 7960 Tower",
        "product_version": "To Be Filled By O.E.M.",
        "board_vendor": "Dell Inc.",
        "board_name": "0ABCDE",
        "bios_vendor": "Dell Inc.",
        "bios_version": "2.4.1",
        "bios_date": "03/12/2026",
        "chassis_type": "7",
        "product_serial": "ABCDEFG1234",
    }.items():
        tree.write(f"{DMI}/{name}", value + "\n")


# -- platform --------------------------------------------------------------------------------
def test_platform_dmi_firmware_tpm_uptime(tree: HostTree, env: ProbeEnv) -> None:
    tree.cpu()
    _dmi(tree)
    tree.write("/proc/sys/kernel/hostname", "gpu-node-01\n")
    tree.write("/etc/machine-id", "0123456789abcdef0123456789abcdef\n")
    tree.mkdir("/sys/firmware/efi")
    tree.write("/sys/class/tpm/tpm0/tpm_version_major", "2\n")
    tree.write("/proc/uptime", "93784.12 100000.00\n")
    tree.write("/proc/stat", "cpu 1 2 3\nbtime 1765800000\n")
    plat = probe_platform(env)
    assert plat.hostname == "gpu-node-01"
    expected = hashlib.sha256(b"0123456789abcdef0123456789abcdef").hexdigest()[:16]
    assert plat.machine_id_sha256 == expected
    assert plat.dmi["product_name"] == "Precision 7960 Tower"
    assert "product_version" not in plat.dmi  # OEM placeholder dropped
    assert plat.chassis == "Tower"
    assert plat.serials == {"product_serial": "****1234"}
    assert plat.firmware == "UEFI"
    assert plat.tpm == ("tpm0 (TPM 2.0)",)
    assert plat.uptime_seconds == 93784
    assert plat.boot_time == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1765800000))
    dumped = json.dumps(plat.to_dict())
    assert "0123456789abcdef0123" not in dumped
    assert "ABCDEFG" not in dumped


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read mode-0000 files")
def test_platform_unreadable_serial_requires_root(tree: HostTree, env: ProbeEnv) -> None:
    tree.write(f"{DMI}/board_serial", "SECRET99\n")
    tree.p(f"{DMI}/board_serial").chmod(0)
    try:
        plat = probe_platform(env)
    finally:
        tree.p(f"{DMI}/board_serial").chmod(0o600)
    assert plat.serials == {"board_serial": "requires root"}


def test_platform_bios_and_missing_sources(tree: HostTree, env: ProbeEnv) -> None:
    tree.cpu("cpuinfo-x86-novx-vm")
    tree.write("/sys/hypervisor/type", "xen\n")
    plat = probe_platform(env)
    assert plat.firmware == "BIOS"
    assert plat.virtualization == "xen"
    assert plat.tpm == ()
    assert {"hostname", "machine_id_sha256", "dmi", "uptime_seconds"} <= set(plat.unknown)


@pytest.mark.parametrize(("raw", "masked"), [("ABCDEFG1234", "****1234"), ("ABC", "****")])
def test_mask(raw: str, masked: str) -> None:
    assert mask(raw) == masked


# -- memory hardware -------------------------------------------------------------------------
def test_dimms_require_root(tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner) -> None:
    tree.memory()
    fake_runner.available.add("dmidecode")
    mem = probe_memory(env)
    assert mem.dimm_source == "requires root"
    assert mem.dimms == ()
    assert not any(c[0] == "dmidecode" for c in fake_runner.calls)


def test_dimms_as_root_via_dmidecode(
    tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner
) -> None:
    tree.memory()
    tree.write("/sys/devices/system/edac/mc/mc0/ce_count", "3\n")
    tree.write("/sys/devices/system/edac/mc/mc0/ue_count", "0\n")
    tree.write("/sys/devices/system/edac/mc/mc0/dimm0/dimm_edac_mode", "SECDED\n")
    fake_runner.available.add("dmidecode")
    fake_runner.script[("dmidecode", "-t", "memory")] = (
        0,
        (HW / "dmidecode-memory.txt").read_text(),
        "",
    )
    mem = probe_memory(dataclasses.replace(env, is_root=True))
    assert ("dmidecode", "-t", "memory") in fake_runner.calls
    assert mem.dimm_source == "dmidecode"
    (dimm,) = mem.dimms  # the empty slot is skipped
    assert dimm.locator == "DIMM_A1"
    assert dimm.size == "32 GB"
    assert dimm.type == "DDR5"
    assert dimm.manufacturer == "Samsung"
    assert mem.memory_speed_mts == 4800
    assert mem.ecc is not None
    assert mem.ecc.startswith("Multi-bit ECC (SMBIOS); EDAC: 1 controller(s), ECC mode SECDED")
    assert "corrected=3 uncorrected=0" in mem.ecc
    assert "S3CR3T" not in json.dumps(mem.to_dict())


def test_dmidecode_tolerates_garbage() -> None:
    assert parse_dmidecode_memory("nothing useful\n\n\n") == ([], None)


def test_edac_absent_and_uncorrected_errors_warn(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    assert probe_memory(ProbeEnv.from_context(app_ctx)).ecc == "EDAC not available"
    tree.write("/sys/devices/system/edac/mc/mc0/ue_count", "2\n")
    inv = collect_inventory(app_ctx)
    report = evaluate_readiness(inv, Settings(), None, port_checker=lambda h, p: "free")
    check = report.by_id("memory.ecc")
    assert check is not None
    assert check.status is Status.WARN


# -- PCIe link -------------------------------------------------------------------------------
def _link(tree: HostTree, address: str, cur: tuple[str, int], top: tuple[str, int]) -> None:
    base = f"/sys/bus/pci/devices/{address}"
    tree.write(f"{base}/current_link_speed", f"{cur[0]} GT/s PCIe\n")
    tree.write(f"{base}/max_link_speed", f"{top[0]} GT/s PCIe\n")
    tree.write(f"{base}/current_link_width", f"{cur[1]}\n")
    tree.write(f"{base}/max_link_width", f"{top[1]}\n")


@pytest.mark.parametrize(
    ("cur", "top", "expected"),
    [
        (("16.0", 4), ("16.0", 16), Status.WARN),
        (("2.5", 16), ("16.0", 16), Status.INFO),
        (("16.0", 16), ("16.0", 16), Status.PASS),
    ],
)
def test_pcie_link_check(
    *,
    tree: HostTree,
    fake_runner: FakeRunner,
    app_ctx: AppContext,
    cur: tuple[str, int],
    top: tuple[str, int],
    expected: Status,
) -> None:
    sc.scenario_nvidia_workstation(tree, fake_runner)
    _link(tree, "0000:01:00.0", cur, top)
    inv = collect_inventory(app_ctx)
    gpu = inv.gpus[0]
    assert gpu.pcie is not None
    assert gpu.pcie.current_width == cur[1]
    report = evaluate_readiness(inv, Settings(), None, port_checker=lambda h, p: "free")
    check = report.by_id("pcie.0000:01:00.0")
    assert check is not None
    assert check.status is expected
    assert f"x{cur[1]} of x{top[1]}" in check.detail


def test_pcie_unknown_link_is_omitted(
    tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext
) -> None:
    sc.scenario_intel_arc_npu(tree, fake_runner)
    base = "/sys/bus/pci/devices/0000:00:02.0"
    tree.write(f"{base}/current_link_speed", "Unknown\n")
    tree.write(f"{base}/max_link_speed", "Unknown\n")
    tree.write(f"{base}/current_link_width", "0\n")
    tree.write(f"{base}/max_link_width", "255\n")
    inv = collect_inventory(app_ctx)
    igpu = next(g for g in inv.gpus if g.pci_address == "0000:00:02.0")
    assert igpu.pcie is None
    assert inv.of_kind(AcceleratorKind.NPU)[0].pcie is None


# -- OS ----------------------------------------------------------------------------------------
def test_redact_cmdline() -> None:
    line = "root=/dev/sda1 ro password=hunter2 rd.luks.key=/k.bin api_token=abc quiet"
    out = redact_cmdline(line)
    assert "hunter2" not in out
    assert "abc" not in out
    assert "password=***REDACTED***" in out
    assert "root=/dev/sda1 ro" in out
    assert out.endswith("quiet")


def test_os_probe(tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner) -> None:
    tree.base()
    tree.write("/proc/sys/kernel/version", "#50-Ubuntu SMP PREEMPT_DYNAMIC\n")
    tree.write("/proc/cmdline", "BOOT_IMAGE=/vmlinuz root=UUID=x ro secret=s3 quiet\n")
    tree.write("/proc/1/comm", "systemd\n")
    tree.link("/etc/localtime", "/usr/share/zoneinfo/Europe/Paris")
    tree.write("/etc/default/locale", 'LANG="fr_FR.UTF-8"\n')
    tree.write("/proc/sys/vm/swappiness", "10\n")
    tree.write("/proc/sys/vm/overcommit_memory", "0\n")
    tree.write("/proc/sys/vm/max_map_count", "1048576\n")
    tree.write("/sys/kernel/mm/transparent_hugepage/enabled", "always [madvise] never\n")
    tree.write(
        "/proc/self/limits",
        "Limit                     Soft Limit           Hard Limit           Units\n"
        "Max open files            1024                 524288               files\n"
        "Max locked memory         8388608              8388608              bytes\n",
    )
    tree.module("nvidia", "620.73.04").module("vfio_pci")
    fake_runner.available |= {"systemctl", "timedatectl", "python3", "python3.12", "dnf"}
    fake_runner.script[("systemctl", "--version")] = (0, "systemd 255 (255.4-1ubuntu8)\n+PAM", "")
    fake_runner.script[("systemctl", "get-default")] = (0, "multi-user.target\n", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "inactive\n", "")
    fake_runner.script[("systemctl", "is-active", "firewalld")] = (0, "active\n", "")
    fake_runner.script[("timedatectl", "show")] = (
        0,
        "Timezone=Europe/Paris\nNTP=yes\nNTPSynchronized=no\n",
        "",
    )
    fake_runner.script[("python3", "--version")] = (0, "Python 3.12.3\n", "")
    fake_runner.script[("python3.12", "--version")] = (0, "Python 3.12.3\n", "")
    os_info = probe_os(env, arch="x86_64")
    assert os_info.os_release["ID"] == "ubuntu"
    assert os_info.distribution_tier == "tier1"
    assert os_info.distribution_family == "debian"
    assert os_info.kernel_release == "6.8.0-49-generic"
    assert os_info.kernel_cmdline is not None
    assert "s3" not in os_info.kernel_cmdline
    assert (os_info.init_system, os_info.systemd_version) == ("systemd", "255")
    assert os_info.default_target == "multi-user.target"
    assert os_info.python_versions == {"python3": "3.12.3", "python3.12": "3.12.3"}
    assert os_info.package_manager == "dnf"
    assert os_info.timezone == "Europe/Paris"
    assert os_info.locale == "fr_FR.UTF-8"
    assert os_info.time_sync == {"NTP": "yes", "NTPSynchronized": "no", "Timezone": "Europe/Paris"}
    assert os_info.firewall == ("firewalld",)
    assert os_info.ai_modules == {"nvidia": "620.73.04"}  # vfio_pci is not an AI module
    assert os_info.sysctls == {
        "vm.swappiness": "10",
        "vm.overcommit_memory": "0",
        "vm.max_map_count": "1048576",
        "transparent_hugepage": "madvise",
    }
    assert os_info.cgroup_version == "v2"
    assert os_info.ulimits == {
        "nofile": "soft=1024 hard=524288",
        "memlock": "soft=8388608 hard=8388608",
    }
    assert os_info.apparmor_profiles is None
    assert os_info.unknown["apparmor_profiles"].startswith("requires root")
    assert ("systemctl", "is-active", "ufw") in fake_runner.calls


def test_os_probe_minimal(tree: HostTree, env: ProbeEnv) -> None:
    tree.write("/etc/ufw/ufw.conf", "ENABLED=yes\n")
    os_info = probe_os(env)
    assert os_info.firewall == ("ufw (enabled in ufw.conf)",)
    assert {"os_release", "init_system", "time_sync"} <= set(os_info.unknown)
    assert os_info.systemd_version is None


# -- config ------------------------------------------------------------------------------------
def test_redact_settings() -> None:
    data = {
        "security": {
            "api_token": "abc",
            "token_file": "/etc/local-ai/tokens/x",
            "token_bytes": 32,
            "admin_password": "",
        },
        "list": ["a"],
    }
    assert redact_settings(data) == {
        "security": {
            "api_token": REDACTED,
            "token_file": "/etc/local-ai/tokens/x",
            "token_bytes": 32,
            "admin_password": "",
        },
        "list": ["a"],
    }


def test_config_not_installed(app_ctx: AppContext, env: ProbeEnv) -> None:
    cfg = probe_config(env, app_ctx, systemd=False)
    assert cfg.config_sha256 is None
    assert cfg.settings["runtimes"]["default"] == "llama.cpp"
    assert cfg.journal_entries == 0
    for key in (
        "config_sha256",
        "models_installed",
        "catalog_age_days",
        "managed_files",
        "runtimes",
        "units",
    ):
        assert key in cfg.unknown, key


def test_config_installed_state(
    tree: HostTree, app_ctx: AppContext, env: ProbeEnv, fake_runner: FakeRunner
) -> None:
    tree.config(min_free_disk_gib=5)
    tree.write("/var/lib/local-ai/models.lock", json.dumps({"version": 1, "models": [{}, {}]}))
    tree.write("/var/lib/local-ai/catalog/catalog.json", "{}")
    tree.write(
        "/var/lib/local-ai/journal/20261201T100000Z-aaaaaa.json",
        json.dumps({"name": "install", "status": "committed"}),
    )
    tree.write(
        "/var/lib/local-ai/journal/20261214T090000Z-bbbbbb.json",
        json.dumps({"name": "models-install", "status": "rolled-back"}),
    )
    tree.write("/var/lib/local-ai/managed-files.json", json.dumps({"/a": "x", "/b": "y"}))
    tree.mkdir("/opt/local-ai/llama.cpp/b7000-cuda")
    tree.link("/opt/local-ai/llama.cpp/current", "b7000-cuda")
    tree.write("/etc/systemd/system/local-ai-llamacpp.service", "[Unit]\n")
    tree.write("/etc/systemd/system/local-ai.service", "[Unit]\n")
    tree.write("/etc/systemd/system/other.service", "[Unit]\n")
    fake_runner.available.add("systemctl")
    fake_runner.script[("systemctl", "is-enabled")] = (0, "enabled\n", "")
    fake_runner.script[("systemctl", "is-enabled", "local-ai.service")] = (1, "disabled\n", "")
    cfg = probe_config(env, app_ctx, systemd=True)
    config_bytes = tree.p("/etc/local-ai/config.yaml").read_bytes()
    assert cfg.config_sha256 == hashlib.sha256(config_bytes).hexdigest()
    assert cfg.config_mtime is not None
    assert cfg.settings["models"]["min_free_disk_gib"] == 5
    assert cfg.models_installed == 2
    assert cfg.catalog_age_days is not None
    assert cfg.catalog_age_days < 1
    assert cfg.journal_entries == 2
    assert cfg.last_operation == "20261214T090000Z-bbbbbb (models-install, rolled-back)"
    assert cfg.managed_files == 2
    assert cfg.runtimes == {"llama.cpp": "b7000-cuda"}
    assert cfg.units == {"local-ai-llamacpp.service": "enabled", "local-ai.service": "disabled"}
    assert cfg.unknown == {}


def test_inventory_has_new_sections(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    data = collect_inventory(app_ctx).to_dict()
    for key in (
        "platform",
        "os",
        "config",
        "cpu",
        "memory",
        "accelerators",
        "storage",
        "network",
        "software",
        "collected_at",
    ):
        assert key in data
    assert data["os"]["os_release"]["ID"] == "ubuntu"
    assert data["config"]["settings"]["models"]["min_free_disk_gib"] == 0.5
