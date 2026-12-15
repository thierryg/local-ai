"""Live sampling: /proc parsers, collectors, deltas, snapshots (no host access)."""

from __future__ import annotations

import json
from collections import namedtuple
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from local_ai_infra.monitoring import procfs
from local_ai_infra.monitoring.collectors import (
    PRESETS,
    CpuSection,
    DiskSection,
    FilesystemSection,
    MemorySection,
    NetworkSection,
    ProcessesSection,
    ProcessInfo,
    RuntimesSection,
    Sampler,
    build_collectors,
    match_runtime,
    model_from_cmdline,
)
from local_ai_infra.monitoring.gpu import GpuDevice, GpuProbe, GpuProcess, GpuReport

CpuTimes = namedtuple("CpuTimes", "user nice system idle iowait irq softirq steal guest guest_nice")
NetIO = namedtuple(
    "NetIO", "bytes_sent bytes_recv packets_sent packets_recv errin errout dropin dropout"
)
Partition = namedtuple("Partition", "device mountpoint fstype opts")
Usage = namedtuple("Usage", "total used free percent")

PSI = (
    "some avg10=1.50 avg60=0.50 avg300=0.10 total=123456\n"
    "full avg10=0.20 avg60=0.10 avg300=0.00 total=789\n"
)
DISKSTATS_0 = (
    " 259 0 nvme0n1 100 0 2000 50 200 0 4000 150 0 100 200 0 0 0 0 0 0\n"
    " 259 1 nvme0n1p1 10 0 20 5 20 0 40 15 0 10 20\n"
    "   7 0 loop0 29 0 84 8 0 0 0 0 0 10 8 0 0 0 0\n"
)
DISKSTATS_1 = (
    " 259 0 nvme0n1 300 0 6000 150 400 0 8000 250 2 600 500 0 0 0 0 0 0\n"
    " 259 1 nvme0n1p1 10 0 20 5 20 0 40 15 0 10 20\n"
    "   7 0 loop0 29 0 84 8 0 0 0 0 0 10 8 0 0 0 0\n"
)


class Clock:
    def __init__(self, *values: float) -> None:
        self._values: Iterator[float] = iter(values)

    def __call__(self) -> float:
        return next(self._values)


# -- procfs ---------------------------------------------------------------------------------
def test_parse_pressure_some_and_full() -> None:
    pressure = procfs.parse_pressure(PSI)
    assert pressure is not None
    assert pressure.some.avg10 == 1.5
    assert pressure.some.total_us == 123456
    assert pressure.full is not None
    assert pressure.full.avg60 == 0.1
    assert pressure.to_dict()["full"]["total_us"] == 789


def test_parse_pressure_cpu_without_full_and_garbage() -> None:
    pressure = procfs.parse_pressure("some avg10=0.00 avg60=0.00 avg300=0.00 total=5\n")
    assert pressure is not None
    assert pressure.full is None
    assert procfs.parse_pressure("garbage\n") is None


def test_missing_files_are_not_errors(tmp_path: Path) -> None:
    assert procfs.read_pressure(tmp_path / "nope") is None
    assert procfs.read_vmstat(tmp_path / "nope") == {}
    assert procfs.read_diskstats(tmp_path / "nope") == {}


def test_read_vmstat(tmp_path: Path) -> None:
    (tmp_path / "vmstat").write_text("nr_free_pages 10\noom_kill 4\nbad line here\n")
    assert procfs.read_vmstat(tmp_path / "vmstat") == {"nr_free_pages": 10, "oom_kill": 4}


def test_parse_diskstats_variants() -> None:
    stats = procfs.parse_diskstats(DISKSTATS_0 + "short line\n 8 0 sda x y z 1 2 3 4 5 6 7 8\n")
    assert set(stats) == {"nvme0n1", "nvme0n1p1", "loop0"}
    disk = stats["nvme0n1"]
    assert (disk.reads, disk.read_sectors, disk.read_ms) == (100, 2000, 50)
    assert (disk.writes, disk.write_sectors, disk.write_ms, disk.io_ms) == (200, 4000, 150, 100)


# -- collectors ---------------------------------------------------------------------------------
@pytest.fixture
def host(fake_root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Fake /proc, /sys and psutil; ``state['step']`` selects the first or second sample."""
    proc = fake_root / "proc"
    (proc / "pressure").mkdir(parents=True)
    for name in ("cpu", "memory", "io"):
        (proc / "pressure" / name).write_text(PSI)
    (proc / "vmstat").write_text("oom_kill 3\n")
    (proc / "diskstats").write_text(DISKSTATS_0)
    part = fake_root / "sys" / "class" / "block" / "nvme0n1p1"
    part.mkdir(parents=True)
    (part / "partition").write_text("1\n")
    state: dict[str, Any] = {"step": 0, "proc": proc}

    def cpu_times(percpu: bool = False) -> list[CpuTimes]:
        if state["step"] == 0:
            return [
                CpuTimes(10, 0, 10, 80, 0, 0, 0, 0, 0, 0),
                CpuTimes(0, 0, 0, 100, 0, 0, 0, 0, 0, 0),
            ]
        return [
            CpuTimes(40, 0, 20, 140, 0, 0, 0, 0, 0, 0),  # +40 busy / +100 total = 40 %
            CpuTimes(0, 0, 0, 150, 50, 0, 0, 0, 0, 0),  # only idle + iowait = 0 %
        ]

    def virtual_memory() -> Any:
        return SimpleNamespace(total=16 * 2**30, available=6 * 2**30, percent=62.5)

    def swap_memory() -> Any:
        sin = 0 if state["step"] == 0 else 4096
        return SimpleNamespace(total=2**30, used=2**20, percent=0.1, sin=sin, sout=0)

    def net_io_counters(pernic: bool = False) -> dict[str, NetIO]:
        if state["step"] == 0:
            return {"eth0": NetIO(1000, 2000, 10, 20, 0, 0, 1, 0)}
        return {
            "eth0": NetIO(3000, 6000, 30, 60, 0, 1, 3, 0),
            "wg0": NetIO(5, 5, 1, 1, 0, 0, 0, 0),
        }

    def net_connections(kind: str = "inet") -> list[Any]:
        if kind == "tcp":
            return [SimpleNamespace(status="ESTABLISHED")] * 3 + [SimpleNamespace(status="LISTEN")]
        return [SimpleNamespace(status="NONE")] * 2

    monkeypatch.setattr(psutil, "cpu_times", cpu_times)
    monkeypatch.setattr(psutil, "getloadavg", lambda: (1.0, 0.5, 0.25))
    monkeypatch.setattr(psutil, "virtual_memory", virtual_memory)
    monkeypatch.setattr(psutil, "swap_memory", swap_memory)
    monkeypatch.setattr(psutil, "net_io_counters", net_io_counters)
    monkeypatch.setattr(psutil, "net_connections", net_connections)
    monkeypatch.setattr(
        psutil,
        "disk_partitions",
        lambda all=False: [
            Partition("/dev/nvme0n1p2", "/", "ext4", "rw"),
            Partition("/dev/nvme0n1p3", "/var/lib", "xfs", "rw"),
            Partition("/dev/loop1", "/snap/x", "squashfs", "ro"),
        ],
    )
    monkeypatch.setattr(psutil, "disk_usage", lambda p: Usage(1000, 250, 750, 25.0))
    return state


def _procs(step: int) -> dict[int, ProcessInfo]:
    cpu = 0.0 if step == 0 else 1.0
    return {
        1: ProcessInfo(1, "systemd", "root", ("/sbin/init",), 5.0, 10_000),
        42: ProcessInfo(
            42,
            "llama-server",
            "local-ai",
            ("/opt/llama-server", "-m", "/models/qwen3-8b-q4_k_m.gguf", "--port", "9931"),
            10.0 + cpu,
            8 * 2**30,
        ),
        77: ProcessInfo(
            77,
            "python3",
            "u",
            ("python3", "-m", "vllm.entrypoints.openai.api_server"),
            1.0 + 2 * cpu,
            2**30,
        ),
    }


def _sampler(host: dict[str, Any], names: tuple[str, ...], fake_root: Path, **kw: Any) -> Sampler:
    def reader() -> dict[int, ProcessInfo]:
        return _procs(host["step"])

    return Sampler(
        build_collectors(names),
        proc_root=fake_root / "proc",
        sys_root=fake_root / "sys",
        clock=Clock(100.0, 102.0),
        wall_clock=lambda: 1_765_000_000.0,
        sleep=lambda s: host.__setitem__("step", 1),
        process_reader=reader,
        **kw,
    )


def test_snapshot_computes_rates_between_two_samples(  # noqa: PLR0915 - one scenario
    host: dict[str, Any], fake_root: Path
) -> None:
    store = fake_root / "var" / "lib" / "models"
    sampler = _sampler(host, PRESETS["all"], fake_root, model_store=store)

    def second_disk(_: float) -> None:
        host["step"] = 1
        (host["proc"] / "diskstats").write_text(DISKSTATS_1)
        (host["proc"] / "vmstat").write_text("oom_kill 5\n")

    sampler.sleep = second_disk
    snap = sampler.snapshot(interval=2.0)
    assert snap.interval_seconds == 2.0

    cpu = snap.get("cpu", CpuSection)
    assert cpu is not None
    assert cpu.per_core_percent == [40.0, 0.0]
    assert cpu.total_percent == 20.0
    assert cpu.load_average == (1.0, 0.5, 0.25)
    assert cpu.pressure is not None
    assert cpu.pressure["some"]["avg10"] == 1.5

    mem = snap.get("memory", MemorySection)
    assert mem is not None
    assert mem.used_bytes == 10 * 2**30
    assert mem.swap_in_bytes_per_second == 2048.0
    assert (mem.oom_kills_total, mem.oom_kills_since_last_sample) == (5, 2)

    disk = snap.get("disk", DiskSection)
    assert disk is not None
    assert [d.device for d in disk.devices] == ["nvme0n1"]  # loop and partition filtered
    nvme = disk.devices[0]
    assert nvme.read_bytes_per_second == (6000 - 2000) * 512 / 2.0
    assert nvme.write_iops == 100.0
    assert nvme.await_ms == pytest.approx(200 / 400)  # (100+100 ms) / (200+200 I/Os)
    assert nvme.utilization_percent == 25.0  # 500 ms busy over 2000 ms
    assert nvme.in_flight == 2

    net = snap.get("network", NetworkSection)
    assert net is not None
    eth0, wg0 = net.interfaces
    assert (eth0.rx_bytes_per_second, eth0.tx_bytes_per_second) == (2000.0, 1000.0)
    assert eth0.rx_packets_per_second == 20.0
    assert (eth0.tx_errors_delta, eth0.rx_drops_delta) == (1, 2)
    assert wg0.rx_bytes_per_second is None  # appeared between samples
    assert net.tcp_states == {"ESTABLISHED": 3, "LISTEN": 1}
    assert net.udp_sockets == 2

    fs = snap.get("filesystems", FilesystemSection)
    assert fs is not None
    assert [f.mountpoint for f in fs.filesystems] == ["/", "/var/lib"]  # squashfs dropped

    procs = snap.get("processes", ProcessesSection)
    assert procs is not None
    assert procs.top_cpu[0].pid == 77
    assert procs.top_cpu[0].cpu_percent == 100.0  # 2 s CPU over 2 s
    assert procs.top_rss[0].pid == 42

    runtimes = snap.get("runtimes", RuntimesSection)
    assert runtimes is not None
    assert [(p.runtime, p.model) for p in runtimes.processes] == [
        ("llama.cpp", "qwen3-8b-q4_k_m.gguf"),
        ("vllm", None),
    ]
    assert runtimes.gpu_attribution is False
    assert runtimes.processes[0].gpu_memory_bytes is None

    gpu = snap.get("gpu", GpuReport)
    assert gpu is not None
    assert not gpu.available

    data = json.loads(json.dumps(snap.to_dict()))
    assert set(data) >= {"timestamp", "interval_seconds", "cpu", "memory", "disk", "gpu"}


def test_first_sample_has_no_rates(host: dict[str, Any], fake_root: Path) -> None:
    sampler = _sampler(host, ("cpu", "network", "disk", "processes"), fake_root)
    snap = sampler.sample()
    assert snap.interval_seconds is None
    cpu = snap.get("cpu", CpuSection)
    assert cpu is not None
    assert cpu.per_core_percent is None
    net = snap.get("network", NetworkSection)
    assert net is not None
    assert net.interfaces[0].rx_bytes_per_second is None
    disk = snap.get("disk", DiskSection)
    assert disk is not None
    assert disk.devices[0].await_ms is None


def test_model_store_outside_listed_mounts(
    host: dict[str, Any], fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: [])
    sampler = _sampler(host, ("filesystems",), fake_root, model_store=fake_root / "missing" / "dir")
    fs = sampler.sample().get("filesystems", FilesystemSection)
    assert fs is not None
    assert len(fs.filesystems) == 1
    assert fs.filesystems[0].holds_model_store


def test_runtime_gpu_attribution(host: dict[str, Any], fake_root: Path) -> None:
    class FakeProbe(GpuProbe):
        def read(self) -> GpuReport:
            device = GpuDevice(0, "nvidia", "Fake", processes=[GpuProcess(42, 3 * 2**30)])
            return GpuReport("nvml", [device])

    sampler = _sampler(host, ("runtimes",), fake_root, gpu_probe=FakeProbe())
    section = sampler.sample().get("runtimes", RuntimesSection)
    assert section is not None
    assert section.gpu_attribution
    assert {p.pid: p.gpu_memory_bytes for p in section.processes} == {42: 3 * 2**30, 77: 0}


def test_access_denied_on_sockets(
    host: dict[str, Any], fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(kind: str = "inet") -> list[Any]:
        raise psutil.AccessDenied()

    monkeypatch.setattr(psutil, "net_connections", denied)
    net = _sampler(host, ("network",), fake_root).sample().get("network", NetworkSection)
    assert net is not None
    assert net.connections_error is not None
    assert net.udp_sockets is None


def test_unknown_collector() -> None:
    with pytest.raises(KeyError, match="nope"):
        build_collectors(["cpu", "nope"])


@pytest.mark.parametrize(
    ("name", "argv", "runtime"),
    [
        ("llama-server", ("/usr/bin/llama-server",), "llama.cpp"),
        ("ollama", ("/usr/local/bin/ollama", "serve"), "ollama"),
        ("VLLM::EngineCore", (), "vllm"),
        ("python3", ("/opt/venv/bin/python3", "/opt/venv/bin/vllm", "serve", "m"), "vllm"),
        ("vllm", ("vllm", "serve", "Qwen/Qwen3-8B"), "vllm"),
        ("python3", ("python3", "-m", "sglang.launch_server"), "sglang"),
        ("ovms", ("/ovms/bin/ovms",), "ovms"),
        ("bash", ("bash",), None),
    ],
)
def test_match_runtime(name: str, argv: tuple[str, ...], runtime: str | None) -> None:
    assert match_runtime(ProcessInfo(1, name, None, argv, None, None)) == runtime


@pytest.mark.parametrize(
    ("argv", "model"),
    [
        (("llama-server", "-m", "/m/a.gguf", "--alias", "chat"), "chat"),
        (("llama-server", "--model=/m/b.gguf"), "b.gguf"),
        (("vllm", "serve", "Qwen/Qwen3-8B", "--port", "8000"), "Qwen/Qwen3-8B"),
        (("x", "--served-model-name", "qwen", "--model", "Qwen/Qwen3"), "qwen"),
        (("python", "-m", "vllm.entrypoints.openai.api_server", "--model", "org/m"), "org/m"),
        (("ollama", "serve"), None),
    ],
)
def test_model_from_cmdline(argv: tuple[str, ...], model: str | None) -> None:
    assert model_from_cmdline(argv) == model
