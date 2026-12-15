"""Human-readable tables built from snapshots (pure functions, rendered by the CLI)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from local_ai_infra.monitoring.collectors import (
    CpuSection,
    DiskSection,
    FilesystemSection,
    MemorySection,
    NetworkSection,
    ProcessesSection,
    ProcessSummary,
    RuntimesSection,
    Snapshot,
)
from local_ai_infra.monitoring.gpu import GpuReport
from local_ai_infra.monitoring.probe import ProbeResult


@dataclass(frozen=True)
class TableModel:
    title: str
    columns: tuple[str, ...]
    rows: Sequence[Sequence[str]]


def human_bytes(value: float | None, suffix: str = "") -> str:
    if value is None:
        return "-"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}{suffix}" if unit == "B" else f"{size:.1f} {unit}{suffix}"
        size /= 1024
    return f"{size:.1f} PiB{suffix}"  # pragma: no cover


def num(value: float | None, fmt: str = "{:.1f}", unit: str = "") -> str:
    return "-" if value is None else fmt.format(value) + unit


def _pressure_row(name: str, pressure: dict[str, Any] | None) -> tuple[str, ...]:
    if not pressure:
        return (name, "n/a", "n/a", "n/a", "n/a")
    some, full = pressure["some"], pressure.get("full")
    return (
        name,
        f"{some['avg10']:.2f}%",
        f"{some['avg60']:.2f}%",
        f"{some['avg300']:.2f}%",
        f"{full['avg10']:.2f}%" if full else "-",
    )


def _proc_rows(rows: Sequence[ProcessSummary]) -> list[tuple[str, ...]]:
    return [
        (str(p.pid), p.name, p.user or "?", num(p.cpu_percent, unit="%"), human_bytes(p.rss_bytes))
        for p in rows
    ]


def resources_tables(snap: Snapshot) -> list[TableModel]:
    tables = []
    cpu = snap.get("cpu", CpuSection)
    mem = snap.get("memory", MemorySection)
    if cpu is not None:
        load = cpu.load_average
        rows = [
            ("CPU busy", num(cpu.total_percent, unit="%")),
            ("Logical cores", str(cpu.logical_cores)),
            ("Load 1/5/15 min", " / ".join(f"{v:.2f}" for v in load) if load else "-"),
        ]
        if cpu.per_core_percent:
            rows.append(("Per core %", " ".join(f"{v:.0f}" for v in cpu.per_core_percent)))
        tables.append(TableModel("CPU", ("Metric", "Value"), rows))
    if mem is not None:
        tables.append(
            TableModel(
                "Memory",
                ("Metric", "Value"),
                [
                    (
                        "RAM used",
                        f"{human_bytes(mem.used_bytes)} / "
                        f"{human_bytes(mem.total_bytes)} ({mem.percent:.1f}%)",
                    ),
                    ("RAM available", human_bytes(mem.available_bytes)),
                    (
                        "Swap used",
                        f"{human_bytes(mem.swap_used_bytes)} / "
                        f"{human_bytes(mem.swap_total_bytes)} ({mem.swap_percent:.1f}%)",
                    ),
                    (
                        "Swap in / out",
                        f"{human_bytes(mem.swap_in_bytes_per_second, '/s')} / "
                        f"{human_bytes(mem.swap_out_bytes_per_second, '/s')}",
                    ),
                    ("OOM kills (since boot)", num(mem.oom_kills_total, "{:d}")),
                    ("OOM kills (interval)", num(mem.oom_kills_since_last_sample, "{:d}")),
                ],
            )
        )
    if cpu is not None or mem is not None:
        tables.append(
            TableModel(
                "Pressure stall information (share of time stalled)",
                ("Resource", "some avg10", "some avg60", "some avg300", "full avg10"),
                [
                    _pressure_row("cpu", cpu.pressure if cpu else None),
                    _pressure_row("memory", mem.pressure if mem else None),
                ],
            )
        )
    procs = snap.get("processes", ProcessesSection)
    if procs is not None:
        cols = ("PID", "Name", "User", "CPU (1 core = 100%)", "RSS")
        tables.append(
            TableModel(
                f"Top processes by CPU ({procs.count} total)", cols, _proc_rows(procs.top_cpu)
            )
        )
        tables.append(
            TableModel("Top processes by resident memory", cols, _proc_rows(procs.top_rss))
        )
    return tables


def gpu_tables(snap: Snapshot) -> list[TableModel]:
    tables = []
    gpu = snap.get("gpu", GpuReport)
    if gpu is not None:
        if not gpu.available:
            tables.append(TableModel("GPU (unavailable)", ("Reason",), [(r,) for r in gpu.reasons]))
        else:
            rows = []
            for d in gpu.devices:
                vram = (
                    f"{human_bytes(d.memory_used_bytes)} / {human_bytes(d.memory_total_bytes)}"
                    if d.memory_total_bytes
                    else "-"
                )
                power = num(d.power_watts, unit=" W")
                if d.power_limit_watts:
                    power += f" / {d.power_limit_watts:.0f} W"
                ecc = (
                    "-"
                    if d.ecc_corrected is None and d.ecc_uncorrected is None
                    else f"{d.ecc_corrected or 0} / {d.ecc_uncorrected or 0}"
                )
                rows.append(
                    (
                        str(d.index),
                        d.name,
                        num(d.utilization_percent, "{:.0f}", "%"),
                        vram,
                        num(d.temperature_celsius, "{:.0f}", " C"),
                        power,
                        ecc,
                        str(len(d.processes)),
                    )
                )
            tables.append(
                TableModel(
                    f"GPU ({gpu.backend})",
                    (
                        "#",
                        "Name",
                        "Util",
                        "VRAM used/total",
                        "Temp",
                        "Power/limit",
                        "ECC corr/uncorr",
                        "Procs",
                    ),
                    rows,
                )
            )
    rts = snap.get("runtimes", RuntimesSection)
    if rts is not None:
        proc_rows = [
            (
                p.runtime,
                str(p.pid),
                p.name,
                p.model or "-",
                num(p.cpu_percent, unit="%"),
                human_bytes(p.rss_bytes),
                human_bytes(p.gpu_memory_bytes) if rts.gpu_attribution else "n/a",
            )
            for p in rts.processes
        ]
        tables.append(
            TableModel(
                "Inference runtime processes" + ("" if proc_rows else " (none running)"),
                ("Runtime", "PID", "Process", "Model", "CPU", "RSS", "GPU memory"),
                proc_rows,
            )
        )
    return tables


def network_tables(snap: Snapshot) -> list[TableModel]:
    net = snap.get("network", NetworkSection)
    if net is None:
        return []
    rows = [
        (
            n.interface,
            human_bytes(n.rx_bytes_per_second, "/s"),
            human_bytes(n.tx_bytes_per_second, "/s"),
            num(n.rx_packets_per_second, "{:.0f}"),
            num(n.tx_packets_per_second, "{:.0f}"),
            f"{n.rx_errors_total}/{n.tx_errors_total}",
            f"{n.rx_drops_total}/{n.tx_drops_total}",
        )
        for n in net.interfaces
    ]
    tables = [
        TableModel(
            "Network interfaces",
            ("Interface", "In", "Out", "In pkt/s", "Out pkt/s", "Errors rx/tx", "Drops rx/tx"),
            rows,
        )
    ]
    sockets = [(state, str(count)) for state, count in net.tcp_states.items()]
    sockets.append(("UDP sockets", num(net.udp_sockets, "{:d}")))
    if net.connections_error:
        sockets.append(("note", net.connections_error))
    tables.append(TableModel("Sockets (TCP by state)", ("State", "Count"), sockets))
    return tables


def storage_tables(snap: Snapshot) -> list[TableModel]:
    tables = []
    disk = snap.get("disk", DiskSection)
    if disk is not None:
        rows = [
            (
                d.device,
                human_bytes(d.read_bytes_per_second, "/s"),
                human_bytes(d.write_bytes_per_second, "/s"),
                num(d.read_iops, "{:.0f}"),
                num(d.write_iops, "{:.0f}"),
                num(d.await_ms, "{:.2f}", " ms"),
                num(d.utilization_percent, "{:.0f}", "%"),
                str(d.in_flight),
            )
            for d in disk.devices
        ]
        tables.append(
            TableModel(
                "Disk I/O",
                (
                    "Device",
                    "Read",
                    "Write",
                    "Read IOPS",
                    "Write IOPS",
                    "Await",
                    "Util",
                    "In flight",
                ),
                rows,
            )
        )
        tables.append(
            TableModel(
                "I/O pressure",
                ("Resource", "some avg10", "some avg60", "some avg300", "full avg10"),
                [_pressure_row("io", disk.pressure)],
            )
        )
    fs = snap.get("filesystems", FilesystemSection)
    if fs is not None:
        fs_rows = [
            (
                f.mountpoint + (" (model store)" if f.holds_model_store else ""),
                f.device,
                f.fstype,
                human_bytes(f.used_bytes),
                human_bytes(f.free_bytes),
                human_bytes(f.total_bytes),
                f"{f.percent:.1f}%",
            )
            for f in fs.filesystems
        ]
        tables.append(
            TableModel(
                "Filesystems", ("Mount", "Device", "Type", "Used", "Free", "Size", "Use%"), fs_rows
            )
        )
    return tables


def probe_table(result: ProbeResult) -> TableModel:
    rows = [
        ("Endpoint", result.url),
        ("Model", result.model),
        ("Result", "ok" if result.ok else f"FAILED ({result.error_class}): {result.error}"),
        ("HTTP status", num(result.http_status, "{:d}")),
        ("TTFT", num(result.ttft_seconds, "{:.3f}", " s")),
        (
            "Inter-token latency mean / p50 / p95",
            " / ".join(
                num(v, "{:.1f}", " ms")
                for v in (
                    None if result.itl_mean is None else result.itl_mean * 1000,
                    None if result.itl_p50 is None else result.itl_p50 * 1000,
                    None if result.itl_p95 is None else result.itl_p95 * 1000,
                )
            ),
        ),
        ("Decode tokens/s", num(result.tokens_per_second)),
        ("End-to-end", num(result.e2e_seconds, "{:.3f}", " s")),
        (
            "Prompt / completion tokens",
            f"{num(result.prompt_tokens, '{:d}')} / {num(result.completion_tokens, '{:d}')}"
            + ("" if result.usage_reported else " (no usage chunk)"),
        ),
        ("Streamed chunks", str(result.chunks)),
    ]
    return TableModel("Synthetic probe", ("Metric", "Value"), rows)


TABLES_BY_VIEW = {
    "resources": resources_tables,
    "gpu": gpu_tables,
    "network": network_tables,
    "storage": storage_tables,
}
