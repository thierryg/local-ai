"""Storage probe: mounts, free space of the model store, block devices, SMART health.

SMART/NVMe health is read only when running as root and ``smartctl`` (``--json``) or
``nvme`` (``smart-log -o json``) is installed; otherwise the health field says why not.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import BlockDevice, MountInfo, StorageInfo

SECTOR = 512
SKIP_BLOCK = ("loop", "ram", "zram", "sr", "fd")
NETWORK_FS = frozenset(
    {"nfs", "nfs4", "cifs", "smb3", "sshfs", "fuse.sshfs", "glusterfs", "ceph", "9p", "virtiofs"}
)


def _unescape(field: str) -> str:
    """Mount fields escape blanks as octal (``\\040``)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def parse_mounts(text: str) -> tuple[MountInfo, ...]:
    mounts: list[MountInfo] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        mounts.append(
            MountInfo(
                mountpoint=_unescape(parts[1]),
                device=_unescape(parts[0]),
                fstype=parts[2],
                options=tuple(parts[3].split(",")),
            )
        )
    return tuple(mounts)


def mount_for(path: str, mounts: tuple[MountInfo, ...]) -> MountInfo | None:
    best: MountInfo | None = None
    for mount in mounts:
        mp = mount.mountpoint.rstrip("/") or "/"
        if (path == mp or path.startswith(mp + "/") or mp == "/") and (
            best is None or len(mp) >= len(best.mountpoint.rstrip("/") or "/")
        ):
            best = mount
    return best


def parent_disk(device: str) -> str | None:
    """``/dev/nvme0n1p2`` -> ``nvme0n1``; ``/dev/sda3`` -> ``sda``; others -> basename."""
    if not device.startswith("/dev/"):
        return None
    name = device[5:]
    for pattern in (r"(nvme\d+n\d+)p\d+", r"(mmcblk\d+)p\d+", r"((?:s|v|xv|h)d[a-z]+)\d+"):
        match = re.fullmatch(pattern, name)
        if match:
            return match.group(1)
    return name


def resolve_device(env: ProbeEnv, device: str) -> str | None:
    """Block device name (``nvme0n1``, ``dm-1``) backing a mount source."""
    if device.startswith("/dev/mapper/"):
        wanted = device[len("/dev/mapper/") :]
        for name in env.listdir("/sys/block"):
            if name.startswith("dm-") and env.read_str(f"/sys/block/{name}/dm/name") == wanted:
                return name
        return None
    return parent_disk(device)


def physical_disks(env: ProbeEnv, name: str, depth: int = 0) -> list[str]:
    """Follow device-mapper/md ``slaves`` down to whole disks (LVM, LUKS, RAID)."""
    slaves = env.listdir(f"/sys/block/{name}/slaves")
    if not slaves or depth > 8:
        return [name]
    disks: list[str] = []
    for slave in slaves:
        disk = parent_disk(f"/dev/{slave}") or slave
        disks += physical_disks(env, disk, depth + 1) if disk.startswith(("dm-", "md")) else [disk]
    return sorted(set(disks))


def _nearest_existing(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _scheduler(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"\[([^\]]+)\]", text)
    return match.group(1) if match else text.split()[0]


def _smart(env: ProbeEnv, name: str, nvme: bool) -> tuple[str, dict[str, Any]]:
    if not env.is_root:
        return "requires root", {}
    res = env.run(["smartctl", "--json", "-H", "-A", f"/dev/{name}"])
    if res is not None and res.stdout.strip():
        try:
            data = json.loads(res.stdout)
        except json.JSONDecodeError:
            data = {}
        status = data.get("smart_status", {})
        if isinstance(status, dict) and "passed" in status:
            details: dict[str, Any] = {"tool": "smartctl"}
            temp = data.get("temperature", {})
            if isinstance(temp, dict) and "current" in temp:
                details["temperature_c"] = temp["current"]
            hours = data.get("power_on_time", {})
            if isinstance(hours, dict) and "hours" in hours:
                details["power_on_hours"] = hours["hours"]
            nvme_log = data.get("nvme_smart_health_information_log", {})
            if isinstance(nvme_log, dict) and "percentage_used" in nvme_log:
                details["percentage_used"] = nvme_log["percentage_used"]
            return ("passed" if status["passed"] else "failed"), details
    if nvme:
        ctrl = re.sub(r"n\d+$", "", name)
        res = env.run(["nvme", "smart-log", "-o", "json", f"/dev/{ctrl}"])
        if res is not None and res.ok:
            try:
                log = json.loads(res.stdout)
            except json.JSONDecodeError:
                log = None
            if isinstance(log, dict) and "critical_warning" in log:
                used = log.get("percent_used", log.get("percentage_used"))
                details = {
                    "tool": "nvme",
                    "critical_warning": log["critical_warning"],
                    "percentage_used": used,
                }
                if isinstance(log.get("temperature"), int):
                    details["temperature_c"] = int(log["temperature"]) - 273
                return ("failed" if log["critical_warning"] else "passed"), details
    if not env.has_program("smartctl") and not (nvme and env.has_program("nvme")):
        return "unavailable: install smartmontools (or nvme-cli)", {}
    return "unavailable: no SMART data returned", {}


def _block_devices(env: ProbeEnv) -> tuple[BlockDevice, ...]:
    devices: list[BlockDevice] = []
    for name in env.listdir("/sys/block"):
        if name.startswith(SKIP_BLOCK):
            continue
        base = f"/sys/block/{name}"
        sectors = env.read_int(f"{base}/size")
        rot = env.read_int(f"{base}/queue/rotational")
        nvme = name.startswith("nvme")
        is_virtual = name.startswith(("dm-", "md"))
        health, details = ("n/a (virtual device)", {}) if is_virtual else _smart(env, name, nvme)
        devices.append(
            BlockDevice(
                name=name,
                size_bytes=sectors * SECTOR if sectors is not None else None,
                rotational=bool(rot) if rot is not None else None,
                nvme=nvme,
                model=env.read_str(f"{base}/device/model"),
                nr_requests=env.read_int(f"{base}/queue/nr_requests"),
                scheduler=_scheduler(env.read_str(f"{base}/queue/scheduler")),
                health=health,
                health_details=details,
            )
        )
    return tuple(devices)


def probe_storage(env: ProbeEnv) -> StorageInfo:
    unknown: dict[str, str] = {}
    text = env.read("/proc/self/mounts") or env.read("/proc/mounts")
    mounts = parse_mounts(text) if text else ()
    if not mounts:
        unknown["mounts"] = "/proc/self/mounts not readable"
    store = _nearest_existing(env.models_path)
    store_abs = env.host_absolute(store)
    mount = mount_for(store_abs, mounts)
    free = total = None
    try:
        st = os.statvfs(store)
        free, total = st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize
    except OSError as exc:
        unknown["model_store_free_bytes"] = f"statvfs({store}) failed: {exc.strerror}"
    disk = resolve_device(env, mount.device) if mount else None
    if mount is None:
        unknown["model_store_mount"] = "no mount entry covers the model store"
    blocks = _block_devices(env)
    if not blocks:
        unknown["block_devices"] = "/sys/block not readable"
    if disk is not None and disk not in {b.name for b in blocks}:
        disk = None
    backing = physical_disks(env, disk) if disk else []
    return StorageInfo(
        model_store=store_abs,
        model_store_mount=mount,
        model_store_free_bytes=free,
        model_store_total_bytes=total,
        model_store_device=disk,
        model_store_disks=tuple(backing),
        mounts=tuple(m for m in mounts if m.device.startswith("/dev/") or m.fstype in NETWORK_FS),
        block_devices=blocks,
        unknown=unknown,
    )
