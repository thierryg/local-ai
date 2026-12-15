"""Live GPU telemetry through vendor bindings (Strategy pattern, one class per vendor).

Sources (docs/research/observability.md §5.1, verified 2026-12-15):

* NVIDIA: ``nvidia-ml-py`` (import name ``pynvml``; *not* the deprecated ``pynvml`` PyPI
  project). Optional dependency ``local-ai-infra[nvidia]``.
* AMD: ``amdsmi`` (shipped with ROCm, not on PyPI). Field names follow amdsmi 6.x/7.x; calls
  are wrapped so a missing field degrades to ``None`` instead of failing the sample.

``nvidia-smi`` / ``rocm-smi`` text is never parsed. When no binding is importable or no
device answers, the result is ``available=False`` with the reasons, so commands can say
*why* (driver missing, binding missing, no device).

On hosts with a supported vendor exporter (DCGM exporter, AMD Device Metrics Exporter) the
exporter remains the source of record for Prometheus; this module serves the CLI and the
per-process VRAM attribution of the agent.
"""

from __future__ import annotations

import importlib
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from types import ModuleType
from typing import Any, ClassVar

Importer = Callable[[str], ModuleType]


class GpuUnavailable(Exception):
    """The backend cannot be used on this host; ``str(exc)`` is the reason."""


@dataclass(frozen=True)
class GpuProcess:
    pid: int
    used_bytes: int | None


@dataclass
class GpuDevice:
    index: int
    vendor: str
    name: str
    uuid: str | None = None
    utilization_percent: float | None = None
    memory_utilization_percent: float | None = None
    memory_used_bytes: int | None = None
    memory_total_bytes: int | None = None
    temperature_celsius: float | None = None
    power_watts: float | None = None
    power_limit_watts: float | None = None
    ecc_corrected: int | None = None
    ecc_uncorrected: int | None = None
    processes: list[GpuProcess] = field(default_factory=list)

    @property
    def memory_used_ratio(self) -> float | None:
        if self.memory_used_bytes is None or not self.memory_total_bytes:
            return None
        return self.memory_used_bytes / self.memory_total_bytes


@dataclass
class GpuReport:
    backend: str | None
    devices: list[GpuDevice] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return self.backend is not None

    def process_memory(self) -> dict[int, int]:
        """Map PID -> GPU memory in bytes, summed over devices."""
        usage: dict[int, int] = {}
        for device in self.devices:
            for proc in device.processes:
                if proc.used_bytes is not None:
                    usage[proc.pid] = usage.get(proc.pid, 0) + proc.used_bytes
        return usage

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "backend": self.backend,
            "reasons": list(self.reasons),
            "devices": [
                asdict(d) | {"memory_used_ratio": d.memory_used_ratio} for d in self.devices
            ],
        }


class GpuBackend(ABC):
    name: ClassVar[str]

    @abstractmethod
    def read(self) -> list[GpuDevice]:
        """Return one record per device; raise :class:`GpuUnavailable` on fatal errors."""

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release the library (called once by the owner)."""


def _import(importer: Importer, module: str, hint: str) -> ModuleType:
    try:
        return importer(module)
    except ImportError as exc:
        raise GpuUnavailable(f"python module {module!r} not installed ({hint})") from exc


class NvmlBackend(GpuBackend):
    name = "nvml"

    def __init__(self, importer: Importer = importlib.import_module) -> None:
        self.nv = _import(importer, "pynvml", "pip install 'local-ai-infra[nvidia]'")
        self._error: type[BaseException] = getattr(self.nv, "NVMLError", OSError)
        try:
            self.nv.nvmlInit()
        except self._error as exc:
            raise GpuUnavailable(f"NVML init failed: {exc} (NVIDIA driver loaded?)") from exc

    def _call(self, func: str, *args: Any) -> Any:
        try:
            return getattr(self.nv, func)(*args)
        except self._error:
            return None  # NotSupported / NoPermission on this device: leave the field empty

    def read(self) -> list[GpuDevice]:
        try:
            count = int(self.nv.nvmlDeviceGetCount())
        except self._error as exc:
            raise GpuUnavailable(f"NVML device count failed: {exc}") from exc
        devices = []
        for index in range(count):
            handle = self.nv.nvmlDeviceGetHandleByIndex(index)
            name = self._call("nvmlDeviceGetName", handle)
            device = GpuDevice(
                index=index,
                vendor="nvidia",
                name=name.decode() if isinstance(name, bytes) else str(name or "unknown"),
                uuid=_text(self._call("nvmlDeviceGetUUID", handle)),
            )
            util = self._call("nvmlDeviceGetUtilizationRates", handle)
            if util is not None:
                device.utilization_percent = float(util.gpu)
                device.memory_utilization_percent = float(util.memory)
            mem = self._call("nvmlDeviceGetMemoryInfo", handle)
            if mem is not None:
                device.memory_used_bytes = int(mem.used)
                device.memory_total_bytes = int(mem.total)
            temp = self._call(
                "nvmlDeviceGetTemperature", handle, getattr(self.nv, "NVML_TEMPERATURE_GPU", 0)
            )
            device.temperature_celsius = float(temp) if temp is not None else None
            power = self._call("nvmlDeviceGetPowerUsage", handle)  # milliwatts
            device.power_watts = power / 1000.0 if power is not None else None
            limit = self._call("nvmlDeviceGetEnforcedPowerLimit", handle)  # milliwatts
            device.power_limit_watts = limit / 1000.0 if limit is not None else None
            volatile = getattr(self.nv, "NVML_VOLATILE_ECC", 0)
            corrected = self._call(
                "nvmlDeviceGetTotalEccErrors",
                handle,
                getattr(self.nv, "NVML_MEMORY_ERROR_TYPE_CORRECTED", 0),
                volatile,
            )
            uncorrected = self._call(
                "nvmlDeviceGetTotalEccErrors",
                handle,
                getattr(self.nv, "NVML_MEMORY_ERROR_TYPE_UNCORRECTED", 1),
                volatile,
            )
            device.ecc_corrected = int(corrected) if corrected is not None else None
            device.ecc_uncorrected = int(uncorrected) if uncorrected is not None else None
            seen: set[int] = set()
            for func in (
                "nvmlDeviceGetComputeRunningProcesses",
                "nvmlDeviceGetGraphicsRunningProcesses",
            ):
                for proc in self._call(func, handle) or []:
                    pid = int(proc.pid)
                    if pid in seen:
                        continue
                    seen.add(pid)
                    used = getattr(proc, "usedGpuMemory", None)
                    device.processes.append(GpuProcess(pid, int(used) if used else None))
            devices.append(device)
        return devices

    def close(self) -> None:
        self._call("nvmlShutdown")


class AmdSmiBackend(GpuBackend):
    name = "amdsmi"

    def __init__(self, importer: Importer = importlib.import_module) -> None:
        self.amd = _import(importer, "amdsmi", "installed with ROCm >= 6")
        self._error: type[BaseException] = getattr(self.amd, "AmdSmiException", OSError)
        try:
            self.amd.amdsmi_init()
        except self._error as exc:
            raise GpuUnavailable(f"amdsmi init failed: {exc} (amdgpu driver loaded?)") from exc

    def _call(self, func: str, *args: Any) -> Any:
        try:
            return getattr(self.amd, func)(*args)
        except (self._error, AttributeError, KeyError, TypeError):
            return None

    def read(self) -> list[GpuDevice]:
        handles = self._call("amdsmi_get_processor_handles") or []
        devices = []
        for index, handle in enumerate(handles):
            asic = self._call("amdsmi_get_gpu_asic_info", handle) or {}
            device = GpuDevice(
                index=index,
                vendor="amd",
                name=str(asic.get("market_name") or "AMD GPU"),
                uuid=_text(self._call("amdsmi_get_gpu_device_uuid", handle)),
            )
            activity = self._call("amdsmi_get_gpu_activity", handle) or {}
            device.utilization_percent = _num(activity.get("gfx_activity"))
            device.memory_utilization_percent = _num(activity.get("umc_activity"))
            vram = self._call("amdsmi_get_gpu_vram_usage", handle) or {}
            if vram.get("vram_total") is not None:  # MiB in amdsmi
                device.memory_total_bytes = int(vram["vram_total"]) * 1024 * 1024
                device.memory_used_bytes = int(vram.get("vram_used", 0)) * 1024 * 1024
            temp_type = getattr(getattr(self.amd, "AmdSmiTemperatureType", None), "EDGE", 0)
            metric = getattr(getattr(self.amd, "AmdSmiTemperatureMetric", None), "CURRENT", 0)
            device.temperature_celsius = _num(
                self._call("amdsmi_get_temp_metric", handle, temp_type, metric)
            )
            power = self._call("amdsmi_get_power_info", handle) or {}
            device.power_watts = _num(
                power.get("current_socket_power") or power.get("average_socket_power")
            )
            limit = _num(power.get("power_limit"))
            # amdsmi reports the limit in microwatts on recent releases (watts on older ones).
            device.power_limit_watts = limit / 1e6 if limit and limit > 1e5 else limit
            for proc in self._call("amdsmi_get_gpu_process_list", handle) or []:
                if isinstance(proc, dict) and "pid" in proc:
                    usage = proc.get("memory_usage") or {}
                    vram_used = usage.get("vram_mem") if isinstance(usage, dict) else None
                    device.processes.append(
                        GpuProcess(int(proc["pid"]), int(vram_used) if vram_used else None)
                    )
            devices.append(device)
        return devices

    def close(self) -> None:
        self._call("amdsmi_shut_down")


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


def _num(value: Any) -> float | None:
    if value is None or value == "N/A":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


GPU_BACKENDS: tuple[Callable[[Importer], GpuBackend], ...] = (NvmlBackend, AmdSmiBackend)
"""Registry, tried in order; the first backend that initializes AND sees a device wins."""


class GpuProbe:
    """Owns the selected backend across samples (NVML init is not free)."""

    def __init__(
        self,
        importer: Importer = importlib.import_module,
        backends: tuple[Callable[[Importer], GpuBackend], ...] = GPU_BACKENDS,
    ) -> None:
        self._importer = importer
        self._factories = backends
        self._backend: GpuBackend | None = None
        self._reasons: list[str] = []
        self._resolved = False

    def _resolve(self) -> None:
        self._resolved = True
        for factory in self._factories:
            try:
                backend = factory(self._importer)
            except GpuUnavailable as exc:
                self._reasons.append(f"{getattr(factory, 'name', factory)}: {exc}")
                continue
            try:
                found = backend.read()
            except GpuUnavailable as exc:
                self._reasons.append(f"{backend.name}: {exc}")
                backend.close()
                continue
            if found:
                self._backend = backend
                return
            self._reasons.append(f"{backend.name}: no device")
            backend.close()

    def read(self) -> GpuReport:
        if not self._resolved:
            self._resolve()
        if self._backend is None:
            return GpuReport(None, reasons=list(self._reasons) or ["no GPU backend"])
        try:
            return GpuReport(self._backend.name, self._backend.read())
        except GpuUnavailable as exc:
            return GpuReport(None, reasons=[f"{self._backend.name}: {exc}"])

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None
