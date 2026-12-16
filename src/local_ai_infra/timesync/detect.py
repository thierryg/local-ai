"""Read-only detection: time zone, NTP client in use, synchronization state, RTC mode.

Every probe is a non-mutating command with a short timeout (``check=False``): a missing
tool or a failing D-Bus call gives "unknown", never an exception. Paths go through
``ctx.paths.host`` so tests run against a fake root.
"""

from __future__ import annotations

import contextlib
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.timesync import parsers
from local_ai_infra.timesync.model import CLIENTS, ClientInfo, HostTime, NtpSample
from local_ai_infra.timesync.zones import is_valid_zone

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.distributions import Distribution

PROBE_TIMEOUT = 10.0
CLIENT_UNITS: dict[str, tuple[str, ...]] = {
    "chrony": ("chronyd.service", "chrony.service"),
    "timesyncd": ("systemd-timesyncd.service",),
    "ntpd": ("ntpd.service", "ntp.service", "ntpsec.service"),
    "openntpd": ("openntpd.service",),
}
CLIENT_BINARIES: dict[str, tuple[str, ...]] = {
    "chrony": ("chronyd", "chronyc"),
    "timesyncd": (),
    "ntpd": ("ntpd",),
    "openntpd": ("ntpctl",),
}
TIMESYNCD_CLOCK = "/var/lib/systemd/timesync/clock"
"""Touched by systemd-timesyncd at every synchronization (its mtime = last sync)."""


def _probe(ctx: AppContext, argv: list[str]) -> str | None:
    try:
        result = ctx.cmd.run(argv, mutating=False, check=False, timeout=PROBE_TIMEOUT)
    except LocalAIError:
        return None
    return result.stdout if result.ok else None


def distribution(ctx: AppContext) -> Distribution | None:
    from local_ai_infra.distributions import detect_distribution  # noqa: PLC0415

    try:
        return detect_distribution(ctx.paths.os_release)
    except (LocalAIError, OSError):
        return None


# -- time zone ---------------------------------------------------------------------------------
def zone_from_link(target: str) -> str | None:
    marker = "zoneinfo/"
    if marker not in target:
        return None
    zone = target.split(marker, 1)[1].removeprefix("posix/").removeprefix("right/")
    return zone if is_valid_zone(zone) else None


def timezone_from_files(ctx: AppContext) -> tuple[str | None, str | None]:
    """``/etc/localtime`` symbolic link target, else the first line of ``/etc/timezone``."""
    localtime = ctx.paths.host("/etc/localtime")
    with contextlib.suppress(OSError):
        zone = zone_from_link(os.readlink(localtime))
        if zone:
            return zone, "/etc/localtime"
    with contextlib.suppress(OSError, UnicodeDecodeError):
        first = ctx.paths.host("/etc/timezone").read_text("utf-8").strip().splitlines()
        if first and is_valid_zone(first[0].strip()):
            return first[0].strip(), "/etc/timezone"
    return None, None


def timedatectl_show(ctx: AppContext) -> dict[str, str]:
    if not ctx.cmd.which("timedatectl"):
        return {}
    out = _probe(ctx, ["timedatectl", "show"])
    return parsers.parse_kv(out) if out else {}


# -- clients -----------------------------------------------------------------------------------
def unit_properties(ctx: AppContext, unit: str) -> dict[str, str]:
    out = _probe(
        ctx,
        ["systemctl", "show", unit, "-p", "Id", "-p", "LoadState", "-p", "ActiveState",
         "-p", "UnitFileState"],
    )  # fmt: skip
    return parsers.parse_kv(out) if out else {}


def detect_clients(ctx: AppContext, *, systemd: bool) -> dict[str, ClientInfo]:
    found: dict[str, ClientInfo] = {}
    for name in CLIENTS:
        info = ClientInfo(name)
        if systemd:
            for unit in CLIENT_UNITS[name]:
                props = unit_properties(ctx, unit)
                if props.get("LoadState") != "loaded":
                    continue
                info = ClientInfo(
                    name,
                    unit=props.get("Id") or unit,
                    installed=True,
                    active=props.get("ActiveState") in ("active", "activating", "reloading"),
                    enabled=props.get("UnitFileState") in ("enabled", "enabled-runtime", "alias"),
                )
                if info.active:
                    break
        else:  # OpenRC and friends (Alpine, tier 3): presence only, activity by query.
            installed = any(ctx.cmd.which(b) for b in CLIENT_BINARIES[name])
            active = False
            if installed and name == "chrony":
                active = _probe(ctx, ["chronyc", "-n", "tracking"]) is not None
            info = ClientInfo(name, installed=installed, active=active)
        found[name] = info
    return found


def _active_client(clients: dict[str, ClientInfo]) -> str | None:
    for name in CLIENTS:
        if clients.get(name) and clients[name].active:
            return name
    return None


# -- synchronization --------------------------------------------------------------------------
def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def read_sample(ctx: AppContext, client: str | None, timedatectl: dict[str, str]) -> NtpSample:
    """Synchronization details from the client's own tool."""
    kernel = parsers.yes_no(timedatectl.get("NTPSynchronized"))
    if client == "chrony" and ctx.cmd.which("chronyc"):
        tracking = _probe(ctx, ["chronyc", "-n", "tracking"])
        sample = parsers.parse_chronyc_tracking(tracking or "")
        sources = _probe(ctx, ["chronyc", "-n", "sources"])
        if sources:
            parsed = tuple(parsers.parse_chronyc_sources(sources))
            sample = replace(sample, sources=parsed)
        return sample
    if client == "timesyncd" and ctx.cmd.which("timedatectl"):
        status = parsers.parse_timesync_status(
            _probe(ctx, ["timedatectl", "timesync-status"]) or ""
        )
        return replace(
            status, synchronized=kernel, last_sync=_mtime(ctx.paths.host(TIMESYNCD_CLOCK))
        )
    if client == "ntpd" and ctx.cmd.which("ntpq"):
        return parsers.parse_ntpq_peers(_probe(ctx, ["ntpq", "-pn"]) or "", now=time.time())
    return NtpSample(synchronized=kernel)


def probe_host(ctx: AppContext) -> HostTime:
    """Everything the status page, the doctor and the planner need (read-only)."""
    systemd = bool(ctx.cmd.which("systemctl"))
    show = timedatectl_show(ctx)
    zone = show.get("Timezone") or None
    source = "timedatectl" if zone else None
    if zone and not is_valid_zone(zone):
        zone = None
    if zone is None:
        zone, source = timezone_from_files(ctx)
    clients = detect_clients(ctx, systemd=systemd)
    active = _active_client(clients)
    distro = distribution(ctx)
    return HostTime(
        timezone=zone,
        tz_source=source,
        local_rtc=parsers.yes_no(show.get("LocalRTC")),
        can_ntp=parsers.yes_no(show.get("CanNTP")),
        ntp_enabled=parsers.yes_no(show.get("NTP")),
        kernel_synchronized=parsers.yes_no(show.get("NTPSynchronized")),
        systemd=systemd,
        clients=clients,
        active_client=active,
        sample=read_sample(ctx, active, show),
        distro_id=distro.id if distro else None,
        family=distro.family.value if distro else None,
        tier=distro.tier.value if distro else None,
    )


__all__ = [
    "CLIENT_UNITS",
    "distribution",
    "probe_host",
    "read_sample",
    "timedatectl_show",
    "timezone_from_files",
    "unit_properties",
    "zone_from_link",
]
