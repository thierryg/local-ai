"""Data types of the time subsystem (all JSON-serializable through ``to_dict``)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

CLIENTS: tuple[str, ...] = ("chrony", "timesyncd", "ntpd", "openntpd")
"""NTP clients that are detected. Only chrony and systemd-timesyncd are configured."""
MANAGED_CLIENTS: tuple[str, ...] = ("chrony", "timesyncd")


@dataclass(frozen=True)
class NtpSource:
    address: str
    state: str = ""
    """chrony: ``*`` selected, ``+`` combined, ``-`` not combined, ``?`` unreachable...;
    ntpq: tally code (``*`` system peer)."""
    stratum: int | None = None
    offset_ms: float | None = None
    selected: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class NtpSample:
    """Synchronization state reported by one client."""

    synchronized: bool | None = None
    offset_ms: float | None = None
    stratum: int | None = None
    source: str | None = None
    last_sync: float | None = None
    """UTC epoch seconds of the last successful update, when the client tells it."""
    poll_s: float | None = None
    leap: str | None = None
    sources: tuple[NtpSource, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["sources"] = [s.to_dict() for s in self.sources]
        return data


@dataclass(frozen=True)
class ClientInfo:
    name: str
    unit: str | None = None
    installed: bool = False
    active: bool = False
    enabled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HostTime:
    """Read-only observation of the host clock configuration."""

    timezone: str | None = None
    tz_source: str | None = None
    local_rtc: bool | None = None
    can_ntp: bool | None = None
    ntp_enabled: bool | None = None
    kernel_synchronized: bool | None = None
    systemd: bool = False
    clients: dict[str, ClientInfo] = field(default_factory=dict)
    active_client: str | None = None
    sample: NtpSample = field(default_factory=NtpSample)
    distro_id: str | None = None
    family: str | None = None
    tier: str | None = None

    @property
    def active_clients(self) -> list[str]:
        return [c.name for c in self.clients.values() if c.active]

    @property
    def synchronized(self) -> bool | None:
        if self.sample.synchronized is not None:
            return self.sample.synchronized
        return self.kernel_synchronized

    def to_dict(self) -> dict[str, Any]:
        return {
            "timezone": self.timezone,
            "tz_source": self.tz_source,
            "local_rtc": self.local_rtc,
            "can_ntp": self.can_ntp,
            "ntp_enabled": self.ntp_enabled,
            "kernel_synchronized": self.kernel_synchronized,
            "systemd": self.systemd,
            "clients": {k: v.to_dict() for k, v in self.clients.items()},
            "active_client": self.active_client,
            "sample": self.sample.to_dict(),
            "distro": {"id": self.distro_id, "family": self.family, "tier": self.tier},
        }


StepKind = Literal[
    "info",
    "set-timezone",
    "install-client",
    "disable-client",
    "write-config",
    "enable-client",
    "restart-client",
    "wait-sync",
]


@dataclass(frozen=True)
class PlannedTimeStep:
    kind: StepKind
    description: str
    details: dict[str, Any] = field(default_factory=dict)
    changes: bool = True
    """``False``: informational (already in the desired state, not managed, detect only)."""
    warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


CheckStatus = Literal["ok", "warn", "fail", "info"]


@dataclass(frozen=True)
class TimeCheck:
    name: str
    status: CheckStatus
    message: str
    hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


__all__ = [
    "CLIENTS",
    "MANAGED_CLIENTS",
    "ClientInfo",
    "HostTime",
    "NtpSample",
    "NtpSource",
    "PlannedTimeStep",
    "TimeCheck",
]
