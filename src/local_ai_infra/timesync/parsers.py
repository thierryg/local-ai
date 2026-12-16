"""Pure parsers of the time tools' output (fixtures: ``tests/fixtures/time/``).

* ``timedatectl show`` / ``systemctl show``: ``Key=value`` lines;
* ``timedatectl timesync-status`` (systemd-timesyncd, human-readable ``Key: value``);
* ``chronyc -n tracking`` and ``chronyc -n sources``;
* ``ntpq -pn`` (ntpd and ntpsec);
* ``chrony.conf`` directives that decide where a drop-in can be written.

Formats checked against systemd 255-257, chrony 4.3-4.6 and ntpsec 1.2 (2026-12-15).
Unknown or missing fields give ``None``, never an exception: the output of a tool is
untrusted input for a status page.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from local_ai_infra.timesync.model import NtpSample, NtpSource

_DURATION_PART = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(ns|us|µs|ms|min|s|h|d|m)\b")
_UNIT_SECONDS = {
    "ns": 1e-9,
    "us": 1e-6,
    "µs": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "min": 60.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}


def parse_kv(text: str) -> dict[str, str]:
    """``Key=value`` lines (``timedatectl show``, ``systemctl show``)."""
    data: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key and key.replace("_", "").isalnum():
            data[key] = value.strip()
    return data


def yes_no(value: str | None) -> bool | None:
    if value is None:
        return None
    if value.strip().lower() in ("yes", "true", "1"):
        return True
    if value.strip().lower() in ("no", "false", "0"):
        return False
    return None


def parse_duration(text: str | None) -> float | None:
    """Seconds of a systemd-style duration: ``-312us``, ``1.284ms``, ``34min 8s``, ``+2ms``."""
    if not text:
        return None
    parts = _DURATION_PART.findall(text.strip())
    if not parts:
        return None
    sign = -1.0 if text.strip().startswith("-") else 1.0
    total = sum(abs(float(n)) * _UNIT_SECONDS[u] for n, u in parts)
    return sign * total


def _ms(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds * 1000.0, 6)


def _int(text: str | None) -> int | None:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return None


def _colon_fields(text: str) -> dict[str, str]:
    data: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip():
            data[key.strip().lower()] = value.strip()
    return data


# -- systemd-timesyncd ------------------------------------------------------------------------
def parse_timesync_status(text: str) -> NtpSample:
    """``timedatectl timesync-status``. ``synchronized`` is left ``None``: the authoritative
    flag is ``NTPSynchronized`` of ``timedatectl show`` (the caller combines both)."""
    fields = _colon_fields(text)
    server = fields.get("server")
    source = None
    if server:
        match = re.match(r"^(\S+)(?:\s+\((.+)\))?", server)
        if match:
            address, name = match.group(1), match.group(2)
            if address.lower() == "n/a":  # no server contacted yet
                source = None
            else:
                source = f"{name} ({address})" if name and name != address else address
    stratum = _int(fields.get("stratum"))
    poll = fields.get("poll interval")
    return NtpSample(
        synchronized=None,
        offset_ms=_ms(parse_duration(fields.get("offset"))),
        stratum=stratum if stratum else None,
        source=source,
        poll_s=parse_duration(poll.split("(")[0]) if poll else None,
        leap=fields.get("leap"),
    )


# -- chrony -----------------------------------------------------------------------------------
def parse_chronyc_tracking(text: str) -> NtpSample:
    """``chronyc -n tracking``. Offset sign convention: positive = local clock ahead
    ("fast of NTP time")."""
    fields = _colon_fields(text)
    ref = fields.get("reference id", "")
    match = re.match(r"^([0-9A-Fa-f]{8})\s*(?:\((.*)\))?", ref)
    ref_id = match.group(1) if match else ""
    ref_name = (match.group(2) or "").strip() if match else ""
    stratum = _int(fields.get("stratum"))
    leap = fields.get("leap status")
    offset_ms: float | None = None
    system = re.match(r"^([0-9.]+)\s+seconds\s+(fast|slow)", fields.get("system time", ""))
    if system:
        value = float(system.group(1)) * 1000.0
        offset_ms = round(value if system.group(2) == "fast" else -value, 6)
    last_sync: float | None = None
    ref_time = fields.get("ref time (utc)")
    if ref_time:
        try:
            moment = dt.datetime.strptime(ref_time, "%a %b %d %H:%M:%S %Y").replace(tzinfo=dt.UTC)
            last_sync = moment.timestamp() if moment.year > 1970 else None
        except ValueError:
            last_sync = None
    synced = bool(ref_id) and ref_id != "00000000" and bool(stratum) and leap is not None
    if leap and "not synchronised" in leap.lower():
        synced = False
    if not fields:
        return NtpSample()
    return NtpSample(
        synchronized=synced,
        offset_ms=offset_ms if synced else None,
        stratum=stratum if stratum else None,
        source=(ref_name or ref_id) if synced else None,
        last_sync=last_sync,
        poll_s=parse_duration((fields.get("update interval") or "").replace("seconds", "s")),
        leap=leap,
    )


_SOURCE_LINE = re.compile(
    r"^([\^=#])([*+\-?x~])\s+(\S+)\s+(\d+)\s+-?\d+\s+[0-7]+\s+\S+\s+([+-]?[0-9.]+)(ns|us|ms|s)\["
)


def parse_chronyc_sources(text: str) -> list[NtpSource]:
    """``chronyc -n sources``: one entry per ``^``/``=``/``#`` line (offset: adjusted value)."""
    out: list[NtpSource] = []
    for line in text.splitlines():
        match = _SOURCE_LINE.match(line.strip())
        if not match:
            continue
        _mode, state, address, stratum, value, unit = match.groups()
        offset = float(value) * _UNIT_SECONDS[unit] * 1000.0
        out.append(
            NtpSource(
                address=address,
                state=state,
                stratum=int(stratum),
                offset_ms=round(offset, 6),
                selected=state == "*",
            )
        )
    return out


# -- ntpd / ntpsec ----------------------------------------------------------------------------
def _when_seconds(text: str) -> float | None:
    match = re.match(r"^(\d+)([mhd]?)$", text.strip())
    if not match:
        return None
    return float(match.group(1)) * {"": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]


def parse_ntpq_peers(text: str, *, now: float | None = None) -> NtpSample:
    """``ntpq -pn``. Synchronized when a system peer (``*``, or ``o`` for PPS) exists."""
    sources: list[NtpSource] = []
    chosen: NtpSource | None = None
    chosen_when: float | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith(("remote", "=")):
            continue
        tally = raw[0] if raw[0] in "*o+-#x.  " else " "
        columns = raw[1:].split()
        if len(columns) < 10:
            continue
        try:
            stratum = int(columns[2])
            offset = float(columns[8])
        except ValueError:
            continue
        source = NtpSource(
            address=columns[0],
            state=tally.strip(),
            stratum=stratum,
            offset_ms=offset,
            selected=tally in "*o",
        )
        sources.append(source)
        if source.selected and chosen is None:
            chosen, chosen_when = source, _when_seconds(columns[4])
    if not sources:
        return NtpSample()
    last = (now - chosen_when) if (now is not None and chosen_when is not None) else None
    return NtpSample(
        synchronized=chosen is not None,
        offset_ms=chosen.offset_ms if chosen else None,
        stratum=chosen.stratum if chosen else None,
        source=chosen.address if chosen else None,
        last_sync=last,
        sources=tuple(sources),
    )


# -- chrony.conf ------------------------------------------------------------------------------
@dataclass
class ChronyDirectives:
    confdirs: list[str] = field(default_factory=list)
    includes: list[str] = field(default_factory=list)
    sourcedirs: list[str] = field(default_factory=list)
    servers: list[str] = field(default_factory=list)


def parse_chrony_conf(text: str) -> ChronyDirectives:
    """Directives are case-insensitive; ``#``, ``%``, ``;`` and ``!`` start a comment."""
    out = ChronyDirectives()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#%;!":
            continue
        words = line.split()
        name, args = words[0].lower(), words[1:]
        if name == "confdir":
            out.confdirs.extend(args)
        elif name == "include" and args:
            out.includes.append(args[0])
        elif name == "sourcedir":
            out.sourcedirs.extend(args)
        elif name in ("server", "pool", "peer") and args:
            out.servers.append(args[0])
    return out


__all__ = [
    "ChronyDirectives",
    "parse_chrony_conf",
    "parse_chronyc_sources",
    "parse_chronyc_tracking",
    "parse_duration",
    "parse_kv",
    "parse_ntpq_peers",
    "parse_timesync_status",
    "yes_no",
]
