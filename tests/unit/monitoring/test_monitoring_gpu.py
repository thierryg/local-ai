"""GPU backends with fake vendor modules (no driver, no device)."""

from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from local_ai_infra.monitoring.gpu import AmdSmiBackend, GpuProbe, GpuUnavailable, NvmlBackend


class NVMLError(Exception):
    pass


def fake_pynvml(*, init_fails: bool = False, devices: int = 1) -> ModuleType:
    mod = ModuleType("pynvml")
    mod.NVMLError = NVMLError  # type: ignore[attr-defined]
    mod.NVML_TEMPERATURE_GPU = 0  # type: ignore[attr-defined]
    mod.NVML_MEMORY_ERROR_TYPE_CORRECTED = 0  # type: ignore[attr-defined]
    mod.NVML_MEMORY_ERROR_TYPE_UNCORRECTED = 1  # type: ignore[attr-defined]
    mod.NVML_VOLATILE_ECC = 0  # type: ignore[attr-defined]
    calls: list[str] = []

    def init() -> None:
        calls.append("init")
        if init_fails:
            raise NVMLError("Driver Not Loaded")

    def ecc(handle: Any, kind: int, counter: int) -> int:
        raise NVMLError("Not Supported")  # consumer GPU

    funcs = {
        "nvmlInit": init,
        "nvmlShutdown": lambda: calls.append("shutdown"),
        "nvmlDeviceGetCount": lambda: devices,
        "nvmlDeviceGetHandleByIndex": lambda i: f"h{i}",
        "nvmlDeviceGetName": lambda h: b"NVIDIA RTX A500 Laptop GPU",
        "nvmlDeviceGetUUID": lambda h: "GPU-1234",
        "nvmlDeviceGetUtilizationRates": lambda h: SimpleNamespace(gpu=37, memory=12),
        "nvmlDeviceGetMemoryInfo": lambda h: SimpleNamespace(used=2 * 2**30, total=4 * 2**30),
        "nvmlDeviceGetTemperature": lambda h, s: 61,
        "nvmlDeviceGetPowerUsage": lambda h: 15500,
        "nvmlDeviceGetEnforcedPowerLimit": lambda h: 35000,
        "nvmlDeviceGetTotalEccErrors": ecc,
        "nvmlDeviceGetComputeRunningProcesses": lambda h: [
            SimpleNamespace(pid=42, usedGpuMemory=2**30),
            SimpleNamespace(pid=43, usedGpuMemory=None),
        ],
        "nvmlDeviceGetGraphicsRunningProcesses": lambda h: [
            SimpleNamespace(pid=42, usedGpuMemory=1)
        ],
    }
    for name, func in funcs.items():
        setattr(mod, name, func)
    mod.calls = calls  # type: ignore[attr-defined]
    return mod


def importer_for(**modules: ModuleType) -> Any:
    def importer(name: str) -> ModuleType:
        if name in modules:
            return modules[name]
        raise ImportError(name)

    return importer


def test_nvml_backend_reads_device() -> None:
    backend = NvmlBackend(importer_for(pynvml=fake_pynvml()))
    (device,) = backend.read()
    assert device.name == "NVIDIA RTX A500 Laptop GPU"
    assert device.utilization_percent == 37.0
    assert device.memory_used_ratio == 0.5
    assert device.temperature_celsius == 61.0
    assert (device.power_watts, device.power_limit_watts) == (15.5, 35.0)
    assert device.ecc_corrected is None  # NotSupported degrades to None
    assert [(p.pid, p.used_bytes) for p in device.processes] == [(42, 2**30), (43, None)]


def test_nvml_init_failure_is_unavailable() -> None:
    with pytest.raises(GpuUnavailable, match="Driver Not Loaded"):
        NvmlBackend(importer_for(pynvml=fake_pynvml(init_fails=True)))


def test_probe_reports_reasons_without_bindings() -> None:
    report = GpuProbe(importer=importer_for()).read()
    assert not report.available
    assert any("pynvml" in r for r in report.reasons)
    assert any("amdsmi" in r for r in report.reasons)
    assert report.to_dict()["available"] is False


def test_probe_skips_backend_without_devices_and_closes_it() -> None:
    mod = fake_pynvml(devices=0)
    report = GpuProbe(importer=importer_for(pynvml=mod)).read()
    assert not report.available
    assert "nvml: no device" in report.reasons
    assert mod.calls == ["init", "shutdown"]  # type: ignore[attr-defined]


def test_probe_selects_nvml_and_aggregates_process_memory() -> None:
    probe = GpuProbe(importer=importer_for(pynvml=fake_pynvml(devices=2)))
    report = probe.read()
    assert report.backend == "nvml"
    assert report.process_memory() == {42: 2 * 2**30}
    assert report.to_dict()["devices"][0]["memory_used_ratio"] == 0.5
    probe.close()


def test_amdsmi_backend() -> None:
    class AmdSmiException(Exception):
        pass

    mod = ModuleType("amdsmi")
    mod.AmdSmiException = AmdSmiException  # type: ignore[attr-defined]
    mod.AmdSmiTemperatureType = SimpleNamespace(EDGE=0)  # type: ignore[attr-defined]
    mod.AmdSmiTemperatureMetric = SimpleNamespace(CURRENT=0)  # type: ignore[attr-defined]

    def uuid(handle: Any) -> str:
        raise AmdSmiException("not supported")

    for name, func in {
        "amdsmi_init": lambda: None,
        "amdsmi_shut_down": lambda: None,
        "amdsmi_get_processor_handles": lambda: ["h0"],
        "amdsmi_get_gpu_asic_info": lambda h: {"market_name": "Instinct MI300X"},
        "amdsmi_get_gpu_device_uuid": uuid,
        "amdsmi_get_gpu_activity": lambda h: {"gfx_activity": 80, "umc_activity": "N/A"},
        "amdsmi_get_gpu_vram_usage": lambda h: {"vram_total": 196608, "vram_used": 98304},
        "amdsmi_get_temp_metric": lambda h, t, m: 55,
        "amdsmi_get_power_info": lambda h: {
            "current_socket_power": 400,
            "power_limit": 750_000_000,
        },
        "amdsmi_get_gpu_process_list": lambda h: [{"pid": 9, "memory_usage": {"vram_mem": 1024}}],
    }.items():
        setattr(mod, name, func)
    (device,) = AmdSmiBackend(importer_for(amdsmi=mod)).read()
    assert device.name == "Instinct MI300X"
    assert device.uuid is None
    assert device.utilization_percent == 80.0
    assert device.memory_utilization_percent is None
    assert device.memory_total_bytes == 192 * 2**30
    assert device.power_limit_watts == 750.0
    assert device.processes[0].used_bytes == 1024
