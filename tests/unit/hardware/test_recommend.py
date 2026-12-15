from __future__ import annotations

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.hardware import collect_inventory, recommend
from local_ai_infra.hardware.model import GIB, Accelerator, AcceleratorKind, Inventory
from local_ai_infra.hardware.recommend import (
    BPW_Q4_K_M,
    fmt_params,
    kv_bytes_per_token,
    layers_for,
    max_params,
    memory_needed,
    summarize,
)
from local_ai_infra.settings import Settings
from tests.conftest import FakeRunner
from tests.unit.hardware import conftest as sc
from tests.unit.hardware.conftest import HostTree


def test_layer_and_kv_heuristics_match_reference_models() -> None:
    # models.md §5.3: Llama 3.1 8B = 32 layers, 128 KiB/token at FP16.
    assert layers_for(8) in range(30, 34)
    assert abs(kv_bytes_per_token(8) - 128 * 1024) / (128 * 1024) < 0.1
    assert layers_for(70) in range(76, 86)
    assert layers_for(0.5) == 16


def test_memory_needed_weights_formula() -> None:
    # weights only: 8e9 * 4.85 / 8 bytes
    assert memory_needed(8, bpw=BPW_Q4_K_M, context=0, parallel=1, overhead=0) == pytest.approx(
        8e9 * 4.85 / 8
    )


def test_max_params_is_monotonic_and_bounded() -> None:
    small = max_params(8 * GIB, bpw=BPW_Q4_K_M, overhead=0)
    big = max_params(24 * GIB, bpw=BPW_Q4_K_M, overhead=0)
    assert 0 < small < big
    assert memory_needed(big, bpw=BPW_Q4_K_M, context=8192, parallel=1, overhead=0) <= 24 * GIB
    assert max_params(10, bpw=BPW_Q4_K_M, overhead=0) == 0.0


@pytest.mark.parametrize(("value", "text"), [(0.4, "0.4"), (7.8, "7.5"), (34.9, "34")])
def test_fmt_params(value: float, text: str) -> None:
    assert fmt_params(value) == text


def test_rtx4090_class(tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext) -> None:
    sc.scenario_nvidia_workstation(tree, fake_runner)
    rec = recommend(collect_inventory(app_ctx), Settings())
    assert rec.runtime == "llama.cpp"
    assert rec.llama_cpp_backend == "cuda"
    # 24 GiB * 0.9 - 1 GiB ~= 20.6 GiB -> roughly 25-32B at Q4_K_M with 8k context.
    assert 20 <= rec.max_params_b <= 34
    assert rec.model_class.startswith("up to ~")
    assert "Q4_K_M with 8k context" in rec.model_class
    assert rec.offload_class is not None  # 128 GiB RAM allows partial offload
    assert rec.concurrency_hint >= 2
    assert "Estimates only" in rec.disclaimer
    rows = dict(summarize(rec))
    assert rows["llama.cpp backend"] == "cuda"


def test_safety_margin_reduces_class(
    tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext
) -> None:
    sc.scenario_nvidia_workstation(tree, fake_runner)
    inv = collect_inventory(app_ctx)
    loose = recommend(inv, Settings.model_validate({"models": {"vram_safety_margin": 0.0}}))
    tight = recommend(inv, Settings.model_validate({"models": {"vram_safety_margin": 0.5}}))
    assert tight.max_params_b < loose.max_params_b


def test_two_h100_with_container_engine_prefers_vllm(
    tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext
) -> None:
    sc.scenario_nvidia_workstation(tree, fake_runner, csv="nvidia-smi-query-2gpu.csv")
    fake_runner.available.add("podman")
    rec = recommend(collect_inventory(app_ctx), Settings())
    assert rec.runtime == "vLLM"
    assert "2 x" in rec.device
    assert rec.concurrency_hint > 8


def test_amd_instinct_prefers_vllm(
    tree: HostTree, fake_runner: FakeRunner, app_ctx: AppContext
) -> None:
    sc.scenario_amd_radeon(tree, fake_runner, kfd="kfd-node-gfx942.properties")
    rec = recommend(collect_inventory(app_ctx), Settings())
    assert (rec.runtime, rec.llama_cpp_backend) == ("vLLM", "rocm")


def test_cpu_only_small_machine(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base().memory("meminfo-6g-noswap")
    rec = recommend(collect_inventory(app_ctx), Settings())
    assert rec.runtime == "llama.cpp"
    assert rec.llama_cpp_backend == "cpu"
    assert rec.device == "system RAM"
    assert rec.max_params_b < 8
    assert rec.concurrency_hint <= 4
    assert any("memory-bandwidth bound" in n for n in rec.notes)


def test_tiny_memory_is_reported(app_ctx: AppContext) -> None:
    inv = collect_inventory(app_ctx)  # empty tree: RAM unknown
    rec = recommend(inv, Settings())
    assert rec.model_class.startswith("below ~0.5B")
    assert rec.concurrency_hint == 0
    assert "too tight" in rec.context_hint


def test_unknown_vram_falls_back_to_ram(tree: HostTree, app_ctx: AppContext) -> None:
    tree.base()
    inv = collect_inventory(app_ctx)
    gpu = Accelerator(
        kind=AcceleratorKind.GPU,
        vendor="NVIDIA",
        model="X",
        compute_api=("cuda",),
        usable_for_inference=True,
    )
    inv2 = Inventory(
        inv.cpu, inv.memory, (*inv.accelerators, gpu), inv.storage, inv.network, inv.software
    )
    rec = recommend(inv2, Settings())
    assert any("GPU memory size unknown" in n for n in rec.notes)
