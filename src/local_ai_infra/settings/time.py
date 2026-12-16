"""Time synchronization and time zone settings (``time:`` section).

See ``docs/administration/time.md``. Every value is validated here because some of them end
up in system configuration files (NTP drop-ins): a server name can never carry a space, a
newline or a directive of its own.
"""

from __future__ import annotations

import re
from ipaddress import ip_address
from typing import Literal

from pydantic import Field, field_validator

from local_ai_infra.settings.base import StrictModel

MAX_SERVERS = 16
_LABEL = r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
HOSTNAME_RE = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*\.?$")
ZONE_RE = re.compile(r"^[A-Za-z0-9_+-]{1,32}(?:/[A-Za-z0-9_+-]{1,32}){0,2}$")


def validate_server(value: str) -> str:
    """An NTP server: a DNS host name (RFC 1123) or an IPv4/IPv6 address. Nothing else."""
    text = str(value).strip()
    if not text or len(text) > 253 or "%" in text:
        raise ValueError(f"invalid NTP server: {value!r}")
    try:
        address = ip_address(text)
    except ValueError:
        if HOSTNAME_RE.match(text) and not text.replace(".", "").isdigit():
            return text.lower().rstrip(".")
        raise ValueError(f"invalid NTP server (host name or IP address): {value!r}") from None
    return str(address)


def validate_servers(values: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    out: list[str] = []
    for value in values:
        server = validate_server(value)
        if server not in out:
            out.append(server)
    if len(out) > MAX_SERVERS:
        raise ValueError(f"at most {MAX_SERVERS} NTP servers")
    return tuple(out)


def validate_zone(value: str) -> str:
    """An IANA time zone name known to this system (``zoneinfo.available_timezones()``)."""
    from local_ai_infra.timesync.zones import is_valid_zone  # noqa: PLC0415 - avoid a cycle

    text = str(value)
    if not ZONE_RE.match(text) or ".." in text or not is_valid_zone(text):
        raise ValueError(f"unknown time zone {value!r} (IANA name, e.g. Europe/Paris or UTC)")
    return text


class NtpSettings(StrictModel):
    enabled: bool = True
    """Manage time synchronization (client choice, servers, enabling). ``false`` leaves the
    host's NTP configuration untouched (status and warnings are still reported)."""
    servers: tuple[str, ...] = ()
    """NTP servers (host names or addresses). Empty = the distribution's defaults (pool)."""
    client: Literal["auto", "chrony", "timesyncd"] = "auto"
    """``auto``: keep the active client, else the one the distribution ships (chrony on
    EL/SUSE, systemd-timesyncd on Debian/Ubuntu/Arch); chrony is installed only when no
    client exists."""
    max_offset_ms: float = Field(default=100.0, gt=0, le=3_600_000)
    """Warning threshold of the clock offset (doctor, console, chat badge)."""

    @field_validator("servers", mode="before")
    @classmethod
    def _servers(cls, value: object) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            value = [v for v in re.split(r"[\s,]+", value) if v]
        if not isinstance(value, list | tuple):
            raise TypeError("servers: a list of host names or addresses")
        return validate_servers([str(v) for v in value])


class TimeSettings(StrictModel):
    timezone: str | None = None
    """IANA time zone of the host (``Europe/Paris``). ``None`` = keep the current one."""
    ntp: NtpSettings = NtpSettings()
    display: Literal["server", "browser"] = "server"
    """How the web UIs render timestamps: in the server time zone, or converted by the
    browser to the viewer's time zone."""

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        return validate_zone(value)


__all__ = [
    "MAX_SERVERS",
    "NtpSettings",
    "TimeSettings",
    "validate_server",
    "validate_servers",
    "validate_zone",
]
