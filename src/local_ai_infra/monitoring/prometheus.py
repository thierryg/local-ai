"""Prometheus text exposition format 0.0.4: a small parser and a small renderer.

No dependency on ``prometheus_client``: the agent exports a handful of series and the
parser only needs the classic text format that vLLM, SGLang, llama.cpp and OVMS serve
(https://prometheus.io/docs/instrumenting/exposition_formats/). OpenMetrics-only syntax
(``# EOF``, exemplars) is tolerated: exemplars are ignored.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_NAME_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
_LABEL_NAME_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
LabelSet = tuple[tuple[str, str], ...]


# -- parsing ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Sample:
    name: str
    labels: Mapping[str, str]
    value: float
    timestamp_ms: int | None = None


@dataclass
class ParsedMetrics:
    samples: list[Sample] = field(default_factory=list)
    types: dict[str, str] = field(default_factory=dict)
    helps: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    """Malformed lines (line number and reason); parsing continues past them."""

    def by_name(self, name: str) -> list[Sample]:
        return [s for s in self.samples if s.name == name]


def parse_value(text: str) -> float:
    lowered = text.lower()
    if lowered in ("+inf", "inf"):
        return math.inf
    if lowered == "-inf":
        return -math.inf
    if lowered == "nan":
        return math.nan
    return float(text)


def _parse_labels(line: str, pos: int) -> tuple[dict[str, str], int]:
    """Parse ``{a="x",b="y"}`` starting at ``line[pos] == '{'``; return labels and end pos."""
    labels: dict[str, str] = {}
    pos += 1
    while True:
        while pos < len(line) and line[pos] in " \t,":
            pos += 1
        if pos >= len(line):
            raise ValueError("unterminated label set")
        if line[pos] == "}":
            return labels, pos + 1
        match = _LABEL_NAME_RE.match(line, pos)
        if not match:
            raise ValueError(f"bad label name at column {pos}")
        key = match.group(0)
        pos = match.end()
        while pos < len(line) and line[pos] == " ":
            pos += 1
        if line[pos : pos + 2] != '="':
            raise ValueError(f"expected '=\"' after label {key!r}")
        pos += 2
        chars: list[str] = []
        while True:
            if pos >= len(line):
                raise ValueError("unterminated label value")
            char = line[pos]
            if char == "\\" and pos + 1 < len(line):
                nxt = line[pos + 1]
                chars.append({"n": "\n", "\\": "\\", '"': '"'}.get(nxt, "\\" + nxt))
                pos += 2
                continue
            if char == '"':
                pos += 1
                break
            chars.append(char)
            pos += 1
        labels[key] = "".join(chars)


def parse_text(text: str) -> ParsedMetrics:
    result = ParsedMetrics()
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            parts = line.split(None, 3)
            if len(parts) >= 3 and parts[1] == "TYPE":
                result.types[parts[2]] = parts[3].strip() if len(parts) > 3 else "untyped"
            elif len(parts) >= 3 and parts[1] == "HELP":
                result.helps[parts[2]] = parts[3] if len(parts) > 3 else ""
            continue
        match = _NAME_RE.match(line)
        if not match:
            result.errors.append(f"line {number}: no metric name")
            continue
        try:
            result.samples.append(_parse_sample(line, match.group(0), match.end()))
        except (ValueError, IndexError) as exc:
            result.errors.append(f"line {number}: {exc}")
    return result


def _parse_sample(line: str, name: str, pos: int) -> Sample:
    labels: dict[str, str] = {}
    if pos < len(line) and line[pos] == "{":
        labels, pos = _parse_labels(line, pos)
    rest = line[pos:].split("#", 1)[0].split()  # drop OpenMetrics exemplars
    if not rest:
        raise ValueError("missing value")
    stamp = int(float(rest[1])) if len(rest) > 1 else None
    return Sample(name, labels, parse_value(rest[0]), stamp)


# -- rendering ------------------------------------------------------------------------------
def format_value(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    return repr(float(value))


def _escape_label(value: str) -> str:
    return value.replace("\\", r"\\").replace("\n", r"\n").replace('"', r"\"")


def _escape_help(value: str) -> str:
    return value.replace("\\", r"\\").replace("\n", r"\n")


def format_labels(labels: Mapping[str, str] | LabelSet) -> str:
    items = labels.items() if isinstance(labels, Mapping) else labels
    if not items:
        return ""
    return "{" + ",".join(f'{k}="{_escape_label(str(v))}"' for k, v in items) + "}"


@dataclass
class MetricFamily:
    name: str
    type: str
    help: str
    samples: list[tuple[str, LabelSet, float]] = field(default_factory=list)
    """``(suffix, labels, value)``; ``suffix`` is ``""``, ``_bucket``, ``_sum``, ``_count``..."""

    def add(self, labels: Mapping[str, str], value: float, suffix: str = "") -> None:
        self.samples.append((suffix, tuple(labels.items()), value))

    def render(self) -> str:
        lines = [f"# HELP {self.name} {_escape_help(self.help)}", f"# TYPE {self.name} {self.type}"]
        for suffix, labels, value in self.samples:
            lines.append(f"{self.name}{suffix}{format_labels(labels)} {format_value(value)}")
        return "\n".join(lines) + "\n"


def _key(label_names: Sequence[str], labels: Mapping[str, str]) -> LabelSet:
    if set(labels) != set(label_names):
        raise ValueError(f"labels {sorted(labels)} != declared {sorted(label_names)}")
    return tuple((n, str(labels[n])) for n in label_names)


class _Metric:
    type = "untyped"

    def __init__(self, name: str, help: str, label_names: Sequence[str] = ()) -> None:
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"invalid metric name {name!r}")
        self.name = name
        self.help = help
        self.label_names = tuple(label_names)
        self._lock = threading.Lock()

    def family(self) -> MetricFamily:
        raise NotImplementedError


_M = TypeVar("_M", bound=_Metric)


class Gauge(_Metric):
    type = "gauge"

    def __init__(self, name: str, help: str, label_names: Sequence[str] = ()) -> None:
        super().__init__(name, help, label_names)
        self._values: dict[LabelSet, float] = {}

    def set(self, labels: Mapping[str, str], value: float) -> None:
        with self._lock:
            self._values[_key(self.label_names, labels)] = float(value)

    def remove(self, labels: Mapping[str, str]) -> None:
        with self._lock:
            self._values.pop(_key(self.label_names, labels), None)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()

    def family(self) -> MetricFamily:
        with self._lock:
            return MetricFamily(
                self.name, self.type, self.help, [("", k, v) for k, v in self._values.items()]
            )


class Counter(Gauge):
    type = "counter"

    def __init__(self, name: str, help: str, label_names: Sequence[str] = ()) -> None:
        if not name.endswith("_total"):
            raise ValueError("counter names end with _total")
        super().__init__(name, help, label_names)

    def inc(self, labels: Mapping[str, str], amount: float = 1.0) -> None:
        if amount < 0:
            raise ValueError("counters only increase")
        key = _key(self.label_names, labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount


DEFAULT_LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)


class Histogram(_Metric):
    type = "histogram"

    def __init__(
        self,
        name: str,
        help: str,
        label_names: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_LATENCY_BUCKETS,
    ) -> None:
        super().__init__(name, help, label_names)
        self.buckets = tuple(sorted(buckets))
        self._data: dict[LabelSet, tuple[list[int], float, int]] = {}

    def observe(self, labels: Mapping[str, str], value: float) -> None:
        key = _key(self.label_names, labels)
        with self._lock:
            counts, total, count = self._data.get(key, ([0] * len(self.buckets), 0.0, 0))
            for i, bound in enumerate(self.buckets):
                if value <= bound:
                    counts[i] += 1
            self._data[key] = (counts, total + value, count + 1)

    def family(self) -> MetricFamily:
        fam = MetricFamily(self.name, self.type, self.help)
        with self._lock:
            for key, (counts, total, count) in self._data.items():
                for bound, cumulative in zip(self.buckets, counts, strict=True):
                    fam.samples.append(("_bucket", (*key, ("le", format_value(bound))), cumulative))
                fam.samples.append(("_bucket", (*key, ("le", "+Inf")), count))
                fam.samples.append(("_sum", key, total))
                fam.samples.append(("_count", key, count))
        return fam


class Registry:
    """Static metrics plus callbacks evaluated at scrape time (per-process attribution)."""

    def __init__(self) -> None:
        self._metrics: list[_Metric] = []
        self._callbacks: list[Callable[[], Iterable[MetricFamily]]] = []

    def register(self, metric: _M) -> _M:
        self._metrics.append(metric)
        return metric

    def add_callback(self, callback: Callable[[], Iterable[MetricFamily]]) -> None:
        self._callbacks.append(callback)

    def collect(self) -> list[MetricFamily]:
        families = [m.family() for m in self._metrics]
        for callback in self._callbacks:
            families.extend(callback())
        return families

    def render(self) -> str:
        return "".join(f.render() for f in self.collect())
