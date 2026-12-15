"""Parsers for the few kernel interfaces psutil does not cover.

* ``/proc/pressure/{cpu,memory,io}``: Pressure Stall Information (kernel >= 4.20, CONFIG_PSI).
* ``/proc/vmstat``: ``oom_kill`` counter (kernel >= 4.13).
* ``/proc/diskstats``: per-device counters, including the time fields psutil drops
  (``ms_io`` for utilization, ``ms_read``/``ms_write`` for the await approximation).

Every function takes the file path (resolved under :class:`~local_ai_infra.core.paths.Paths`)
so tests feed fake files from ``fake_root``. Missing files return ``None``/empty values:
the kernel may lack the feature, which is not an error.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SECTOR_BYTES = 512
"""/proc/diskstats counts 512-byte sectors regardless of the device block size."""


@dataclass(frozen=True)
class PressureLine:
    avg10: float
    avg60: float
    avg300: float
    total_us: int


@dataclass(frozen=True)
class Pressure:
    """PSI of one resource. ``full`` is absent for CPU on kernels < 5.13."""

    some: PressureLine
    full: PressureLine | None

    def to_dict(self) -> dict[str, Any]:
        return {"some": asdict(self.some), "full": asdict(self.full) if self.full else None}


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii", errors="replace")
    except (FileNotFoundError, PermissionError, NotADirectoryError):
        return None
    except OSError:  # e.g. EOPNOTSUPP on /proc/pressure/* when PSI is disabled at boot
        return None


def parse_pressure(text: str) -> Pressure | None:
    lines: dict[str, PressureLine] = {}
    for raw in text.splitlines():
        kind, _, rest = raw.partition(" ")
        fields = dict(item.split("=", 1) for item in rest.split() if "=" in item)
        try:
            lines[kind] = PressureLine(
                float(fields["avg10"]),
                float(fields["avg60"]),
                float(fields["avg300"]),
                int(fields["total"]),
            )
        except (KeyError, ValueError):
            continue
    if "some" not in lines:
        return None
    return Pressure(lines["some"], lines.get("full"))


def read_pressure(path: Path) -> Pressure | None:
    text = _read(path)
    return parse_pressure(text) if text is not None else None


def read_vmstat(path: Path) -> dict[str, int]:
    text = _read(path)
    result: dict[str, int] = {}
    if text is None:
        return result
    for raw in text.splitlines():
        parts = raw.split()
        if len(parts) == 2 and parts[1].lstrip("-").isdigit():
            result[parts[0]] = int(parts[1])
    return result


@dataclass(frozen=True)
class DiskCounters:
    name: str
    reads: int
    read_sectors: int
    read_ms: int
    writes: int
    write_sectors: int
    write_ms: int
    in_flight: int
    io_ms: int


def parse_diskstats(text: str) -> dict[str, DiskCounters]:
    """Parse ``/proc/diskstats`` (14, 18 or 20 fields depending on the kernel)."""
    result: dict[str, DiskCounters] = {}
    for raw in text.splitlines():
        parts = raw.split()
        if len(parts) < 14:
            continue
        try:
            values = [int(v) for v in parts[3:14]]
        except ValueError:
            continue
        result[parts[2]] = DiskCounters(
            name=parts[2],
            reads=values[0],
            read_sectors=values[2],
            read_ms=values[3],
            writes=values[4],
            write_sectors=values[6],
            write_ms=values[7],
            in_flight=values[8],
            io_ms=values[9],
        )
    return result


def read_diskstats(path: Path) -> dict[str, DiskCounters]:
    text = _read(path)
    return parse_diskstats(text) if text is not None else {}
