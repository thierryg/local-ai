"""Vendor Python bindings (NVML, AMD SMI) and psutil, exercised with in-process fakes."""

from __future__ import annotations

import dataclasses
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_infra.hardware import gpu, network
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import MIB
from tests.conftest import FakeRunner


class FakeNvml:
    class NVMLError(Exception):
        pass

    def __init__(self, fail_init: bool = False) -> None:
        self.fail_init = fail_init
        self.shutdown = False

    def nvmlInit(self) -> None:
        if self.fail_init:
            raise self.NVMLError("driver not loaded")

    def nvmlShutdown(self) -> None:
        self.shutdown = True

    def nvmlSystemGetDriverVersion(self) -> bytes:
        return b"620.73.04"

    def nvmlSystemGetCudaDriverVersion(self) -> int:
        return 13050

    def nvmlDeviceGetCount(self) -> int:
        return 1

    def nvmlDeviceGetHandleByIndex(self, index: int) -> int:
        return index

    def nvmlDeviceGetPciInfo(self, handle: int) -> Any:
        return SimpleNamespace(busId=b"00000000:01:00.0")

    def nvmlDeviceGetCudaComputeCapability(self, handle: int) -> tuple[int, int]:
        return (12, 0)

    def nvmlDeviceGetName(self, handle: int) -> str:
        return "NVIDIA RTX PRO 6000"

    def nvmlDeviceGetMemoryInfo(self, handle: int) -> Any:
        return SimpleNamespace(total=96 * 1024**3)


def test_nvml_devices() -> None:
    nvml = FakeNvml()
    data = gpu._nvml_devices(nvml)
    assert data == {
        "0000:01:00.0": {
            "name": "NVIDIA RTX PRO 6000",
            "memory": 96 * 1024**3,
            "driver": "620.73.04",
            "cuda": "13.5",
            "cc": "12.0",
            "source": "nvml",
        }
    }
    assert nvml.shutdown


def test_nvml_init_failure_is_empty() -> None:
    assert gpu._nvml_devices(FakeNvml(fail_init=True)) == {}


def test_live_host_prefers_nvml(env: ProbeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    live = dataclasses.replace(env, root=Path("/"))
    monkeypatch.setattr(gpu, "import_optional", lambda name: FakeNvml())
    data = gpu.NvidiaGpuProbe()._vendor_data(live)
    assert data["0000:01:00.0"]["source"] == "nvml"


def test_nvidia_smi_retries_without_compute_cap(env: ProbeEnv, fake_runner: FakeRunner) -> None:
    fake_runner.available.add("nvidia-smi")
    fake_runner.script[("nvidia-smi", f"--query-gpu={gpu.NVIDIA_SMI_FIELDS}")] = (
        2,
        "",
        'Field "compute_cap" is not a valid field to query.',
    )
    fake_runner.script[
        ("nvidia-smi", "--query-gpu=pci.bus_id,name,memory.total,driver_version")
    ] = (
        0,
        "00000000:01:00.0, Tesla T4, [N/A], 535.104.05\nbroken\n",
        "",
    )
    data = gpu._nvidia_smi_devices(env)
    assert data == {
        "0000:01:00.0": {"name": "Tesla T4", "driver": "535.104.05", "source": "nvidia-smi"}
    }


def test_nvidia_smi_failing_twice(env: ProbeEnv, fake_runner: FakeRunner) -> None:
    fake_runner.available.add("nvidia-smi")
    fake_runner.script[("nvidia-smi",)] = (9, "", "NVIDIA-SMI has failed")
    assert gpu._nvidia_smi_devices(env) == {}


def test_amdsmi_vram(env: ProbeEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = SimpleNamespace(
        amdsmi_init=lambda: None,
        amdsmi_shut_down=lambda: None,
        amdsmi_get_processor_handles=lambda: ["h0"],
        amdsmi_get_gpu_device_bdf=lambda h: "0000:03:00.0",
        amdsmi_get_gpu_vram_info=lambda h: {"vram_size": 24576},
    )
    monkeypatch.setattr(gpu, "import_optional", lambda name: fake)
    assert gpu._amdsmi_vram(env) == {}  # never on a relocated root
    live = dataclasses.replace(env, root=Path("/"))
    assert gpu._amdsmi_vram(live) == {"0000:03:00.0": 24576 * MIB}
    fake.amdsmi_get_gpu_vram_info = lambda h: {}
    assert gpu._amdsmi_vram(live) == {}  # KeyError -> sysfs fallback


def test_import_optional_missing() -> None:
    assert gpu.import_optional("definitely_not_installed_module_xyz") is None


def test_psutil_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    addrs = {
        "eth0": [
            SimpleNamespace(family=socket.AF_INET, address="192.168.0.10"),
            SimpleNamespace(family=socket.AF_INET6, address="fe80::1%eth0"),
            SimpleNamespace(family=socket.AF_PACKET, address="aa:bb:cc:dd:ee:ff"),
        ]
    }
    monkeypatch.setattr(network.psutil, "net_if_addrs", lambda: addrs)
    assert network._addresses() == {"eth0": ["192.168.0.10", "fe80::1"]}
