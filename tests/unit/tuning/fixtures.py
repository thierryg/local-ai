"""Realistic ``Inventory.to_dict()`` documents (shape of ``hardware/model.py``, 2026-12-15).

Each builder returns a fresh dict; :data:`STATES` holds the matching live host state
(sysctl values, governors, tuned...) that ``probe_host_state`` would read.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from local_ai_infra.tuning.facts import HostFacts, HostState

GIB = 1024**3


def _cpu(  # noqa: PLR0917 - fixture builder mirrors CpuInfo fields
    model: str,
    vendor: str,
    sockets: int,
    cores: int,
    threads: int,
    numa: int,
    flags: list[str],
    hypervisor: str | None = None,
) -> dict[str, Any]:
    return {
        "arch": "x86_64",
        "vendor": vendor,
        "model": model,
        "sockets": sockets,
        "physical_cores": cores,
        "threads": threads,
        "max_freq_mhz": 3500.0,
        "flags": flags,
        "numa_nodes": numa,
        "caches": [],
        "hypervisor": hypervisor,
        "container": None,
        "unknown": {},
    }


def _mem(total_gib: int, swap_gib: int, hugepages: int = 0) -> dict[str, Any]:
    return {
        "total_bytes": total_gib * GIB,
        "available_bytes": total_gib * GIB // 2,
        "swap_total_bytes": swap_gib * GIB,
        "swap_free_bytes": swap_gib * GIB,
        "hugepages_total": hugepages,
        "hugepages_free": hugepages,
        "hugepage_size_bytes": 2097152,
        "cgroup_version": "v2",
        "cgroup_memory_max_bytes": None,
        "pressure": {},
        "unknown": {},
    }


def _cpu_acc(vendor: str, model: str) -> dict[str, Any]:
    return {
        "kind": "cpu",
        "vendor": vendor,
        "model": model,
        "compute_api": ["cpu", "simd"],
        "usable_for_inference": True,
        "source": "procfs",
        "shared_memory": False,
    }


def _gpu(
    vendor: str,
    model: str,
    mem_gib: int | None,
    *,
    cc: str | None = None,
    pci: str = "0000:01:00.0",
    pci_id: str = "10de:2684",
    driver: str = "nvidia",
    segment: str | None = None,
    shared: bool = False,
    apis: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "kind": "gpu",
        "vendor": vendor,
        "model": model,
        "pci_address": pci,
        "pci_id": pci_id,
        "driver": driver,
        "driver_version": "580.95.05",
        "memory_bytes": mem_gib * GIB if mem_gib else None,
        "shared_memory": shared,
        "compute_api": apis or ["cuda", "vulkan"],
        "compute_capability": cc,
        "cuda_version": "13.0" if cc else None,
        "gfx_target": None,
        "segment": segment,
        "device_nodes": [],
        "device_nodes_accessible": True,
        "usable_for_inference": True,
        "source": "nvidia-smi" if cc else "sysfs",
        "notes": [],
    }


def _storage(
    disks: list[dict[str, Any]],
    store_dev: str | None,
    options: tuple[str, ...] = ("rw", "relatime"),
) -> dict[str, Any]:
    return {
        "model_store": "/var/lib/local-ai/models",
        "model_store_mount": {
            "mountpoint": "/var/lib",
            "device": f"/dev/{store_dev}",
            "fstype": "xfs",
            "options": list(options),
        },
        "model_store_free_bytes": 500 * GIB,
        "model_store_total_bytes": 1000 * GIB,
        "model_store_device": store_dev,
        "mounts": [],
        "block_devices": disks,
        "unknown": {},
    }


def _disk(name: str, *, nvme: bool, rotational: bool, scheduler: str) -> dict[str, Any]:
    return {
        "name": name,
        "size_bytes": 1000 * GIB,
        "rotational": rotational,
        "nvme": nvme,
        "model": "disk",
        "nr_requests": 1023,
        "scheduler": scheduler,
        "health": "passed",
        "health_details": {},
    }


def _software() -> dict[str, Any]:
    return {
        "python_version": "3.12.3",
        "kernel": "6.12.0",
        "libc": "glibc",
        "libc_version": "2.39",
        "systemd": True,
        "container_engines": {},
        "selinux": "enforcing",
        "apparmor": "disabled",
        "secure_boot": "enabled",
        "kernel_modules": {},
        "unknown": {},
    }


def _inv(
    cpu: dict[str, Any], mem: dict[str, Any], accs: list[dict[str, Any]], storage: dict[str, Any]
) -> dict[str, Any]:
    return {
        "cpu": cpu,
        "memory": mem,
        "accelerators": accs,
        "storage": storage,
        "network": {"interfaces": [], "unknown": {}},
        "software": _software(),
        "collected_at": "2026-12-15T10:00:00Z",
    }


def cpu_avx512_numa2() -> dict[str, Any]:
    flags = [
        "avx",
        "avx2",
        "fma",
        "f16c",
        "avx512f",
        "avx512bw",
        "avx512vl",
        "avx512_vnni",
        "amx_tile",
        "amx_bf16",
        "amx_int8",
    ]
    cpu = _cpu("Intel(R) Xeon(R) Platinum 8480+", "GenuineIntel", 2, 112, 224, 2, flags)
    return _inv(
        cpu,
        _mem(512, 8),
        [_cpu_acc("GenuineIntel", cpu["model"])],
        _storage(
            [
                _disk("nvme0n1", nvme=True, rotational=False, scheduler="mq-deadline"),
                _disk("sda", nvme=False, rotational=True, scheduler="mq-deadline"),
            ],
            "nvme0n1",
        ),
    )


def rtx_24gb() -> dict[str, Any]:
    cpu = _cpu(
        "AMD Ryzen 9 7950X 16-Core Processor",
        "AuthenticAMD",
        1,
        16,
        32,
        1,
        ["avx", "avx2", "fma", "avx512f", "avx512bw", "avx512vl", "avx512_bf16"],
    )
    gpu = _gpu("NVIDIA Corporation", "NVIDIA GeForce RTX 4090", 24, cc="8.9", segment="consumer")
    return _inv(
        cpu,
        _mem(64, 8),
        [_cpu_acc("AuthenticAMD", cpu["model"]), gpu],
        _storage(
            [_disk("nvme0n1", nvme=True, rotational=False, scheduler="none")],
            "nvme0n1",
            ("rw", "noatime"),
        ),
    )


def dc_4x_h100() -> dict[str, Any]:
    cpu = _cpu(
        "AMD EPYC 9654 96-Core Processor",
        "AuthenticAMD",
        2,
        192,
        384,
        2,
        ["avx", "avx2", "fma", "avx512f", "avx512bw", "avx512vl"],
    )
    gpus = [
        _gpu(
            "NVIDIA Corporation",
            "NVIDIA H100 80GB HBM3",
            80,
            cc="9.0",
            pci=f"0000:{i + 1:02x}:00.0",
            pci_id="10de:2330",
            segment="datacenter",
        )
        for i in range(4)
    ]
    return _inv(
        cpu,
        _mem(1024, 0),
        [_cpu_acc("AuthenticAMD", cpu["model"]), *gpus],
        _storage(
            [_disk(f"nvme{i}n1", nvme=True, rotational=False, scheduler="none") for i in range(2)],
            "nvme0n1",
        ),
    )


def amd_radeon() -> dict[str, Any]:
    cpu = _cpu(
        "AMD Ryzen 7 7700X 8-Core Processor",
        "AuthenticAMD",
        1,
        8,
        16,
        1,
        ["avx", "avx2", "fma", "avx512f"],
    )
    gpu = _gpu(
        "Advanced Micro Devices, Inc. [AMD/ATI]",
        "Radeon RX 7900 XTX",
        24,
        pci_id="1002:744c",
        driver="amdgpu",
        segment="consumer",
        apis=["rocm", "hip", "vulkan"],
    )
    gpu["gfx_target"] = "gfx1100"
    return _inv(
        cpu,
        _mem(32, 4),
        [_cpu_acc("AuthenticAMD", cpu["model"]), gpu],
        _storage([_disk("nvme0n1", nvme=True, rotational=False, scheduler="none")], "nvme0n1"),
    )


def intel_arc_npu() -> dict[str, Any]:
    cpu = _cpu(
        "Intel(R) Core(TM) Ultra 7 155H",
        "GenuineIntel",
        1,
        16,
        22,
        1,
        ["avx", "avx2", "fma", "avx_vnni"],
    )
    arc = _gpu(
        "Intel Corporation",
        "Intel Arc A770",
        16,
        pci="0000:03:00.0",
        pci_id="8086:56a0",
        driver="xe",
        segment="discrete",
        apis=["sycl", "level-zero", "vulkan"],
    )
    npu = {
        "kind": "npu",
        "vendor": "Intel Corporation",
        "model": "Meteor Lake NPU",
        "pci_address": "0000:00:0b.0",
        "driver": "intel_vpu",
        "usable_for_inference": True,
    }
    return _inv(
        cpu,
        _mem(32, 8),
        [_cpu_acc("GenuineIntel", cpu["model"]), arc, npu],
        _storage([_disk("nvme0n1", nvme=True, rotational=False, scheduler="none")], "nvme0n1"),
    )


def laptop_low_ram() -> dict[str, Any]:
    cpu = _cpu(
        "Intel(R) Core(TM) i5-8250U CPU @ 1.60GHz",
        "GenuineIntel",
        1,
        4,
        8,
        1,
        ["avx", "avx2", "fma", "f16c"],
    )
    igpu = _gpu(
        "Intel Corporation",
        "UHD Graphics 620",
        None,
        pci="0000:00:02.0",
        pci_id="8086:5917",
        driver="i915",
        segment="integrated",
        shared=True,
        apis=["vulkan", "opencl"],
    )
    return _inv(
        cpu,
        _mem(8, 0),
        [_cpu_acc("GenuineIntel", cpu["model"]), igpu],
        _storage([_disk("nvme0n1", nvme=True, rotational=False, scheduler="none")], "nvme0n1"),
    )


def vm_no_hugepages() -> dict[str, Any]:
    cpu = _cpu(
        "AMD EPYC-Milan Processor",
        "AuthenticAMD",
        1,
        8,
        8,
        1,
        ["avx", "avx2", "fma", "hypervisor"],
        hypervisor="kvm",
    )
    return _inv(
        cpu,
        _mem(32, 2, hugepages=0),
        [_cpu_acc("AuthenticAMD", cpu["model"])],
        _storage([_disk("vda", nvme=False, rotational=False, scheduler="none")], "vda"),
    )


BUILDERS = {
    "cpu_avx512_numa2": cpu_avx512_numa2,
    "rtx_24gb": rtx_24gb,
    "dc_4x_h100": dc_4x_h100,
    "amd_radeon": amd_radeon,
    "intel_arc_npu": intel_arc_npu,
    "laptop_low_ram": laptop_low_ram,
    "vm_no_hugepages": vm_no_hugepages,
}

_SERVER_SYSCTL = {
    "vm.swappiness": "60",
    "vm.overcommit_memory": "0",
    "vm.max_map_count": "65530",
    "net.core.somaxconn": "4096",
}

STATES: dict[str, HostState] = {
    "cpu_avx512_numa2": HostState(
        sysctl=_SERVER_SYSCTL,
        thp_mode="always",
        governors=("powersave",) * 2,
        available_governors=("performance", "powersave"),
        tuned_available=True,
        tuned_profile="balanced",
        distro_family="redhat",
        systemctl=True,
        numa_cpulists={0: "0-55,112-167", 1: "56-111,168-223"},
    ),
    "rtx_24gb": HostState(
        sysctl=_SERVER_SYSCTL,
        thp_mode="madvise",
        governors=("schedutil",),
        available_governors=("performance", "schedutil"),
        cpupower_available=True,
        persistenced_unit=True,
        persistenced_enabled=False,
        distro_family="debian",
        systemctl=True,
        pcie_links={"0000:01:00.0": ("2.5 GT/s PCIe", "16.0 GT/s PCIe", "16", "16")},
    ),
    "dc_4x_h100": HostState(
        sysctl=_SERVER_SYSCTL,
        thp_mode="madvise",
        governors=("performance",),
        available_governors=("performance", "powersave"),
        tuned_available=True,
        tuned_profile="accelerator-performance",
        persistenced_unit=True,
        persistenced_enabled=True,
        distro_family="redhat",
        systemctl=True,
        numa_cpulists={0: "0-95,192-287", 1: "96-191,288-383"},
    ),
    "amd_radeon": HostState(
        sysctl=_SERVER_SYSCTL,
        thp_mode="madvise",
        governors=("schedutil",),
        available_governors=("performance", "schedutil"),
        cpupower_available=False,
        distro_family="debian",
        systemctl=True,
    ),
    "intel_arc_npu": HostState(
        sysctl=_SERVER_SYSCTL,
        thp_mode="madvise",
        governors=("powersave",),
        available_governors=("performance", "powersave"),
        cpupower_available=True,
        battery=True,
        distro_family="debian",
        systemctl=True,
    ),
    "laptop_low_ram": HostState(
        sysctl=_SERVER_SYSCTL,
        thp_mode="madvise",
        governors=("powersave",),
        available_governors=("performance", "powersave"),
        cpupower_available=True,
        battery=True,
        distro_family="debian",
        systemctl=True,
    ),
    "vm_no_hugepages": HostState(
        sysctl=_SERVER_SYSCTL,
        thp_mode="madvise",
        governors=(),
        available_governors=(),
        distro_family="debian",
        systemctl=True,
    ),
}


def facts(name: str, **state_overrides: Any) -> HostFacts:
    state = replace(STATES[name], **state_overrides) if state_overrides else STATES[name]
    return HostFacts.from_inventory_dict(BUILDERS[name]()).with_state(state)
