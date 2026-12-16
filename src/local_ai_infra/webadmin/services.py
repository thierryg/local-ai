# ruff: noqa: PLC0415 - lazy imports keep optional dependencies and peer subsystems out of import time
"""Ports & Adapters between the console and the rest of local-ai-infra.

The web layer depends only on the *ports* (``Protocol`` classes) below. The default
*adapters* import the hardware, monitoring, models and runtimes subsystems lazily and
tolerate their absence or API drift: a missing capability raises
:class:`ServiceUnavailable`, which pages render as an explicit "not available" notice
instead of an error page. Tests and ``local-ai web serve --dev`` inject fakes
(:mod:`local_ai_infra.webadmin.demo`).

Every value crossing a port is plain data (``dict``/``list``/``str``/numbers) so the same
objects feed the HTML templates and the JSON API.
"""

from __future__ import annotations

import builtins
import importlib
import inspect
import json
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from local_ai_infra.core.console import redact
from local_ai_infra.core.errors import CommandError, LocalAIError, UsageError
from local_ai_infra.core.transaction import sha256_file

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webadmin.clients_view import ClientsPort
    from local_ai_infra.webadmin.jobs import JobHandle
    from local_ai_infra.webadmin.security_view import SecurityPort

RUNTIME_ACTIONS = ("start", "stop", "restart")
# Settings section key -> public runtime name (settings/runtimes.py, decision D-01).
RUNTIME_KEYS: Mapping[str, str] = {"llama_cpp": "llama.cpp", "vllm": "vllm", "ollama": "ollama"}
RUNTIME_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
LOG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.log$")


class ServiceUnavailable(LocalAIError):
    """A subsystem (module or capability) is not installed or not reachable."""


# -- ports ------------------------------------------------------------------------------
class SystemPort(Protocol):
    def collect(self) -> dict[str, Any]:
        """Fresh hardware inventory + readiness: ``{"inventory", "readiness", "collected_at"}``."""
        ...


class MetricsPort(Protocol):
    def snapshot(self) -> dict[str, Any]: ...
    def gpu_processes(self) -> list[dict[str, Any]]: ...


class ModelsPort(Protocol):
    def installed(self) -> list[dict[str, Any]]: ...
    def catalog(self, query: str = "") -> list[dict[str, Any]]: ...
    def install(self, model_id: str, job: JobHandle) -> None: ...
    def remove(self, model_id: str, job: JobHandle) -> None: ...
    def verify(self, model_id: str, job: JobHandle) -> None: ...
    def refresh_catalog(self, job: JobHandle) -> None: ...


class RuntimesPort(Protocol):
    def list(self) -> list[dict[str, Any]]: ...
    def action(self, tx: Transaction, name: str, action: str) -> str: ...
    def health(self, name: str) -> bool: ...
    def logs(self, name: str, lines: int = 200) -> builtins.list[str]: ...
    def served_model(self, name: str) -> str | None: ...
    def set_served_model(self, tx: Transaction, name: str, model_id: str) -> None: ...


class UsagePort(Protocol):
    def usage(self) -> dict[str, Any]: ...


class LogsPort(Protocol):
    def list_logs(self) -> list[dict[str, Any]]: ...
    def read_log(self, name: str, lines: int = 400) -> list[str]: ...
    def journal(self, limit: int = 50) -> list[dict[str, Any]]: ...


@dataclass
class Services:
    """Aggregate of ports handed to the web application."""

    system: SystemPort
    metrics: MetricsPort
    models: ModelsPort
    runtimes: RuntimesPort
    usage: UsagePort
    logs: LogsPort
    clients: ClientsPort | None = None
    security: SecurityPort | None = None


# -- helpers ----------------------------------------------------------------------------
def call_flex(fn: Callable[..., Any], ctx: AppContext | None = None, **kwargs: Any) -> Any:
    """Call ``fn`` passing ``ctx`` and the keyword arguments its signature accepts.

    Peer subsystems are developed in parallel; this tolerates small signature differences
    (``fn(ctx, model_id=...)`` vs ``fn(model_id)``) without guessing positional meaning.
    """
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(ctx, **kwargs) if ctx is not None else fn(**kwargs)
    accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    args: list[Any] = []
    names = list(params)
    if ctx is not None and names and names[0] in ("ctx", "app_ctx", "context", "app"):
        args.append(ctx)
    call_kwargs = {k: v for k, v in kwargs.items() if k in params or accepts_var_kw}
    for name, param in list(params.items())[len(args) :]:
        required = param.default is inspect.Parameter.empty and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
        if required and name not in call_kwargs:
            raise ServiceUnavailable(
                f"{getattr(fn, '__qualname__', fn)} needs argument {name!r} "
                "that the console does not provide",
                hint="the subsystem API changed; update webadmin/services.py",
            )
    return fn(*args, **call_kwargs)


def to_data(value: Any) -> Any:
    """Convert dataclasses / pydantic models / objects with ``to_dict`` into plain data."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    for method in ("to_dict", "model_dump", "_asdict"):
        fn = getattr(value, method, None)
        if callable(fn):
            return to_data(fn())
    if isinstance(value, Mapping):
        return {str(k): to_data(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_data(v) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        from dataclasses import asdict

        return to_data(asdict(value))
    return str(value)


def pick(data: Mapping[str, Any] | None, *names: str, default: Any = None) -> Any:
    if not data:
        return default
    for name in names:
        if name in data and data[name] is not None:
            return data[name]
    return default


def _import(module: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise ServiceUnavailable(f"{module} is not available: {exc}") from exc


def _attr(module: str, *names: str) -> Callable[..., Any]:
    mod = _import(module)
    for name in names:
        fn = getattr(mod, name, None)
        if callable(fn):
            return fn  # type: ignore[no-any-return]
    raise ServiceUnavailable(
        f"{module} provides none of: {', '.join(names)}",
        hint="this subsystem is not installed in this build yet",
    )


KNOWN_UNITS = {"llama.cpp": "local-ai-llama.service", "ollama": "ollama.service"}


def runtime_unit(name: str) -> str:
    """systemd unit of a runtime (integration contract with the runtimes subsystem)."""
    return f"local-ai-{name.replace('.', '-').replace('_', '-')}.service"


# -- system --------------------------------------------------------------------------
class HardwareAdapter:
    """``local_ai_infra.hardware``: collect_inventory + evaluate_readiness (read-only)."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def collect(self) -> dict[str, Any]:
        hardware = _import("local_ai_infra.hardware")
        inventory = hardware.collect_inventory(self.ctx)
        distro = None
        try:
            from local_ai_infra.hardware.report import detect_distro

            distro = detect_distro(self.ctx)
        except ImportError:
            distro = None
        # The console runs next to the services it would report as "port in use": the bind
        # test is meaningless here, so the port checks are reported as informational.
        report = hardware.evaluate_readiness(
            inventory,
            self.ctx.settings,
            distro,
            port_checker=lambda _host, _port: "not tested from the running console",
        )
        data = to_data(inventory)
        return {
            "inventory": data,
            "readiness": to_data(report),
            "collected_at": getattr(inventory, "collected_at", "") or pick(data, "collected_at"),
        }


# -- metrics --------------------------------------------------------------------------
LIVE_SECTIONS = ("cpu", "memory", "disk", "network", "filesystems", "runtimes", "gpu")


class MetricsAdapter:
    """Live numbers: the monitoring sampler when present, else psutil (+ NVML if importable)."""

    def __init__(self, ctx: AppContext, *, disk_paths: Iterable[Path] = ()) -> None:
        self.ctx = ctx
        self.disk_paths = list(disk_paths) or [Path("/")]
        self._last_net: tuple[float, int, int] | None = None
        self._nvml_ready: bool | None = None
        self._sampler: Any = None
        self._sampler_error: str | None = None
        self._last_raw: dict[str, Any] = {}
        self._probes: list[dict[str, Any]] = []
        self._probes_at = 0.0

    def _monitoring_sampler(self) -> Any:
        if self._sampler is None and self._sampler_error is None:
            try:
                service = importlib.import_module("local_ai_infra.monitoring.service")
                self._sampler = service.make_sampler(self.ctx, LIVE_SECTIONS)
            except (ImportError, AttributeError, KeyError, OSError) as exc:
                self._sampler_error = f"{type(exc).__name__}: {exc}"
        return self._sampler

    def snapshot(self) -> dict[str, Any]:
        sampler = self._monitoring_sampler()
        if sampler is not None:
            try:
                raw = to_data(sampler.sample())
            except (OSError, LocalAIError, ValueError) as exc:
                raw = None
                note = f"monitoring sampler failed ({exc}); showing basic metrics"
            else:
                if isinstance(raw, dict):
                    self._last_raw = raw
                    snap = normalize_snapshot(raw)
                    snap["probes"] = self.probes()
                    return snap
                note = "monitoring sampler returned no data; showing basic metrics"
        else:
            reason = f": {self._sampler_error}" if self._sampler_error else ""
            note = (
                "monitoring module unavailable: basic host metrics only "
                f"(no PSI, no per-model attribution){reason}"
            )
        snap = self._psutil_snapshot()
        snap["notes"] = [note, *snap["notes"]]
        snap["probes"] = self.probes()
        return snap

    def probes(self) -> list[dict[str, Any]]:
        """Last synthetic probe per (runtime, model) from the metrics agent (cached 30 s)."""
        now = time.time()
        if now - self._probes_at < 30:
            return self._probes
        self._probes_at = now
        mon = self.ctx.settings.monitoring
        if not mon.enabled:
            self._probes = []
            return self._probes
        text = _http_text(f"http://{mon.agent_bind}:{mon.agent_port}/metrics")
        self._probes = probes_from_metrics(text) if text else []
        return self._probes

    def _psutil_snapshot(self) -> dict[str, Any]:
        import psutil

        now = time.time()
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        disks = []
        for path in self.disk_paths:
            try:
                du = psutil.disk_usage(str(path))
            except OSError:
                continue
            disks.append(
                {"mount": str(path), "total": du.total, "used": du.used, "percent": du.percent}
            )
        net = psutil.net_io_counters()
        rx_rate = tx_rate = None
        if self._last_net is not None:
            dt = max(now - self._last_net[0], 1e-6)
            rx_rate = max(0.0, (net.bytes_recv - self._last_net[1]) / dt)
            tx_rate = max(0.0, (net.bytes_sent - self._last_net[2]) / dt)
        self._last_net = (now, net.bytes_recv, net.bytes_sent)
        try:
            load = list(psutil.getloadavg())
        except OSError:
            load = []
        gpus, gpu_note = self._nvml_gpus()
        return {
            "time": now,
            "source": "psutil",
            "notes": [gpu_note] if gpu_note else [],
            "cpu": {
                "percent": psutil.cpu_percent(interval=None),
                "cores": psutil.cpu_count() or 0,
                "load": load,
            },
            "memory": {"total": vm.total, "used": vm.total - vm.available, "percent": vm.percent},
            "swap": {"total": sw.total, "used": sw.used, "percent": sw.percent},
            "disks": disks,
            "net": {
                "rx_bytes": net.bytes_recv,
                "tx_bytes": net.bytes_sent,
                "rx_rate": rx_rate,
                "tx_rate": tx_rate,
            },
            "gpus": gpus,
            "probes": [],
            "alerts": [],
        }

    def _nvml(self) -> Any:
        try:
            import pynvml
        except ImportError:
            return None
        if self._nvml_ready is None:
            try:
                pynvml.nvmlInit()
                self._nvml_ready = True
            except pynvml.NVMLError:
                self._nvml_ready = False
        return pynvml if self._nvml_ready else None

    def _nvml_gpus(self) -> tuple[list[dict[str, Any]], str | None]:
        nv = self._nvml()
        if nv is None:
            return [], "NVML not available: no NVIDIA GPU data (install the 'nvidia' extra)"
        gpus = []
        try:
            for index in range(nv.nvmlDeviceGetCount()):
                h = nv.nvmlDeviceGetHandleByIndex(index)
                mem = nv.nvmlDeviceGetMemoryInfo(h)
                util = nv.nvmlDeviceGetUtilizationRates(h)
                gpu: dict[str, Any] = {
                    "index": index,
                    "vendor": "nvidia",
                    "name": _s(nv.nvmlDeviceGetName(h)),
                    "uuid": _s(nv.nvmlDeviceGetUUID(h)),
                    "util": float(util.gpu),
                    "mem_total": int(mem.total),
                    "mem_used": int(mem.used),
                    "temp": None,
                    "power": None,
                    "power_limit": None,
                }
                try:
                    gpu["temp"] = float(nv.nvmlDeviceGetTemperature(h, nv.NVML_TEMPERATURE_GPU))
                    gpu["power"] = nv.nvmlDeviceGetPowerUsage(h) / 1000.0
                    gpu["power_limit"] = nv.nvmlDeviceGetEnforcedPowerLimit(h) / 1000.0
                except nv.NVMLError:
                    pass  # optional sensors are missing on some boards (documented)
                gpus.append(gpu)
        except nv.NVMLError as exc:
            return gpus, f"NVML error: {exc}"
        return gpus, None

    def gpu_processes(self) -> list[dict[str, Any]]:
        runtimes = self._last_raw.get("runtimes") if self._last_raw else None
        if isinstance(runtimes, dict) and runtimes.get("processes") is not None:
            return [
                {
                    "gpu": None,
                    "pid": p.get("pid"),
                    "name": p.get("name"),
                    "cmdline": "",
                    "vram_used": p.get("gpu_memory_bytes"),
                    "runtime": p.get("runtime"),
                    "model": p.get("model"),
                    "rss": p.get("rss_bytes"),
                    "cpu_percent": p.get("cpu_percent"),
                }
                for p in runtimes["processes"]
                if isinstance(p, dict)
            ]
        nv = self._nvml()
        if nv is None:
            return []
        import psutil

        rows: list[dict[str, Any]] = []
        for index in range(nv.nvmlDeviceGetCount()):
            h = nv.nvmlDeviceGetHandleByIndex(index)
            try:
                procs = nv.nvmlDeviceGetComputeRunningProcesses(h)
            except nv.NVMLError:
                continue
            for proc in procs:
                name = cmd = "?"
                try:
                    p = psutil.Process(proc.pid)
                    name = p.name()
                    cmd = " ".join(p.cmdline())[:300]
                except (psutil.Error, OSError):
                    pass  # process exited or belongs to another user
                rows.append(
                    {
                        "gpu": index,
                        "pid": proc.pid,
                        "name": name,
                        "cmdline": redact(cmd),
                        "vram_used": getattr(proc, "usedGpuMemory", None),
                        "runtime": guess_runtime(cmd),
                        "model": None,
                    }
                )
        return rows


def _s(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def guess_runtime(cmdline: str) -> str | None:
    lowered = cmdline.lower()
    for marker, name in (("llama-server", "llama.cpp"), ("vllm", "vllm"), ("ollama", "ollama")):
        if marker in lowered:
            return name
    return None


def _pressure(section: Mapping[str, Any] | None) -> float | None:
    """``some avg10`` of a PSI dict (``{"some": {"avg10": ...}}``), tolerant of shapes."""
    if not isinstance(section, Mapping):
        return None
    pressure = section.get("pressure")
    if not isinstance(pressure, Mapping):
        return None
    some = pressure.get("some", pressure)
    value = pick(some, "avg10", "avg10_percent") if isinstance(some, Mapping) else None
    return float(value) if isinstance(value, (int, float)) else None


# Telemetry backend -> kernel module that must be loaded for its message to matter.
TELEMETRY_DRIVERS = {"nvml": "nvidia", "amdsmi": "amdgpu"}


def telemetry_notes(reasons: Any, sys_module: Path = Path("/sys/module")) -> list[str]:
    """Reasons why GPU telemetry is unavailable, limited to vendors whose kernel driver is
    loaded: without a driver (no GPU of that vendor, or an unsupported one) a missing
    Python binding is noise; the GPU page explains the driver situation instead."""
    notes = []
    for reason in reasons or []:
        backend = str(reason).split(":", 1)[0]
        module = TELEMETRY_DRIVERS.get(backend)
        if module is not None and not (sys_module / module).exists():
            continue
        notes.append(f"GPU telemetry: {reason}")
    return notes


def normalize_snapshot(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Map ``monitoring.collectors.Snapshot.to_dict()`` onto the console's view model."""
    cpu = raw.get("cpu") or {}
    mem = raw.get("memory") or {}
    gpu = raw.get("gpu") or {}
    notes = []
    if isinstance(gpu, Mapping) and not gpu.get("available", True):
        notes += telemetry_notes(gpu.get("reasons"))
    gpus = [
        {
            "index": g.get("index", i),
            "vendor": g.get("vendor", "?"),
            "name": g.get("name", "GPU"),
            "uuid": g.get("uuid"),
            "util": g.get("utilization_percent"),
            "mem_total": g.get("memory_total_bytes"),
            "mem_used": g.get("memory_used_bytes"),
            "temp": g.get("temperature_celsius"),
            "power": g.get("power_watts"),
            "power_limit": g.get("power_limit_watts"),
            "ecc_uncorrected": g.get("ecc_uncorrected"),
        }
        for i, g in enumerate((gpu.get("devices") if isinstance(gpu, Mapping) else []) or [])
        if isinstance(g, Mapping)
    ]
    nics = [
        n
        for n in ((raw.get("network") or {}).get("interfaces") or [])
        if isinstance(n, Mapping) and n.get("interface") != "lo"
    ]
    rx = [n.get("rx_bytes_per_second") for n in nics if n.get("rx_bytes_per_second") is not None]
    tx = [n.get("tx_bytes_per_second") for n in nics if n.get("tx_bytes_per_second") is not None]
    disk = raw.get("disk") or {}
    disk_io = [
        {
            "device": d.get("device"),
            "read_rate": d.get("read_bytes_per_second"),
            "write_rate": d.get("write_bytes_per_second"),
            "util": d.get("utilization_percent"),
        }
        for d in (disk.get("devices") or [])
        if isinstance(d, Mapping)
    ]
    filesystems = [
        {
            "mount": f.get("mountpoint"),
            "total": f.get("total_bytes"),
            "used": f.get("used_bytes"),
            "percent": f.get("percent"),
            "model_store": f.get("holds_model_store", False),
        }
        for f in ((raw.get("filesystems") or {}).get("filesystems") or [])
        if isinstance(f, Mapping)
    ]
    load = cpu.get("load_average")
    return {
        "time": raw.get("timestamp", time.time()),
        "source": "monitoring",
        "notes": notes,
        "cpu": {
            "percent": cpu.get("total_percent"),
            "cores": cpu.get("logical_cores"),
            "load": list(load) if load else [],
            "psi": _pressure(cpu),
        },
        "memory": {
            "total": mem.get("total_bytes"),
            "used": mem.get("used_bytes"),
            "percent": mem.get("percent"),
            "psi": _pressure(mem),
        },
        "swap": {
            "total": mem.get("swap_total_bytes"),
            "used": mem.get("swap_used_bytes"),
            "percent": mem.get("swap_percent"),
        },
        "disks": filesystems,
        "disk_io": disk_io,
        "io_psi": _pressure(disk),
        "net": {
            "rx_bytes": None,
            "tx_bytes": None,
            "rx_rate": sum(rx) if rx else None,
            "tx_rate": sum(tx) if tx else None,
        },
        "gpus": gpus,
        "probes": [],
        "alerts": [],
    }


# -- models -----------------------------------------------------------------------------
def read_models_lock(path: Path) -> list[dict[str, Any]]:
    """Read ``models.lock`` (JSON) tolerating list / ``{"models": [...]}`` / mapping forms."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ServiceUnavailable(f"{path} unreadable: {exc}") from exc
    if isinstance(data, Mapping) and isinstance(data.get("models"), (list, Mapping)):
        data = data["models"]
    items: list[dict[str, Any]] = []
    if isinstance(data, Mapping):
        for key, value in data.items():
            if isinstance(value, Mapping):
                items.append({"id": key, **value})
    elif isinstance(data, list):
        items = [dict(v) for v in data if isinstance(v, Mapping)]
    result = []
    for item in items:
        files = item.get("files") or []
        size = pick(item, "size_bytes", "size", "bytes")
        if size is None and isinstance(files, list):
            size = sum(int(pick(f, "size", "size_bytes", default=0) or 0) for f in files) or None
        result.append(
            {
                "id": str(pick(item, "id", "model_id", "name", default="?")),
                "repo": pick(item, "repo", "repo_id", "source"),
                "revision": pick(item, "revision", "sha", "commit"),
                "size_bytes": size,
                "license": pick(item, "license", "license_name"),
                "runtime": pick(item, "runtime"),
                "alias": pick(item, "alias", "served_name"),
                "format": pick(item, "format", "quantization"),
                "path": pick(item, "path", "local_path"),
                "files": files if isinstance(files, list) else [],
                "installed": pick(item, "installed", "installed_at", "time"),
            }
        )
    return result


def verify_files(entry: Mapping[str, Any], base: Path, job: JobHandle) -> None:
    """Re-hash every file recorded with a sha256 in ``models.lock``."""
    files = [f for f in entry.get("files") or [] if isinstance(f, Mapping)]
    checked = 0
    for index, item in enumerate(files):
        job.check()
        expected = pick(item, "sha256", "lfs_oid", "oid")
        rel = pick(item, "path", "name", "filename")
        if not expected or not rel:
            continue
        root = Path(str(entry.get("path") or base))
        path = (root / str(rel)).resolve()
        if not path.is_relative_to(root.resolve()):
            raise UsageError(f"refusing path outside the model directory: {rel}")
        job.progress(100.0 * index / max(len(files), 1), f"hashing {rel}")
        if not path.exists():
            raise UsageError(f"missing file: {path}")
        actual = sha256_file(path)
        if actual != str(expected).removeprefix("sha256:"):
            from local_ai_infra.core.errors import IntegrityError

            raise IntegrityError(f"checksum mismatch: {rel}", hint="reinstall the model")
        checked += 1
    if checked == 0:
        raise ServiceUnavailable("models.lock records no sha256 for this model")
    job.set_result(files_verified=checked)
    job.log(f"{checked} file(s) verified")


CATALOG_MAX_ROWS = 2000


def host_capacity(ctx: AppContext) -> tuple[int, int] | None:
    """(VRAM, RAM) in bytes for the catalog's fit column: physical RAM, and the total VRAM
    of the GPUs live telemetry reports (0 without a working GPU driver)."""
    try:
        ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return None
    vram = 0
    try:
        from local_ai_infra.monitoring.gpu import GpuProbe

        probe = GpuProbe()
        try:
            report = probe.read()
        finally:
            probe.close()
        vram = sum(d.memory_total_bytes or 0 for d in report.devices)
    except Exception:  # noqa: BLE001 - telemetry is optional here
        vram = 0
    return (vram, ram)


class ModelsAdapter:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def installed(self) -> list[dict[str, Any]]:
        return read_models_lock(self.ctx.paths.models_lock)

    def catalog(self, query: str = "") -> list[dict[str, Any]]:
        """Every catalog entry matching ``query`` (id, name, organization, repo, family).

        ``load_catalog`` returns a ``Catalog`` (iterable of ``CatalogEntry``); the demo
        services return plain dictionaries. Converting a ``Catalog`` with ``to_data`` gave
        its ``str()``: the console listed no entry at all on a real host."""
        catalog = call_flex(_attr("local_ai_infra.models", "load_catalog"), self.ctx)
        if hasattr(catalog, "to_json") and hasattr(catalog, "__iter__"):
            models: list[Any] = list(catalog)
        else:
            data = to_data(catalog)
            raw = data.get("entries", data.get("models", [])) if isinstance(data, dict) else data
            models = [e for e in raw or [] if isinstance(e, dict)]
        capacity = host_capacity(self.ctx)
        rows = []
        q = query.strip().lower()
        for model in models:
            entry = model.to_json() if hasattr(model, "to_json") else model
            if not isinstance(entry, dict):
                continue
            text = " ".join(
                str(entry.get(k, "")) for k in ("id", "name", "organization", "repo", "family")
            )
            if q and q not in text.lower():
                continue
            rows.append(self._catalog_row(entry, model, capacity))
            if len(rows) >= CATALOG_MAX_ROWS:
                break
        return rows

    def _catalog_row(
        self, entry: dict[str, Any], model: Any, capacity: tuple[int, int] | None
    ) -> dict[str, Any]:
        facts = entry.get("facts") if isinstance(entry.get("facts"), dict) else {}

        def fact(name: str) -> Any:
            value = entry.get(name, (facts or {}).get(name))
            return value.get("value") if isinstance(value, dict) and "value" in value else value

        from local_ai_infra.models.origin import (
            country_name,
            organization_country,
        )

        country = organization_country(entry.get("organization"))
        return {
            "id": entry.get("id"),
            "name": entry.get("name") or entry.get("id"),
            "organization": entry.get("organization"),
            "country": country,
            "country_name": country_name(country),
            "category": entry.get("category"),
            "parameters": fact("parameters"),
            "context_length": fact("context_length"),
            "license": fact("license") or fact("license_name"),
            "size_bytes": fact("repo_weights_bytes"),
            "fit": self._fit(model, capacity),
        }

    def _fit(self, model: Any, capacity: tuple[int, int] | None) -> dict[str, str]:
        """Memory-fit verdict of a ``CatalogEntry`` on this host (advisory, never fatal)."""
        unknown = {"verdict": "unknown", "detail": "memory estimate not available"}
        if capacity is None or not hasattr(model, "to_json"):
            return unknown
        try:
            from local_ai_infra.models.estimator import check_fit, human_bytes

            fit = check_fit(
                model,
                vram_bytes=capacity[0],
                ram_bytes=capacity[1],
                safety_margin=self.ctx.settings.models.vram_safety_margin,
            )
        except (LocalAIError, TypeError, ValueError, KeyError, AttributeError):
            return unknown
        verdict = {"fits-vram": "fits", "fits-vram+ram": "partial"}.get(fit.verdict, fit.verdict)
        detail = f"~{human_bytes(fit.estimate.high)}"
        if fit.recommendation and fit.verdict != "fits-vram":
            detail += f"; {fit.recommendation}"
        return {"verdict": verdict, "detail": detail}

    def install(self, model_id: str, job: JobHandle) -> None:
        fn = _attr("local_ai_infra.models", "install_model")

        def progress(*args: Any, **kwargs: Any) -> None:
            job.check()
            done = kwargs.get("done", args[0] if args else None)
            total = kwargs.get("total", args[1] if len(args) > 1 else None)
            message = kwargs.get("message")
            if isinstance(done, str):
                job.log(done)
            elif isinstance(done, (int, float)) and isinstance(total, (int, float)) and total:
                job.progress(100.0 * done / total, message)
            elif isinstance(done, (int, float)) and done <= 100:
                job.progress(float(done), message)

        job.log(f"installing {model_id}")
        result = call_flex(
            fn,
            self.ctx,
            model_id=model_id,
            model=model_id,
            progress=progress,
            on_progress=progress,
            cancel=job.cancelled,
        )
        job.set_result(model=model_id, detail=to_data(result))

    def remove(self, model_id: str, job: JobHandle) -> None:
        fn = _attr("local_ai_infra.models", "remove_model", "uninstall_model")
        call_flex(fn, self.ctx, model_id=model_id, model=model_id)
        job.log(f"removed {model_id}")

    def verify(self, model_id: str, job: JobHandle) -> None:
        try:
            fn = _attr("local_ai_infra.models", "verify_model")
        except ServiceUnavailable:
            entry = next((m for m in self.installed() if m["id"] == model_id), None)
            if entry is None:
                raise UsageError(f"model not installed: {model_id}") from None
            verify_files(entry, self.ctx.paths.models, job)
            return
        call_flex(fn, self.ctx, model_id=model_id, model=model_id)
        job.log(f"{model_id}: verified")

    def refresh_catalog(self, job: JobHandle) -> None:
        fn = _attr("local_ai_infra.models", "refresh_catalog")
        job.log("refreshing the model catalog")
        call_flex(fn, self.ctx)


# -- runtimes ---------------------------------------------------------------------------
class RuntimesAdapter:
    """Runtime registry of ``local_ai_infra.runtimes`` with a systemd fallback."""

    def __init__(self, ctx: AppContext, http_get: Callable[[str], int] | None = None) -> None:
        self.ctx = ctx
        self._http_get = http_get or _http_status

    def _registry(self) -> dict[str, Any]:
        try:
            mod = importlib.import_module("local_ai_infra.runtimes")
        except ImportError:
            return {}
        for name in ("registry", "REGISTRY", "RUNTIMES", "all_runtimes", "available_runtimes"):
            obj = getattr(mod, name, None)
            if obj is None:
                continue
            if callable(obj) and not isinstance(obj, Mapping):
                try:
                    obj = call_flex(obj, self.ctx)
                except (ServiceUnavailable, TypeError):
                    continue
            if isinstance(obj, Mapping):
                return {str(k): v for k, v in obj.items()}
            if isinstance(obj, (list, tuple)):
                return {str(getattr(o, "name", o)): o for o in obj}
        return {}

    def _configured(self) -> dict[str, Any]:
        rts = self.ctx.settings.runtimes
        return {RUNTIME_KEYS[k]: getattr(rts, k) for k in RUNTIME_KEYS}

    def _check_name(self, name: str) -> None:
        if not RUNTIME_NAME_RE.match(name) or name not in self._configured():
            raise UsageError(f"unknown runtime: {name!r}")

    def units(self, name: str) -> list[str]:
        """systemd units of a runtime: from the runtimes module, else the naming convention."""
        obj = self._registry().get(name)
        method = getattr(obj, "units", None) if obj is not None else None
        if callable(method):
            try:
                found = [str(u) for u in call_flex(method, self.ctx) or []]
            except (LocalAIError, OSError):
                found = []
            if found:
                return found
        return [KNOWN_UNITS.get(name, runtime_unit(name))]

    def list(self) -> list[dict[str, Any]]:
        registry = self._registry()
        rows = []
        for name, cfg in self._configured().items():
            unit = self.units(name)[0]
            row: dict[str, Any] = {
                "name": name,
                "enabled": cfg.enabled,
                "port": cfg.port,
                "unit": unit,
                "managed_by": "runtimes module" if name in registry else "systemd",
                "available": True,
                "state": "unknown",
                "healthy": None,
                "version": cfg.version,
                "served_model": self.served_model(name),
                "detail": "",
            }
            obj = registry.get(name)
            if obj is not None and callable(getattr(obj, "status", None)):
                try:
                    status = to_data(call_flex(obj.status, self.ctx))
                    if isinstance(status, dict):
                        row["state"] = str(pick(status, "state", "status", default="unknown"))
                        row["version"] = pick(status, "version", default=row["version"])
                        row["detail"] = str(pick(status, "detail", "message", default=""))
                    else:
                        row["state"] = str(status)
                except (LocalAIError, OSError) as exc:
                    row["detail"] = str(exc)
            else:
                res = self.ctx.cmd.run(
                    ["systemctl", "is-active", unit], mutating=False, check=False
                )
                row["state"] = res.stdout.strip() or "unknown"
                if res.returncode == 127:
                    row["available"] = False
                    row["detail"] = "systemctl not available"
            if row["state"] == "active":
                row["healthy"] = self.health(name)
            rows.append(row)
        return rows

    def action(self, tx: Transaction, name: str, action: str) -> str:
        self._check_name(name)
        if action not in RUNTIME_ACTIONS:
            raise UsageError(f"unsupported action: {action!r}")
        # systemctl through the transaction (journaled, undoable), never a shell string.
        done = []
        for unit in self.units(name):
            undo = {"start": ["systemctl", "stop", unit], "stop": ["systemctl", "start", unit]}
            tx.run(
                ["systemctl", action, unit], undo=undo.get(action), description=f"{action} {unit}"
            )
            done.append(unit)
        return f"systemctl {action} {' '.join(done)}"

    def health(self, name: str) -> bool:
        obj = self._registry().get(name)
        if obj is not None and callable(getattr(obj, "health", None)):
            try:
                result = to_data(call_flex(obj.health, self.ctx))
            except (LocalAIError, OSError):
                return False
            if isinstance(result, dict):
                return bool(pick(result, "ok", "healthy", default=False))
            if isinstance(result, list):  # runtimes.base: list[HealthResult]
                return bool(result) and all(
                    bool(pick(r, "ok", "healthy", default=False))
                    if isinstance(r, dict)
                    else bool(r)
                    for r in result
                )
            return bool(result)
        cfg = self._configured().get(name)
        if cfg is None:
            return False
        path = "/api/version" if name == "ollama" else "/health"
        return self._http_get(f"http://{cfg.host}:{cfg.port}{path}") == 200

    def logs(self, name: str, lines: int = 200) -> builtins.list[str]:
        self._check_name(name)
        argv = ["journalctl"]
        for unit in self.units(name):
            argv += ["--unit", unit]
        argv += [
            "--lines",
            str(max(1, min(lines, 2000))),
            "--no-pager",
            "--output",
            "short-iso",
        ]
        try:
            res = self.ctx.cmd.run(argv, mutating=False, check=False, timeout=15)
        except CommandError as exc:
            raise ServiceUnavailable(f"journalctl failed: {exc.message}") from exc
        if res.returncode != 0:
            raise ServiceUnavailable(
                f"journalctl exited {res.returncode}: {res.stderr.strip()[:200]}",
                hint="the console user needs the systemd-journal group",
            )
        return [redact(line) for line in res.stdout.splitlines()]

    def served_model(self, name: str) -> str | None:
        obj = self._registry().get(name)
        for attr in ("served_model", "current_model"):
            fn = getattr(obj, attr, None) if obj is not None else None
            if callable(fn):
                try:
                    value = call_flex(fn, self.ctx)
                    return str(value) if value else None
                except (LocalAIError, OSError):
                    return None
        for sel in self.ctx.settings.models.selected:
            if (sel.runtime or self.ctx.settings.runtimes.default) == name:
                return sel.alias or sel.id
        return None

    def set_served_model(self, tx: Transaction, name: str, model_id: str) -> None:
        self._check_name(name)
        obj = self._registry().get(name)
        for attr in ("switch_model", "set_model", "serve_model"):
            fn = getattr(obj, attr, None) if obj is not None else None
            if callable(fn):
                call_flex(fn, self.ctx, tx=tx, model_id=model_id, model=model_id)
                return
        from local_ai_infra.webadmin.operations import ConfigEditor

        ConfigEditor(self.ctx).set_served_model(tx, name, model_id)


def _http_status(url: str) -> int:
    import httpx

    try:
        return httpx.get(url, timeout=3.0).status_code
    except httpx.HTTPError:
        return 0


# -- usage ------------------------------------------------------------------------------
# Counter names per runtime (observability.md §2, verified 2026-12-15).
USAGE_METRICS: Mapping[str, tuple[str, ...]] = {
    "prompt_tokens": (
        "llamacpp:prompt_tokens_total",
        "vllm:prompt_tokens_total",
        "sglang:prompt_tokens_total",
    ),
    "generated_tokens": (
        "llamacpp:tokens_predicted_total",
        "vllm:generation_tokens_total",
        "sglang:generation_tokens_total",
    ),
    "requests": ("vllm:request_success_total", "llamacpp:n_decode_total"),
    "running": (
        "llamacpp:requests_processing",
        "vllm:num_requests_running",
        "sglang:num_running_reqs",
    ),
}
_PROM_LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+([-+0-9.eEinfNa]+)")
_PROM_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def parse_prometheus(text: str) -> list[tuple[str, dict[str, str], float]]:
    samples = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = _PROM_LINE.match(line)
        if not m:
            continue
        labels = dict(_PROM_LABEL.findall(m.group(2) or ""))
        try:
            samples.append((m.group(1), labels, float(m.group(3))))
        except ValueError:
            continue
    return samples


def usage_from_metrics(runtime: str, text: str) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for name, labels, value in parse_prometheus(text):
        for field_name, metric_names in USAGE_METRICS.items():
            if name in metric_names:
                model = labels.get("model_name") or labels.get("model") or "(all models)"
                row = rows.setdefault(model, {"runtime": runtime, "model": model})
                row[field_name] = row.get(field_name, 0.0) + value
    return list(rows.values())


class UsageAdapter:
    """Counters scraped from the runtimes' native ``/metrics`` (since runtime start)."""

    def __init__(self, ctx: AppContext, fetch: Callable[[str], str | None] | None = None) -> None:
        self.ctx = ctx
        self._fetch = fetch or _http_text

    def usage(self) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        notes = [
            "Counters are cumulative since each runtime started; history and rates are in Grafana.",
        ]
        rts = self.ctx.settings.runtimes
        for key, name in RUNTIME_KEYS.items():
            cfg = getattr(rts, key)
            if not cfg.enabled:
                continue
            if name == "ollama":
                notes.append("ollama exposes no metrics endpoint (observability.md §2).")
                continue
            text = self._fetch(f"http://{cfg.host}:{cfg.port}/metrics")
            if text is None:
                hint = " (llama-server needs --metrics)" if name == "llama.cpp" else ""
                notes.append(f"{name}: /metrics not reachable{hint}.")
                continue
            found = usage_from_metrics(name, text)
            if not found:
                notes.append(f"{name}: no known usage counters in /metrics.")
            rows.extend(found)
        return {"rows": rows, "notes": notes, "source": "runtime /metrics"}


def probes_from_metrics(text: str) -> list[dict[str, Any]]:
    """Rows from the metrics agent's ``local_ai_probe_*`` series (monitoring/agent.py)."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for name, labels, value in parse_prometheus(text):
        if not name.startswith("local_ai_probe_"):
            continue
        key = (labels.get("runtime", "?"), labels.get("model", "?"))
        row = rows.setdefault(key, {"runtime": key[0], "model": key[1]})
        if name == "local_ai_probe_success":
            row["ok"] = value >= 1
        elif name == "local_ai_probe_tokens_per_second":
            row["tokens_per_s"] = value
        elif name == "local_ai_probe_last_run_timestamp_seconds":
            row["time"] = value
        elif name == "local_ai_probe_ttft_seconds_sum":
            row["_ttft_sum"] = row.get("_ttft_sum", 0.0) + value
        elif name == "local_ai_probe_ttft_seconds_count":
            row["_ttft_count"] = row.get("_ttft_count", 0.0) + value
    result = []
    for row in rows.values():
        count = row.pop("_ttft_count", 0.0)
        total = row.pop("_ttft_sum", 0.0)
        row["ttft_ms"] = 1000.0 * total / count if count else None
        row.setdefault("ok", False)
        # A failed probe exports no throughput (and maybe no timestamp): the templates are
        # strict, so a missing key made the whole dashboard answer 500 right after login.
        row.setdefault("tokens_per_s", None)
        row.setdefault("time", None)
        result.append(row)
    return result


def _http_text(url: str) -> str | None:
    import httpx

    try:
        response = httpx.get(url, timeout=3.0)
    except httpx.HTTPError:
        return None
    return response.text if response.status_code == 200 else None


# -- logs and journal -------------------------------------------------------------------
class LogsAdapter:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def list_logs(self) -> list[dict[str, Any]]:
        base = self.ctx.paths.logs
        if not base.is_dir():
            return []
        rows = []
        for path in sorted(base.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True):
            st = path.stat()
            rows.append({"name": path.name, "size": st.st_size, "mtime": st.st_mtime})
        return rows[:500]

    def read_log(self, name: str, lines: int = 400) -> list[str]:
        if not LOG_NAME_RE.match(name):
            raise UsageError(f"invalid log name: {name!r}")
        path = self.ctx.paths.logs / name
        if not path.is_file():
            raise UsageError(f"no such log: {name}")
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - 512 * 1024))
            data = handle.read().decode("utf-8", errors="replace")
        return [redact(line) for line in data.splitlines()[-lines:]]

    def journal(self, limit: int = 50) -> list[dict[str, Any]]:
        base = self.ctx.paths.journal
        if not base.is_dir():
            return []
        rows = []
        for path in sorted(base.glob("*.json"), reverse=True)[:limit]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            rows.append(
                {
                    "op_id": data.get("op_id", path.stem),
                    "name": data.get("name"),
                    "status": data.get("status"),
                    "time": data.get("time"),
                    "steps": len(data.get("actions", [])),
                }
            )
        return rows


def build_services(ctx: AppContext) -> Services:
    """Default adapters wired to the real subsystems."""
    from local_ai_infra.webadmin.clients_view import ClientsAdapter
    from local_ai_infra.webadmin.security_view import SecurityAdapter

    return Services(
        system=HardwareAdapter(ctx),
        metrics=MetricsAdapter(ctx, disk_paths=[Path("/"), ctx.paths.models]),
        models=ModelsAdapter(ctx),
        runtimes=RuntimesAdapter(ctx),
        usage=UsageAdapter(ctx),
        logs=LogsAdapter(ctx),
        clients=ClientsAdapter(ctx),
        security=SecurityAdapter(ctx),
    )
