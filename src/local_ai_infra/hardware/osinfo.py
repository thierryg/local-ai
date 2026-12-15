"""Operating-system probe: release, kernel, init, libc, packaging, time, security, tuning.

Everything is read-only. Commands (``systemctl --version``, ``systemctl get-default``,
``systemctl is-active <unit>``, ``timedatectl show``, ``pythonX --version``) run only when
installed and never change state.
"""

from __future__ import annotations

import re

from local_ai_infra.distributions.detect import classify
from local_ai_infra.distributions.os_release import parse_os_release
from local_ai_infra.hardware.hostfs import ProbeEnv, parse_kv
from local_ai_infra.hardware.memory import cgroup_version
from local_ai_infra.hardware.model import OsInfo, SoftwareInfo
from local_ai_infra.hardware.software import probe_software

OS_RELEASE_KEYS = ("NAME", "VERSION", "ID", "ID_LIKE", "VERSION_ID", "PRETTY_NAME")
PYTHONS = ("python3", "python3.11", "python3.12", "python3.13", "python3.14")
PACKAGE_MANAGERS = ("apt-get", "dnf", "zypper", "pacman", "apk", "emerge", "nix-env")
FIREWALL_UNITS = ("firewalld", "ufw", "nftables", "iptables", "netfilter-persistent")
AI_MODULES = (
    "nvidia",
    "nvidia_uvm",
    "amdgpu",
    "i915",
    "xe",
    "intel_vpu",
    "amdxdna",
    "apex",
    "gasket",
)
SYSCTLS = {
    "vm.swappiness": "/proc/sys/vm/swappiness",
    "vm.overcommit_memory": "/proc/sys/vm/overcommit_memory",
    "vm.max_map_count": "/proc/sys/vm/max_map_count",
}
THP = "/sys/kernel/mm/transparent_hugepage/enabled"
ULIMITS = {"Max locked memory": "memlock", "Max open files": "nofile"}

_SECRET_ARG = re.compile(
    r"(?i)\b([\w.-]*(?:pass(?:word|wd)?|secret|token|key|cred(?:ential)?s?)[\w.-]*)=(\S+)"
)


def redact_cmdline(cmdline: str) -> str:
    """Hide values of credential-like kernel parameters (``password=...``, ``*key=...``)."""
    return _SECRET_ARG.sub(lambda m: f"{m.group(1)}=***REDACTED***", cmdline)


def _os_release(env: ProbeEnv) -> dict[str, str]:
    text = env.read("/etc/os-release") or env.read("/usr/lib/os-release")
    return parse_os_release(text) if text else {}


def _bracketed(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"\[([^\]]+)\]", text)
    return match.group(1) if match else text


def _ulimits(env: ProbeEnv) -> dict[str, str]:
    limits: dict[str, str] = {}
    for line in (env.read("/proc/self/limits") or "").splitlines():
        for label, name in ULIMITS.items():
            if line.startswith(label):
                parts = line[len(label) :].split()
                if len(parts) >= 2:
                    limits[name] = f"soft={parts[0]} hard={parts[1]}"
    return limits


def _timezone(env: ProbeEnv) -> str | None:
    target = env.link_target("/etc/localtime")
    if target and "zoneinfo/" in target:
        return target.split("zoneinfo/", 1)[1]
    return env.read_str("/etc/timezone")


def _locale(env: ProbeEnv) -> str | None:
    for path in ("/etc/locale.conf", "/etc/default/locale"):
        text = env.read(path)
        if text:
            value = parse_os_release(text).get("LANG")
            if value:
                return value
    return env.runner.base_env.get("LANG") if env.live else None


def _systemd(env: ProbeEnv, unknown: dict[str, str]) -> tuple[str | None, str | None]:
    version = target = None
    res = env.run(["systemctl", "--version"])
    if res is not None and res.ok and res.stdout:
        match = re.match(r"systemd (\S+)", res.stdout)
        version = match.group(1) if match else None
    res = env.run(["systemctl", "get-default"])
    if res is not None and res.ok:
        target = res.stdout.strip() or None
    if version is None:
        unknown["systemd_version"] = "systemctl not available"
    return version, target


def _firewall(env: ProbeEnv, systemd: bool) -> tuple[str, ...]:
    active: list[str] = []
    if systemd:
        for unit in FIREWALL_UNITS:
            res = env.run(["systemctl", "is-active", unit])
            if res is not None and res.stdout.strip() == "active":
                active.append(unit)
    ufw = env.read("/etc/ufw/ufw.conf")
    if "ufw" not in active and ufw and re.search(r"^ENABLED=yes", ufw, re.MULTILINE):
        active.append("ufw (enabled in ufw.conf)")
    return tuple(active)


def _apparmor_profiles(
    env: ProbeEnv, software: SoftwareInfo, unknown: dict[str, str]
) -> int | None:
    if software.apparmor != "enabled":
        return None
    text = env.read("/sys/kernel/security/apparmor/profiles")
    if text is None:
        unknown["apparmor_profiles"] = "requires root (securityfs)"
        return None
    return len([ln for ln in text.splitlines() if ln.strip()])


def probe_os(
    env: ProbeEnv, software: SoftwareInfo | None = None, arch: str | None = None
) -> OsInfo:
    unknown: dict[str, str] = {}
    software = software or probe_software(env)
    fields = _os_release(env)
    tier = family = None
    if fields:
        distro = classify(fields)
        tier, family = distro.tier.value, distro.family.value
    else:
        unknown["os_release"] = "/etc/os-release and /usr/lib/os-release missing"
    cmdline = env.read_str("/proc/cmdline")
    init = env.read_str("/proc/1/comm")
    if init is None:
        unknown["init_system"] = "/proc/1/comm not readable"
    systemd_version = default_target = None
    if software.systemd:
        systemd_version, default_target = _systemd(env, unknown)
    pythons: dict[str, str] = {}
    for name in PYTHONS:
        res = env.run([name, "--version"])
        if res is not None and res.ok:
            pythons[name] = (res.stdout or res.stderr).strip().replace("Python ", "")
    manager = next((pm for pm in PACKAGE_MANAGERS if env.has_program(pm)), None)
    time_sync: dict[str, str] = {}
    res = env.run(["timedatectl", "show"])
    if res is not None and res.ok:
        kv = parse_kv(res.stdout, "=")
        time_sync = {k: kv[k] for k in ("NTP", "NTPSynchronized", "Timezone") if k in kv}
    else:
        unknown["time_sync"] = "timedatectl not available"
    sysctls = {name: v for name, path in SYSCTLS.items() if (v := env.read_str(path))}
    thp = _bracketed(env.read_str(THP))
    if thp:
        sysctls["transparent_hugepage"] = thp
    return OsInfo(
        os_release={k: fields[k] for k in OS_RELEASE_KEYS if k in fields},
        distribution_tier=tier,
        distribution_family=family,
        kernel_release=env.read_str("/proc/sys/kernel/osrelease"),
        kernel_version=env.read_str("/proc/sys/kernel/version"),
        kernel_cmdline=redact_cmdline(cmdline) if cmdline else None,
        arch=arch,
        init_system=init,
        systemd_version=systemd_version,
        default_target=default_target,
        libc=software.libc,
        libc_version=software.libc_version,
        python_versions=pythons,
        package_manager=manager,
        timezone=_timezone(env),
        locale=_locale(env),
        time_sync=time_sync,
        selinux=software.selinux,
        apparmor=software.apparmor,
        apparmor_profiles=_apparmor_profiles(env, software, unknown),
        firewall=_firewall(env, software.systemd),
        ai_modules={m: v for m, v in software.kernel_modules.items() if m in AI_MODULES},
        sysctls=sysctls,
        cgroup_version=cgroup_version(env),
        ulimits=_ulimits(env),
        unknown=unknown,
    )
