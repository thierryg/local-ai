"""Live resource sampling: collectors (Strategy), a registry, snapshots and deltas.

Each :class:`Collector` takes a cheap *raw* sample (counters) and computes a *section*
(rates, percentages) from two raw samples and the elapsed time. The :class:`Sampler`
keeps the previous raw sample per collector, so a long-running caller (``--watch``, the
agent) pays one sample per tick, and a one-shot caller takes two samples ``interval`` apart.

Sources: psutil for what it covers (CPU times, memory, network counters, sockets,
processes, filesystems); :mod:`.procfs` for PSI, ``oom_kill`` and ``/proc/diskstats`` time
fields; :mod:`.gpu` for vendor bindings. The clock, the sleep function and the ``/proc`` and
``/sys`` roots are injected, so tests drive deltas deterministically.

Host-wide metrics are for the CLI. Prometheus gets host metrics from node_exporter
(decision D-04); the agent only exports the per-process/per-model join.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar, Generic, Protocol, TypeVar

import psutil

from local_ai_infra.monitoring import procfs
from local_ai_infra.monitoring.gpu import GpuProbe, GpuReport

R = TypeVar("R")


class Section(Protocol):
    def to_dict(self) -> dict[str, Any]: ...


class _AsDict:
    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = asdict(self)  # type: ignore[call-overload]
        return data


# -- per-tick shared state ----------------------------------------------------------------
@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str
    username: str | None
    cmdline: tuple[str, ...]
    cpu_seconds: float | None
    rss_bytes: int | None


_PROC_ATTRS = ["pid", "name", "username", "cmdline", "cpu_times", "memory_info"]


def _process_table() -> dict[int, ProcessInfo]:
    table: dict[int, ProcessInfo] = {}
    for proc in psutil.process_iter(_PROC_ATTRS, ad_value=None):
        info = proc.info
        times = info.get("cpu_times")
        mem = info.get("memory_info")
        table[int(info["pid"])] = ProcessInfo(
            pid=int(info["pid"]),
            name=str(info.get("name") or "?"),
            username=info.get("username"),
            cmdline=tuple(info.get("cmdline") or ()),
            cpu_seconds=(times.user + times.system) if times is not None else None,
            rss_bytes=int(mem.rss) if mem is not None else None,
        )
    return table


class Tick:
    """What collectors share during one sampling instant (process table, GPU read)."""

    def __init__(
        self,
        *,
        proc_root: Path,
        sys_root: Path,
        now: float,
        gpu_probe: GpuProbe | None,
        process_reader: Callable[[], dict[int, ProcessInfo]] = _process_table,
        model_store: Path | None = None,
    ) -> None:
        self.proc_root = proc_root
        self.sys_root = sys_root
        self.now = now
        self.model_store = model_store
        self._gpu_probe = gpu_probe
        self._process_reader = process_reader

    @cached_property
    def processes(self) -> dict[int, ProcessInfo]:
        return self._process_reader()

    @cached_property
    def gpu(self) -> GpuReport:
        if self._gpu_probe is None:
            return GpuReport(None, reasons=["GPU sampling disabled"])
        return self._gpu_probe.read()


def _rate(cur: float, prev: float, elapsed: float | None) -> float | None:
    if elapsed is None or elapsed <= 0:
        return None
    return max(cur - prev, 0) / elapsed


class Collector(ABC, Generic[R]):
    """One resource family. ``sample`` must be cheap; ``compute`` must be pure."""

    name: ClassVar[str]

    @abstractmethod
    def sample(self, tick: Tick) -> R: ...

    @abstractmethod
    def compute(self, prev: R | None, cur: R, elapsed: float | None) -> Section: ...


# -- CPU ------------------------------------------------------------------------------------
@dataclass
class CpuSection(_AsDict):
    logical_cores: int
    total_percent: float | None
    per_core_percent: list[float] | None
    load_average: tuple[float, float, float] | None
    pressure: dict[str, Any] | None


@dataclass(frozen=True)
class _CpuRaw:
    per_core: tuple[tuple[float, float], ...]  # (busy, total) seconds per core
    load: tuple[float, float, float] | None
    pressure: procfs.Pressure | None


class CpuCollector(Collector[_CpuRaw]):
    name = "cpu"

    def sample(self, tick: Tick) -> _CpuRaw:
        cores = []
        for t in psutil.cpu_times(percpu=True):
            values = t._asdict()
            # guest/guest_nice are already included in user/nice on Linux.
            total = sum(v for k, v in values.items() if k not in ("guest", "guest_nice"))
            idle = values.get("idle", 0.0) + values.get("iowait", 0.0)
            cores.append((total - idle, total))
        try:
            load: tuple[float, float, float] | None = tuple(psutil.getloadavg())  # type: ignore[assignment]
        except OSError:
            load = None
        return _CpuRaw(
            tuple(cores), load, procfs.read_pressure(tick.proc_root / "pressure" / "cpu")
        )

    def compute(self, prev: _CpuRaw | None, cur: _CpuRaw, elapsed: float | None) -> CpuSection:
        per_core: list[float] | None = None
        total: float | None = None
        if prev is not None and len(prev.per_core) == len(cur.per_core):
            per_core = []
            busy_sum = total_sum = 0.0
            for (b1, t1), (b0, t0) in zip(cur.per_core, prev.per_core, strict=True):
                d_total, d_busy = t1 - t0, max(b1 - b0, 0.0)
                per_core.append(round(100.0 * d_busy / d_total, 1) if d_total > 0 else 0.0)
                busy_sum += d_busy
                total_sum += d_total
            total = round(100.0 * busy_sum / total_sum, 1) if total_sum > 0 else 0.0
        return CpuSection(
            logical_cores=len(cur.per_core),
            total_percent=total,
            per_core_percent=per_core,
            load_average=cur.load,
            pressure=cur.pressure.to_dict() if cur.pressure else None,
        )


# -- memory -----------------------------------------------------------------------------------
@dataclass
class MemorySection(_AsDict):
    total_bytes: int
    available_bytes: int
    used_bytes: int
    percent: float
    swap_total_bytes: int
    swap_used_bytes: int
    swap_percent: float
    swap_in_bytes_per_second: float | None
    swap_out_bytes_per_second: float | None
    oom_kills_total: int | None
    oom_kills_since_last_sample: int | None
    pressure: dict[str, Any] | None


@dataclass(frozen=True)
class _MemRaw:
    vm: Any
    swap: Any
    oom_kills: int | None
    pressure: procfs.Pressure | None


class MemoryCollector(Collector[_MemRaw]):
    name = "memory"

    def sample(self, tick: Tick) -> _MemRaw:
        vmstat = procfs.read_vmstat(tick.proc_root / "vmstat")
        return _MemRaw(
            psutil.virtual_memory(),
            psutil.swap_memory(),
            vmstat.get("oom_kill"),
            procfs.read_pressure(tick.proc_root / "pressure" / "memory"),
        )

    def compute(self, prev: _MemRaw | None, cur: _MemRaw, elapsed: float | None) -> MemorySection:
        sin = sout = None
        oom_delta = None
        if prev is not None:
            sin = _rate(cur.swap.sin, prev.swap.sin, elapsed)
            sout = _rate(cur.swap.sout, prev.swap.sout, elapsed)
            if cur.oom_kills is not None and prev.oom_kills is not None:
                oom_delta = max(cur.oom_kills - prev.oom_kills, 0)
        return MemorySection(
            total_bytes=int(cur.vm.total),
            available_bytes=int(cur.vm.available),
            used_bytes=int(cur.vm.total - cur.vm.available),
            percent=float(cur.vm.percent),
            swap_total_bytes=int(cur.swap.total),
            swap_used_bytes=int(cur.swap.used),
            swap_percent=float(cur.swap.percent),
            swap_in_bytes_per_second=sin,
            swap_out_bytes_per_second=sout,
            oom_kills_total=cur.oom_kills,
            oom_kills_since_last_sample=oom_delta,
            pressure=cur.pressure.to_dict() if cur.pressure else None,
        )


# -- disk I/O --------------------------------------------------------------------------------
@dataclass
class DiskRate:
    device: str
    read_bytes_per_second: float | None
    write_bytes_per_second: float | None
    read_iops: float | None
    write_iops: float | None
    await_ms: float | None
    """Mean time per completed I/O over the interval (queue + service), like iostat."""
    utilization_percent: float | None
    in_flight: int


@dataclass
class DiskSection(_AsDict):
    devices: list[DiskRate]
    pressure: dict[str, Any] | None


@dataclass(frozen=True)
class _DiskRaw:
    stats: Mapping[str, procfs.DiskCounters]
    pressure: procfs.Pressure | None


_VIRTUAL_DISK_PREFIXES = ("loop", "ram", "fd", "sr")


class DiskIoCollector(Collector[_DiskRaw]):
    name = "disk"

    def sample(self, tick: Tick) -> _DiskRaw:
        stats = procfs.read_diskstats(tick.proc_root / "diskstats")
        kept = {
            name: c
            for name, c in stats.items()
            if not name.startswith(_VIRTUAL_DISK_PREFIXES)
            and not (tick.sys_root / "class" / "block" / name / "partition").exists()
        }
        return _DiskRaw(kept, procfs.read_pressure(tick.proc_root / "pressure" / "io"))

    def compute(self, prev: _DiskRaw | None, cur: _DiskRaw, elapsed: float | None) -> DiskSection:
        devices = []
        for name, c in sorted(cur.stats.items()):
            p = prev.stats.get(name) if prev is not None else None
            if p is None or elapsed is None or elapsed <= 0:
                devices.append(DiskRate(name, None, None, None, None, None, None, c.in_flight))
                continue
            ios = (c.reads - p.reads) + (c.writes - p.writes)
            io_ms = (c.read_ms - p.read_ms) + (c.write_ms - p.write_ms)
            devices.append(
                DiskRate(
                    device=name,
                    read_bytes_per_second=_rate(
                        c.read_sectors * procfs.SECTOR_BYTES,
                        p.read_sectors * procfs.SECTOR_BYTES,
                        elapsed,
                    ),
                    write_bytes_per_second=_rate(
                        c.write_sectors * procfs.SECTOR_BYTES,
                        p.write_sectors * procfs.SECTOR_BYTES,
                        elapsed,
                    ),
                    read_iops=_rate(c.reads, p.reads, elapsed),
                    write_iops=_rate(c.writes, p.writes, elapsed),
                    await_ms=round(io_ms / ios, 3) if ios > 0 else 0.0,
                    utilization_percent=min(
                        100.0, 100.0 * max(c.io_ms - p.io_ms, 0) / (elapsed * 1000.0)
                    ),
                    in_flight=c.in_flight,
                )
            )
        return DiskSection(devices, cur.pressure.to_dict() if cur.pressure else None)


# -- network ---------------------------------------------------------------------------------
@dataclass
class NicRate:
    interface: str
    rx_bytes_per_second: float | None
    tx_bytes_per_second: float | None
    rx_packets_per_second: float | None
    tx_packets_per_second: float | None
    rx_errors_total: int
    tx_errors_total: int
    rx_drops_total: int
    tx_drops_total: int
    rx_errors_delta: int | None
    tx_errors_delta: int | None
    rx_drops_delta: int | None
    tx_drops_delta: int | None


@dataclass
class NetworkSection(_AsDict):
    interfaces: list[NicRate]
    tcp_states: dict[str, int]
    udp_sockets: int | None
    connections_error: str | None = None


@dataclass(frozen=True)
class _NetRaw:
    nics: Mapping[str, Any]
    tcp_states: dict[str, int]
    udp: int | None
    error: str | None


class NetworkCollector(Collector[_NetRaw]):
    name = "network"

    def sample(self, tick: Tick) -> _NetRaw:
        nics = psutil.net_io_counters(pernic=True)
        states: dict[str, int] = {}
        udp: int | None = None
        error = None
        try:
            for conn in psutil.net_connections(kind="tcp"):
                states[conn.status] = states.get(conn.status, 0) + 1
            udp = len(psutil.net_connections(kind="udp"))
        except (psutil.AccessDenied, PermissionError) as exc:
            error = f"socket table not readable: {exc}"
        return _NetRaw(dict(nics), dict(sorted(states.items())), udp, error)

    def compute(self, prev: _NetRaw | None, cur: _NetRaw, elapsed: float | None) -> NetworkSection:
        out = []
        for name, c in sorted(cur.nics.items()):
            p = prev.nics.get(name) if prev is not None else None

            def rate(attr: str, c: Any = c, p: Any = p) -> float | None:
                return _rate(getattr(c, attr), getattr(p, attr), elapsed) if p else None

            def delta(attr: str, c: Any = c, p: Any = p) -> int | None:
                return max(getattr(c, attr) - getattr(p, attr), 0) if p else None

            out.append(
                NicRate(
                    interface=name,
                    rx_bytes_per_second=rate("bytes_recv"),
                    tx_bytes_per_second=rate("bytes_sent"),
                    rx_packets_per_second=rate("packets_recv"),
                    tx_packets_per_second=rate("packets_sent"),
                    rx_errors_total=int(c.errin),
                    tx_errors_total=int(c.errout),
                    rx_drops_total=int(c.dropin),
                    tx_drops_total=int(c.dropout),
                    rx_errors_delta=delta("errin"),
                    tx_errors_delta=delta("errout"),
                    rx_drops_delta=delta("dropin"),
                    tx_drops_delta=delta("dropout"),
                )
            )
        return NetworkSection(out, cur.tcp_states, cur.udp, cur.error)


# -- filesystems ----------------------------------------------------------------------------
@dataclass
class FsUsage:
    mountpoint: str
    device: str
    fstype: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    percent: float
    holds_model_store: bool


@dataclass
class FilesystemSection(_AsDict):
    model_store: str | None
    filesystems: list[FsUsage]


_PSEUDO_FS = {"squashfs", "tmpfs", "devtmpfs", "overlay", "proc", "sysfs", "iso9660"}


def _existing_ancestor(path: Path) -> Path:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return Path("/")


class FilesystemCollector(Collector[FilesystemSection]):
    name = "filesystems"

    def sample(self, tick: Tick) -> FilesystemSection:
        parts = [p for p in psutil.disk_partitions(all=False) if p.fstype.lower() not in _PSEUDO_FS]
        store = _existing_ancestor(tick.model_store) if tick.model_store else None
        store_mount = None
        if store is not None:
            matches = [p.mountpoint for p in parts if _is_under(store, Path(p.mountpoint))]
            store_mount = max(matches, key=len) if matches else None
        result: list[FsUsage] = []
        seen: set[str] = set()
        for part in parts:
            if part.device in seen:
                continue
            seen.add(part.device)
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            result.append(
                FsUsage(
                    part.mountpoint,
                    part.device,
                    part.fstype,
                    int(usage.total),
                    int(usage.used),
                    int(usage.free),
                    float(usage.percent),
                    part.mountpoint == store_mount,
                )
            )
        if store is not None and store_mount is None:
            usage = psutil.disk_usage(str(store))
            result.append(
                FsUsage(
                    str(store),
                    "?",
                    "?",
                    int(usage.total),
                    int(usage.used),
                    int(usage.free),
                    float(usage.percent),
                    True,
                )
            )
        return FilesystemSection(str(tick.model_store) if tick.model_store else None, result)

    def compute(
        self, prev: FilesystemSection | None, cur: FilesystemSection, elapsed: float | None
    ) -> FilesystemSection:
        return cur


def _is_under(path: Path, mount: Path) -> bool:
    return path == mount or mount in path.parents


# -- processes ----------------------------------------------------------------------------
@dataclass
class ProcessSummary:
    pid: int
    name: str
    user: str | None
    cpu_percent: float | None
    """Percent of ONE core (like top): 200 = two cores busy."""
    rss_bytes: int | None


def _cpu_percent(
    cur: ProcessInfo, prev: Mapping[int, ProcessInfo] | None, elapsed: float | None
) -> float | None:
    if prev is None or elapsed is None or elapsed <= 0 or cur.cpu_seconds is None:
        return None
    before = prev.get(cur.pid)
    if before is None or before.cpu_seconds is None or before.name != cur.name:
        return None
    return round(100.0 * max(cur.cpu_seconds - before.cpu_seconds, 0.0) / elapsed, 1)


@dataclass
class ProcessesSection(_AsDict):
    count: int
    top_cpu: list[ProcessSummary]
    top_rss: list[ProcessSummary]


class ProcessCollector(Collector[Mapping[int, ProcessInfo]]):
    name = "processes"

    def __init__(self, top: int = 10) -> None:
        self.top = top

    def sample(self, tick: Tick) -> Mapping[int, ProcessInfo]:
        return tick.processes

    def compute(
        self,
        prev: Mapping[int, ProcessInfo] | None,
        cur: Mapping[int, ProcessInfo],
        elapsed: float | None,
    ) -> ProcessesSection:
        rows = [
            ProcessSummary(p.pid, p.name, p.username, _cpu_percent(p, prev, elapsed), p.rss_bytes)
            for p in cur.values()
        ]
        by_cpu = sorted(rows, key=lambda r: (r.cpu_percent or 0.0, r.rss_bytes or 0), reverse=True)
        by_rss = sorted(rows, key=lambda r: r.rss_bytes or 0, reverse=True)
        return ProcessesSection(len(rows), by_cpu[: self.top], by_rss[: self.top])


# -- inference runtime processes ----------------------------------------------------------
def match_runtime(proc: ProcessInfo) -> str | None:
    """Return the runtime a process belongs to, from its name and argv (no /proc reads)."""
    name = proc.name
    argv0 = proc.cmdline[0].rsplit("/", 1)[-1] if proc.cmdline else ""
    joined = " ".join(proc.cmdline)
    if name == "llama-server" or argv0 == "llama-server":
        return "llama.cpp"
    if name == "ollama" or argv0 == "ollama":
        return "ollama"
    if name.startswith("VLLM::") or "vllm.entrypoints" in joined:
        return "vllm"
    if argv0 == "vllm" or (len(proc.cmdline) > 1 and proc.cmdline[1].endswith("/vllm")):
        return "vllm"
    if "sglang.launch_server" in joined:
        return "sglang"
    if name == "ovms" or argv0 == "ovms":
        return "ovms"
    return None


_MODEL_FLAGS = ("--alias", "-a", "--served-model-name", "--model", "-m", "--model-path")


def model_from_cmdline(cmdline: Sequence[str]) -> str | None:
    """Best-effort model label from a runtime command line (per-model attribution).

    Order of preference: served alias (``--alias``, ``--served-model-name``), then the model
    argument (``--model``/``-m``/``--model-path``, or ``vllm serve <model>``). Filesystem
    paths are reduced to their last component; repository ids are kept whole.
    """
    args = list(cmdline)
    if args and args[0].rsplit("/", 1)[-1].startswith("python"):
        # Drop the interpreter and its own options: in ``python -m vllm...`` -m is a module.
        for index, arg in enumerate(args[1:], start=1):
            if arg == "-m":
                args = args[index + 2 :]
                break
            if not arg.startswith("-"):
                args = args[index + 1 :]
                break
        else:
            args = []
    found: dict[str, str] = {}
    for i, arg in enumerate(args):
        flag, eq, value = arg.partition("=")
        if flag in _MODEL_FLAGS:
            if not eq and i + 1 < len(args):
                value = args[i + 1]
            if value and flag not in found:
                found[flag] = value
    for flag in _MODEL_FLAGS:
        if flag in found:
            value = found[flag].rstrip("/")
            if value.startswith(("/", "./", "../", "~")):  # a path, not a repo id
                value = value.rsplit("/", 1)[-1]
            return value or None
    if "serve" in args:
        index = args.index("serve")
        if index + 1 < len(args) and not args[index + 1].startswith("-"):
            return args[index + 1].rstrip("/") or None
    return None


@dataclass
class RuntimeProcess:
    runtime: str
    pid: int
    name: str
    model: str | None
    cpu_percent: float | None
    rss_bytes: int | None
    gpu_memory_bytes: int | None


@dataclass
class RuntimesSection(_AsDict):
    processes: list[RuntimeProcess]
    gpu_attribution: bool
    """False when no GPU backend is available: ``gpu_memory_bytes`` is then unknown."""


@dataclass(frozen=True)
class _RuntimeRaw:
    processes: Mapping[int, ProcessInfo]
    gpu: GpuReport


class RuntimeProcessCollector(Collector[_RuntimeRaw]):
    name = "runtimes"

    def sample(self, tick: Tick) -> _RuntimeRaw:
        procs = {pid: p for pid, p in tick.processes.items() if match_runtime(p)}
        return _RuntimeRaw(procs, tick.gpu)

    def compute(
        self, prev: _RuntimeRaw | None, cur: _RuntimeRaw, elapsed: float | None
    ) -> RuntimesSection:
        gpu_mem = cur.gpu.process_memory() if cur.gpu.available else None
        before = prev.processes if prev is not None else None
        rows = [
            RuntimeProcess(
                runtime=match_runtime(p) or "?",
                pid=p.pid,
                name=p.name,
                model=model_from_cmdline(p.cmdline),
                cpu_percent=_cpu_percent(p, before, elapsed),
                rss_bytes=p.rss_bytes,
                gpu_memory_bytes=(gpu_mem.get(p.pid, 0) if gpu_mem is not None else None),
            )
            for p in sorted(cur.processes.values(), key=lambda p: p.pid)
        ]
        return RuntimesSection(rows, gpu_mem is not None)


class GpuCollector(Collector[GpuReport]):
    name = "gpu"

    def sample(self, tick: Tick) -> GpuReport:
        return tick.gpu

    def compute(self, prev: GpuReport | None, cur: GpuReport, elapsed: float | None) -> GpuReport:
        return cur


# -- registry ----------------------------------------------------------------------------------
COLLECTORS: dict[str, Callable[[], Collector[Any]]] = {
    CpuCollector.name: CpuCollector,
    MemoryCollector.name: MemoryCollector,
    DiskIoCollector.name: DiskIoCollector,
    NetworkCollector.name: NetworkCollector,
    FilesystemCollector.name: FilesystemCollector,
    ProcessCollector.name: ProcessCollector,
    RuntimeProcessCollector.name: RuntimeProcessCollector,
    GpuCollector.name: GpuCollector,
}
"""Collector factories by section name (``local-ai monitoring <command>`` picks a subset)."""

PRESETS: dict[str, tuple[str, ...]] = {
    "resources": ("cpu", "memory", "processes"),
    "gpu": ("gpu", "runtimes"),
    "network": ("network",),
    "storage": ("disk", "filesystems"),
    "all": tuple(COLLECTORS),
}


def build_collectors(names: Iterable[str]) -> list[Collector[Any]]:
    unknown = [n for n in names if n not in COLLECTORS]
    if unknown:
        raise KeyError(f"unknown collector(s): {', '.join(unknown)}")
    return [COLLECTORS[n]() for n in names]


# -- snapshots ------------------------------------------------------------------------------
@dataclass
class Snapshot:
    timestamp: float
    """Wall-clock time (UNIX epoch seconds)."""
    interval_seconds: float | None
    """Time between the two raw samples the rates were computed from (None = no rates)."""
    sections: dict[str, Section] = field(default_factory=dict)

    def get(self, name: str, kind: type[R]) -> R | None:
        value = self.sections.get(name)
        return value if isinstance(value, kind) else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "interval_seconds": self.interval_seconds,
            **{name: section.to_dict() for name, section in self.sections.items()},
        }


class Sampler:
    def __init__(
        self,
        collectors: Sequence[Collector[Any]],
        *,
        proc_root: Path = Path("/proc"),
        sys_root: Path = Path("/sys"),
        model_store: Path | None = None,
        gpu_probe: GpuProbe | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        process_reader: Callable[[], dict[int, ProcessInfo]] = _process_table,
    ) -> None:
        self.collectors = list(collectors)
        self.proc_root = proc_root
        self.sys_root = sys_root
        self.model_store = model_store
        self.gpu_probe = gpu_probe
        self.clock = clock
        self.wall_clock = wall_clock
        self.sleep = sleep
        self.process_reader = process_reader
        self._previous: dict[str, Any] = {}
        self._previous_time: float | None = None

    def _tick(self, now: float) -> Tick:
        return Tick(
            proc_root=self.proc_root,
            sys_root=self.sys_root,
            now=now,
            gpu_probe=self.gpu_probe,
            process_reader=self.process_reader,
            model_store=self.model_store,
        )

    def sample(self) -> Snapshot:
        """Take one raw sample and compute sections against the previous one (if any)."""
        now = self.clock()
        tick = self._tick(now)
        elapsed = None if self._previous_time is None else now - self._previous_time
        snapshot = Snapshot(self.wall_clock(), elapsed)
        current: dict[str, Any] = {}
        for collector in self.collectors:
            raw = collector.sample(tick)
            current[collector.name] = raw
            snapshot.sections[collector.name] = collector.compute(
                self._previous.get(collector.name), raw, elapsed
            )
        self._previous, self._previous_time = current, now
        return snapshot

    def snapshot(self, interval: float = 0.5) -> Snapshot:
        """Return a snapshot with rates: primes a first sample when there is none yet."""
        if self._previous_time is None:
            self.sample()
            self.sleep(interval)
        return self.sample()

    def close(self) -> None:
        if self.gpu_probe is not None:
            self.gpu_probe.close()
