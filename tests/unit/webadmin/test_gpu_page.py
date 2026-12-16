"""GPU page without telemetry: GPUs of the inventory (PCI) with status and remediation."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.i18n import AVAILABLE_LANGUAGES, catalog
from local_ai_infra.webadmin.app import WebState

K2000 = {
    "kind": "gpu",
    "vendor": "NVIDIA Corporation",
    "model": "GK107GL [Quadro K2000]",
    "pci_address": "0000:01:00.0",
    "pci_id": "10de:0ffe",
    "driver": None,
}
T4 = {
    "kind": "gpu",
    "vendor": "NVIDIA Corporation",
    "model": "TU104GL [Tesla T4]",
    "pci_address": "0000:02:00.0",
    "pci_id": "10de:1eb8",
    "driver": None,
}


@pytest.fixture
def no_telemetry(web_state: WebState, monkeypatch: pytest.MonkeyPatch) -> WebState:
    monkeypatch.setattr(web_state.services.metrics, "snapshot", lambda: {"time": 0, "gpus": []})
    return web_state


def store(state: WebState, *gpus: dict[str, Any]) -> None:
    state.inventory.store({"inventory": {"accelerators": list(gpus)}})


def test_lists_pci_gpus_when_telemetry_is_empty(
    admin_client: TestClient, no_telemetry: WebState
) -> None:
    store(no_telemetry, K2000, T4)
    html = admin_client.get("/admin/gpu").text
    assert "GPUs on the PCI bus" in html
    assert "Quadro K2000" in html
    assert "Kepler" in html
    assert "3.0" in html
    assert "not supported by current CUDA (Kepler, compute capability 3.0)" in html
    assert "local-ai install --gpu-driver nvidia-driver-470-server" in html
    assert "no driver bound" in html
    assert "local-ai install --gpu-driver auto" in html
    assert "No GPU detected or no GPU telemetry available." not in html


def test_reboot_required_after_driver_install(
    admin_client: TestClient, no_telemetry: WebState
) -> None:
    ctx = no_telemetry.ctx
    boot = ctx.paths.host("/proc/sys/kernel/random/boot_id")
    boot.parent.mkdir(parents=True, exist_ok=True)
    boot.write_text("b1\n")
    ctx.paths.state.mkdir(parents=True, exist_ok=True)
    (ctx.paths.state / "gpu-driver.json").write_text(
        json.dumps({"installed": ["nvidia-driver-580-server-open"], "boot_id": "b1"})
    )
    store(no_telemetry, T4)
    html = admin_client.get("/admin/gpu").text
    assert "driver installed, reboot required" in html


def test_no_gpu_at_all(admin_client: TestClient, no_telemetry: WebState) -> None:
    html = admin_client.get("/admin/gpu").text
    assert "No GPU detected or no GPU telemetry available." in html
    assert "GPUs on the PCI bus" not in html


@pytest.mark.parametrize("lang", AVAILABLE_LANGUAGES)
def test_translated_in_every_language(
    admin_client: TestClient, no_telemetry: WebState, lang: str
) -> None:
    store(no_telemetry, K2000, T4)
    catalog.MISSES = set()
    try:
        admin_client.cookies.set("lang", lang)
        response = admin_client.get("/admin/gpu")
        assert response.status_code == 200
        assert not catalog.MISSES, sorted(catalog.MISSES)
    finally:
        catalog.MISSES = None
    if lang == "fr":
        assert "GPU présents sur le bus PCI" in response.text
