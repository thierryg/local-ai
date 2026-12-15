from __future__ import annotations

import dataclasses

import pytest

from local_ai_infra.hardware.hostfs import ProbeEnv, parse_kv
from local_ai_infra.hardware.network import probe_network
from local_ai_infra.hardware.software import probe_software
from local_ai_infra.hardware.storage import (
    mount_for,
    parent_disk,
    parse_mounts,
    physical_disks,
    probe_storage,
)
from tests.conftest import FakeRunner
from tests.unit.hardware.conftest import HW, HostTree


# -- storage ---------------------------------------------------------------------------------
def test_parse_mounts_unescapes_blanks() -> None:
    mounts = parse_mounts("/dev/sda1 /srv\\040data xfs rw,noatime 0 0\nbad line\n")
    assert len(mounts) == 1
    assert mounts[0].mountpoint == "/srv data"
    assert mounts[0].options == ("rw", "noatime")


def test_mount_for_picks_longest_prefix() -> None:
    mounts = parse_mounts(
        "/dev/a / ext4 rw 0 0\n/dev/b /var ext4 rw 0 0\n"
        "/dev/c /var/lib/local-ai xfs rw 0 0\n/dev/d /variable ext4 rw 0 0\n"
    )
    assert mount_for("/var/lib/local-ai/models", mounts).device == "/dev/c"  # type: ignore[union-attr]
    assert mount_for("/variable/x", mounts).device == "/dev/d"  # type: ignore[union-attr]
    assert mount_for("/etc", mounts).device == "/dev/a"  # type: ignore[union-attr]
    assert mount_for("/x", ()) is None


@pytest.mark.parametrize(
    ("device", "disk"),
    [
        ("/dev/nvme0n1p2", "nvme0n1"),
        ("/dev/sda3", "sda"),
        ("/dev/mmcblk0p1", "mmcblk0"),
        ("/dev/vdb", "vdb"),
        ("tmpfs", None),
    ],
)
def test_parent_disk(device: str, disk: str | None) -> None:
    assert parent_disk(device) == disk


def test_storage_model_store_and_block_devices(tree: HostTree, env: ProbeEnv) -> None:
    tree.storage()
    st = probe_storage(env)
    assert st.model_store == "/var/lib"  # nearest existing parent of /var/lib/local-ai/models
    assert st.model_store_mount is not None
    assert st.model_store_mount.fstype == "ext4"
    assert st.model_store_device == "nvme0n1"
    assert st.model_store_free_bytes is not None
    assert st.model_store_free_bytes > 0
    assert st.model_store_rotational is False
    (nvme,) = st.block_devices  # loop0 skipped
    assert nvme.nvme
    assert nvme.scheduler == "none"
    assert nvme.nr_requests == 1023
    assert nvme.size_bytes == 1953525168 * 512
    assert nvme.health == "requires root"
    assert {m.mountpoint for m in st.mounts} == {"/", "/srv data"}


def test_storage_device_mapper_resolves_to_physical_disk(tree: HostTree, env: ProbeEnv) -> None:
    tree.storage(rotational=True)
    tree.write("/proc/self/mounts", "/dev/mapper/vg-root / ext4 rw 0 0\n")
    tree.write("/sys/block/dm-0/dm/name", "vg-root\n")
    tree.write("/sys/block/dm-0/queue/rotational", "1\n")
    tree.mkdir("/sys/block/dm-0/slaves/nvme0n1p3")
    st = probe_storage(env)
    assert st.model_store_device == "dm-0"
    assert st.model_store_disks == ("nvme0n1",)
    assert st.model_store_rotational is True
    assert physical_disks(env, "nvme0n1") == ["nvme0n1"]


def test_storage_smart_as_root(tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner) -> None:
    tree.storage()
    root_env = dataclasses.replace(env, is_root=True)
    fake_runner.available.add("smartctl")
    fake_runner.script[("smartctl",)] = (0, (HW / "smartctl-nvme.json").read_text(), "")
    (nvme,) = probe_storage(root_env).block_devices
    assert nvme.health == "passed"
    assert nvme.health_details == {
        "tool": "smartctl",
        "temperature_c": 41,
        "power_on_hours": 1234,
        "percentage_used": 3,
    }
    assert ("smartctl", "--json", "-H", "-A", "/dev/nvme0n1") in fake_runner.calls


def test_storage_smart_failed_and_nvme_fallback(
    tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner
) -> None:
    tree.storage()
    root_env = dataclasses.replace(env, is_root=True)
    fake_runner.available.add("smartctl")
    fake_runner.script[("smartctl",)] = (8, (HW / "smartctl-failed.json").read_text(), "")
    assert probe_storage(root_env).block_devices[0].health == "failed"
    fake_runner.available = {"nvme"}
    fake_runner.script = {("nvme",): (0, (HW / "nvme-smart-log.json").read_text(), "")}
    (nvme,) = probe_storage(root_env).block_devices
    assert nvme.health == "passed"
    assert nvme.health_details["temperature_c"] == 41
    assert ("nvme", "smart-log", "-o", "json", "/dev/nvme0") in fake_runner.calls


def test_storage_smart_tools_missing(tree: HostTree, env: ProbeEnv) -> None:
    tree.storage()
    root_env = dataclasses.replace(env, is_root=True)
    assert probe_storage(root_env).block_devices[0].health.startswith("unavailable: install")


def test_storage_nothing_readable(env: ProbeEnv) -> None:
    st = probe_storage(env)
    assert {"mounts", "model_store_mount", "block_devices"} <= set(st.unknown)


# -- network ---------------------------------------------------------------------------------
def test_network_interfaces_and_routes(tree: HostTree, env: ProbeEnv) -> None:
    tree.network()
    net = probe_network(env)
    eth0 = next(i for i in net.interfaces if i.name == "eth0")
    lo = next(i for i in net.interfaces if i.name == "lo")
    assert (eth0.operstate, eth0.mtu, eth0.speed_mbps, eth0.driver) == ("up", 1500, 10000, "ixgbe")
    assert not eth0.virtual
    assert lo.virtual
    assert lo.speed_mbps is None
    assert net.default_route_ipv4 == "eth0 via 192.168.0.1"
    assert net.default_route_ipv6 == "eth0 via fe80::1"
    assert "relocated root" in net.unknown["addresses"]


def test_network_without_route(tree: HostTree, env: ProbeEnv) -> None:
    tree.write("/sys/class/net/lo/operstate", "unknown\n")
    net = probe_network(env)
    assert net.default_route_ipv4 is None
    assert "default_route_ipv4" in net.unknown


# -- software --------------------------------------------------------------------------------
def test_software_glibc_systemd_apparmor(
    tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner
) -> None:
    tree.software(secure_boot=1)
    tree.module("nvidia", "620.73.04").module("i915")
    fake_runner.available.add("podman")
    sw = probe_software(env)
    assert (sw.libc, sw.systemd, sw.apparmor, sw.selinux) == ("glibc", True, "enabled", "disabled")
    assert sw.kernel == "6.8.0-49-generic"
    assert sw.secure_boot == "enabled"  # from the EFI variable
    assert sw.container_engines == {"podman": "/usr/bin/podman"}
    assert sw.kernel_modules == {"nvidia": "620.73.04", "i915": "loaded"}


def test_software_musl_no_systemd_legacy_bios(tree: HostTree, env: ProbeEnv) -> None:
    tree.software(libc="musl", systemd=False, secure_boot=None, apparmor=False, selinux="1")
    sw = probe_software(env)
    assert sw.libc == "musl"
    assert not sw.systemd
    assert sw.secure_boot == "not supported (legacy BIOS)"
    assert sw.selinux == "enforcing"
    assert sw.apparmor == "disabled"


def test_software_mokutil_preferred(tree: HostTree, env: ProbeEnv, fake_runner: FakeRunner) -> None:
    tree.software(secure_boot=1)
    fake_runner.available.add("mokutil")
    fake_runner.script[("mokutil", "--sb-state")] = (0, "SecureBoot disabled\n", "")
    assert probe_software(env).secure_boot == "disabled"


def test_software_unknowns(tree: HostTree, env: ProbeEnv) -> None:
    tree.mkdir("/sys/firmware/efi")
    sw = probe_software(env)
    assert {"libc", "kernel", "secure_boot"} <= set(sw.unknown)


def test_parse_kv_first_wins() -> None:
    assert parse_kv("a: 1\na: 2\nnoise\n") == {"a": "1"}
