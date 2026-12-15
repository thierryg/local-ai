"""Memory probe: ``/proc/meminfo``, PSI (``/proc/pressure``) and the cgroup memory limit."""

from __future__ import annotations

import re

from local_ai_infra.hardware.hostfs import ProbeEnv, parse_kv
from local_ai_infra.hardware.model import DimmInfo, MemoryInfo, PressureInfo

CGROUP_FS = "/sys/fs/cgroup"


def _kib(fields: dict[str, str], key: str) -> int | None:
    value = fields.get(key)
    if value is None:
        return None
    parts = value.split()
    try:
        number = int(parts[0])
    except (IndexError, ValueError):
        return None
    return number * 1024 if len(parts) > 1 and parts[1] == "kB" else number


def parse_pressure(text: str) -> PressureInfo:
    values: dict[str, float] = {}
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        match = re.search(r"avg60=([0-9.]+)", rest)
        if match:
            values[kind] = float(match.group(1))
    return PressureInfo(values.get("some"), values.get("full"))


def cgroup_version(env: ProbeEnv) -> str | None:
    if env.exists(f"{CGROUP_FS}/cgroup.controllers"):
        return "v2"
    if env.exists(f"{CGROUP_FS}/unified/cgroup.controllers"):
        return "hybrid"
    if env.exists(f"{CGROUP_FS}/memory"):
        return "v1"
    return None


def _cgroup_limit(env: ProbeEnv, version: str | None) -> tuple[int | None, str | None]:
    """(most restrictive memory.max along the cgroup path, reason-if-unknown)."""
    if version != "v2":
        return None, "memory.max is only read on cgroup v2"
    text = env.read("/proc/self/cgroup")
    if text is None:
        return None, "/proc/self/cgroup not readable"
    path = None
    for line in text.splitlines():
        if line.startswith("0::"):
            path = line[3:].strip()
    if path is None:
        return None, "no cgroup v2 entry in /proc/self/cgroup"
    limit: int | None = None
    parts = [p for p in path.split("/") if p]
    for depth in range(len(parts), 0, -1):
        value = env.read_str(f"{CGROUP_FS}/{'/'.join(parts[:depth])}/memory.max")
        if value is None or value == "max":
            continue
        try:
            number = int(value)
        except ValueError:
            continue
        limit = number if limit is None else min(limit, number)
    return limit, None


EDAC_MC = "/sys/devices/system/edac/mc"


def _opt(fields: dict[str, str], key: str) -> str | None:
    value = fields.get(key)
    return None if value in (None, "", "Unknown", "Not Specified") else value


def parse_dmidecode_memory(text: str) -> tuple[list[DimmInfo], str | None]:
    """(populated DIMMs, array ECC type) from ``dmidecode -t memory``. Serials are dropped."""
    dimms: list[DimmInfo] = []
    ecc: str | None = None
    for block in re.split(r"\n\s*\n", text):
        lines = block.strip().splitlines()
        if not lines:
            continue
        header = next((ln.strip() for ln in lines if not ln.startswith(("\t", " ", "Handle"))), "")
        fields: dict[str, str] = {}
        for line in lines:
            key, found, value = line.strip().partition(":")
            if found:
                fields[key.strip()] = value.strip()
        if header == "Physical Memory Array":
            ecc = fields.get("Error Correction Type") or ecc
        elif header == "Memory Device":
            size = fields.get("Size", "")
            if not size or size.startswith(("No Module", "Not Installed", "0")):
                continue
            dimms.append(
                DimmInfo(
                    locator=fields.get("Locator", "?"),
                    size=size,
                    type=_opt(fields, "Type"),
                    speed=_opt(fields, "Speed"),
                    configured_speed=_opt(fields, "Configured Memory Speed")
                    or _opt(fields, "Configured Clock Speed"),
                    manufacturer=_opt(fields, "Manufacturer"),
                    part_number=_opt(fields, "Part Number"),
                )
            )
    return dimms, ecc


def _mts(value: str | None) -> int | None:
    match = re.match(r"(\d+)\s*MT/s", value or "")
    return int(match.group(1)) if match else None


def _dimms(env: ProbeEnv) -> tuple[tuple[DimmInfo, ...], str, str | None]:
    """(DIMMs, source, ECC type)."""
    if not env.is_root:
        return (), "requires root", None
    if not env.has_program("dmidecode"):
        return (), "unavailable: install dmidecode", None
    res = env.run(["dmidecode", "-t", "memory"])
    if res is None or not res.ok:
        return (), "unavailable: dmidecode failed", None
    dimms, ecc = parse_dmidecode_memory(res.stdout)
    return tuple(dimms), "dmidecode", ecc


def _edac(env: ProbeEnv) -> str:
    """ECC as reported by the kernel EDAC subsystem (mode per DIMM, error counters)."""
    controllers = [n for n in env.listdir(EDAC_MC) if re.fullmatch(r"mc\d+", n)]
    if not controllers:
        if env.exists("/sys/devices/system/edac"):
            return "no EDAC memory controller registered (ECC not reported)"
        return "EDAC not available"
    modes: set[str] = set()
    ce = ue = 0
    for mc in controllers:
        base = f"{EDAC_MC}/{mc}"
        ce += env.read_int(f"{base}/ce_count") or 0
        ue += env.read_int(f"{base}/ue_count") or 0
        for dimm in env.listdir(base):
            if dimm.startswith(("dimm", "rank")):
                mode = env.read_str(f"{base}/{dimm}/dimm_edac_mode")
                if mode:
                    modes.add(mode)
    mode_text = ", ".join(sorted(modes)) or "mode not reported"
    return (
        f"EDAC: {len(controllers)} controller(s), ECC mode {mode_text}, "
        f"corrected={ce} uncorrected={ue}"
    )


def probe_memory(env: ProbeEnv) -> MemoryInfo:
    unknown: dict[str, str] = {}
    text = env.read("/proc/meminfo")
    fields = parse_kv(text) if text else {}
    if not fields:
        unknown["meminfo"] = "/proc/meminfo not readable"
    pressure: dict[str, PressureInfo] = {}
    for resource in ("cpu", "memory", "io"):
        psi = env.read(f"/proc/pressure/{resource}")
        if psi is not None:
            pressure[resource] = parse_pressure(psi)
    if not pressure:
        unknown["pressure"] = "PSI not available (kernel < 4.20 or psi=0 on the command line)"
    version = cgroup_version(env)
    if version is None:
        unknown["cgroup_version"] = f"{CGROUP_FS} not mounted"
    limit, reason = _cgroup_limit(env, version)
    if reason:
        unknown["cgroup_memory_max_bytes"] = reason
    hp_size = _kib(fields, "Hugepagesize")
    dimms, source, dmi_ecc = _dimms(env)
    ecc = _edac(env)
    if dmi_ecc:
        ecc = f"{dmi_ecc} (SMBIOS); {ecc}"
    speeds = [s for d in dimms if (s := _mts(d.configured_speed or d.speed))]
    return MemoryInfo(
        total_bytes=_kib(fields, "MemTotal"),
        available_bytes=_kib(fields, "MemAvailable"),
        swap_total_bytes=_kib(fields, "SwapTotal"),
        swap_free_bytes=_kib(fields, "SwapFree"),
        hugepages_total=_kib(fields, "HugePages_Total"),
        hugepages_free=_kib(fields, "HugePages_Free"),
        hugepage_size_bytes=hp_size,
        cgroup_version=version,
        cgroup_memory_max_bytes=limit,
        pressure=pressure,
        unknown=unknown,
        dimms=dimms,
        dimm_source=source,
        ecc=ecc,
        memory_speed_mts=max(speeds) if speeds else None,
    )
