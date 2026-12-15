"""Software prerequisites: kernel, libc, systemd, container engines, MAC, Secure Boot."""

from __future__ import annotations

import os
import platform

from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import SoftwareInfo
from local_ai_infra.hardware.probes import module_version

# EFI global variable GUID (UEFI spec; gpu-stacks.md §5 item 6, verified 2026-12-15).
SECURE_BOOT_VAR = "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
TRACKED_MODULES = (
    "nvidia",
    "nvidia_uvm",
    "nouveau",
    "amdgpu",
    "i915",
    "xe",
    "intel_vpu",
    "amdxdna",
    "apex",
    "gasket",
    "habanalabs",
    "vfio_pci",
)
CONTAINER_ENGINES = ("docker", "podman")


def _libc(env: ProbeEnv) -> tuple[str | None, str | None]:
    for directory in ("/lib", "/usr/lib"):
        if any(n.startswith("ld-musl-") for n in env.listdir(directory)):
            return "musl", None
    glibc_markers = (
        "/lib64/ld-linux-x86-64.so.2",
        "/lib/ld-linux-aarch64.so.1",
        "/lib/x86_64-linux-gnu/libc.so.6",
        "/lib/aarch64-linux-gnu/libc.so.6",
        "/usr/lib64/libc.so.6",
        "/usr/lib/libc.so.6",
    )
    if env.live:
        try:
            version = os.confstr("CS_GNU_LIBC_VERSION")
        except (ValueError, OSError):
            version = None
        if version and version.startswith("glibc"):
            return "glibc", version.split()[-1]
    if any(env.exists(m) for m in glibc_markers):
        return "glibc", None
    return None, None


def secure_boot_state(env: ProbeEnv) -> str | None:
    res = env.run(["mokutil", "--sb-state"])
    if res is not None:
        text = (res.stdout + res.stderr).lower()
        if "secureboot enabled" in text:
            return "enabled"
        if "secureboot disabled" in text:
            return "disabled"
        if "not supported" in text:
            return "not supported (legacy BIOS)"
    raw = env.read_bytes(SECURE_BOOT_VAR)
    if raw:
        return "enabled" if raw[-1] == 1 else "disabled"
    if not env.exists("/sys/firmware/efi"):
        return "not supported (legacy BIOS)"
    return None


def probe_software(env: ProbeEnv) -> SoftwareInfo:
    unknown: dict[str, str] = {}
    libc, libc_version = _libc(env)
    if libc is None:
        unknown["libc"] = "no glibc or musl loader found under /lib"
    kernel = env.read_str("/proc/sys/kernel/osrelease")
    if kernel is None:
        unknown["kernel"] = "/proc/sys/kernel/osrelease not readable"
    engines = {e: path for e in CONTAINER_ENGINES if (path := env.runner.which(e))}
    selinux: str | None
    enforce = env.read_str("/sys/fs/selinux/enforce")
    if enforce is not None:
        selinux = "enforcing" if enforce == "1" else "permissive"
    else:
        selinux = "disabled"
    apparmor_flag = env.read_str("/sys/module/apparmor/parameters/enabled")
    apparmor = "enabled" if apparmor_flag == "Y" else "disabled"
    secure_boot = secure_boot_state(env)
    if secure_boot is None:
        unknown["secure_boot"] = (
            "mokutil missing and EFI variable unreadable (efivarfs not mounted?)"
        )
    modules = {m: v for m in TRACKED_MODULES if (v := module_version(env, m))}
    return SoftwareInfo(
        python_version=platform.python_version(),
        kernel=kernel,
        libc=libc,
        libc_version=libc_version,
        systemd=env.exists("/run/systemd/system"),
        container_engines=engines,
        selinux=selinux,
        apparmor=apparmor,
        secure_boot=secure_boot,
        kernel_modules=modules,
        unknown=unknown,
    )
