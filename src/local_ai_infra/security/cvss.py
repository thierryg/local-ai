"""CVSS parsing and severity.

* CVSS v3.0/v3.1: the base score is **computed** from the vector with the formulas of the
  FIRST specification (https://www.first.org/cvss/v3.1/specification-document §7.1 and
  Appendix A ``Roundup``), so a vector without a score is still usable.
* CVSS v4.0: the base score depends on the MacroVector lookup table of the specification;
  we do not re-implement it. The score published by the source of record (CNA, CISA-ADP,
  NVD, GitHub) is used, and the vector is kept for display.
* Qualitative ratings follow the FIRST table shared by v3.x and v4.0:
  None 0.0, Low 0.1-3.9, Medium 4.0-6.9, High 7.0-8.9, Critical 9.0-10.0.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum


class Severity(IntEnum):
    UNKNOWN = 0
    NONE = 1
    LOW = 2
    MEDIUM = 3
    HIGH = 4
    CRITICAL = 5

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def parse(cls, text: str | None) -> Severity:
        """Map labels of every source (``moderate``, ``important``, ``negligible``...)."""
        if not text:
            return cls.UNKNOWN
        key = text.strip().lower()
        aliases = {
            "moderate": cls.MEDIUM,
            "important": cls.HIGH,
            "negligible": cls.LOW,
            "unimportant": cls.LOW,
            "untriaged": cls.UNKNOWN,
            "not yet assigned": cls.UNKNOWN,
            "informational": cls.NONE,
        }
        if key in aliases:
            return aliases[key]
        try:
            return cls[key.upper()]
        except KeyError:
            return cls.UNKNOWN


def severity_from_score(score: float | None) -> Severity:
    if score is None:
        return Severity.UNKNOWN
    if score == 0:
        return Severity.NONE
    if score < 4.0:
        return Severity.LOW
    if score < 7.0:
        return Severity.MEDIUM
    if score < 9.0:
        return Severity.HIGH
    return Severity.CRITICAL


@dataclass(frozen=True)
class Cvss:
    version: str
    vector: str
    score: float | None
    source: str = ""

    @property
    def severity(self) -> Severity:
        return severity_from_score(self.score)

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "vector": self.vector,
            "score": self.score,
            "severity": self.severity.label,
            "source": self.source,
        }


def _roundup(value: float) -> float:
    """CVSS v3.1 Appendix A: smallest number, to one decimal, >= value."""
    as_int = round(value * 100000)
    if as_int % 10000 == 0:
        return as_int / 100000.0
    return (math.floor(as_int / 10000) + 1) / 10.0


_V3 = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "UI": {"N": 0.85, "R": 0.62},
    "C": {"H": 0.56, "L": 0.22, "N": 0.0},
}


def parse_vector(vector: str) -> tuple[str, dict[str, str]]:
    """``CVSS:3.1/AV:N/...`` -> (``3.1``, {metric: value})."""
    parts = vector.strip().split("/")
    if not parts or not parts[0].upper().startswith("CVSS:"):
        raise ValueError(f"not a CVSS vector: {vector!r}")
    version = parts[0].split(":", 1)[1]
    metrics: dict[str, str] = {}
    for part in parts[1:]:
        key, sep, value = part.partition(":")
        if not sep:
            raise ValueError(f"malformed CVSS metric {part!r}")
        metrics[key.upper()] = value.upper()
    return version, metrics


def v3_base_score(vector: str) -> float:
    version, m = parse_vector(vector)
    if not version.startswith("3"):
        raise ValueError(f"not a CVSS v3 vector: {vector!r}")
    try:
        scope_changed = m["S"] == "C"
        pr = {"N": 0.85, "L": 0.68 if scope_changed else 0.62, "H": 0.5 if scope_changed else 0.27}[
            m["PR"]
        ]
        iss = 1 - ((1 - _V3["C"][m["C"]]) * (1 - _V3["C"][m["I"]]) * (1 - _V3["C"][m["A"]]))
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if scope_changed else 6.42 * iss
        exploitability = 8.22 * _V3["AV"][m["AV"]] * _V3["AC"][m["AC"]] * pr * _V3["UI"][m["UI"]]
    except KeyError as exc:
        raise ValueError(f"incomplete CVSS v3 vector {vector!r}: {exc}") from exc
    if impact <= 0:
        return 0.0
    if scope_changed:
        return _roundup(min(1.08 * (impact + exploitability), 10))
    return _roundup(min(impact + exploitability, 10))


def from_vector(vector: str, score: float | None = None, source: str = "") -> Cvss:
    """Build a :class:`Cvss`; compute the v3 score when the source omitted it."""
    version, _ = parse_vector(vector)
    if score is None and version.startswith("3"):
        score = v3_base_score(vector)
    return Cvss(version, vector, score, source)


def best(entries: list[Cvss]) -> Cvss | None:
    """Prefer v4 over v3.1 over v3.0 (newest standard), then the highest score."""

    def key(c: Cvss) -> tuple[float, float]:
        try:
            ver = float(c.version)
        except ValueError:
            ver = 0.0
        return (ver, c.score if c.score is not None else -1.0)

    scored = [c for c in entries if c.score is not None]
    return max(scored, key=key) if scored else None
