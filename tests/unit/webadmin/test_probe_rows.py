"""Probe rows parsed from the metrics agent always carry every key the templates read."""

from __future__ import annotations

from pathlib import Path

from local_ai_infra.webadmin.services import probes_from_metrics, telemetry_notes

FAILED_PROBE = """\
# Real host: the probe of a slow CPU model timed out -> no throughput series at all.
local_ai_probe_success{runtime="llama.cpp",model="qwen3-8b-gguf"} 0
local_ai_probe_ttft_seconds_sum{runtime="llama.cpp",model="qwen3-8b-gguf"} 0
local_ai_probe_ttft_seconds_count{runtime="llama.cpp",model="qwen3-8b-gguf"} 0
"""


def test_failed_probe_row_has_every_template_key() -> None:
    """The dashboard answered 500 ('dict object' has no attribute 'tokens_per_s')."""
    (row,) = probes_from_metrics(FAILED_PROBE)
    assert row == {
        "runtime": "llama.cpp",
        "model": "qwen3-8b-gguf",
        "ok": False,
        "ttft_ms": None,
        "tokens_per_s": None,
        "time": None,
    }


def test_telemetry_notes_only_for_loaded_drivers(tmp_path: Path) -> None:
    """No 'pynvml not installed' noise on a host whose NVIDIA GPU has no driver bound."""
    reasons = ["nvml: python module 'pynvml' not installed", "amdsmi: module missing", "x: y"]
    assert telemetry_notes(reasons, tmp_path) == ["GPU telemetry: x: y"]
    (tmp_path / "nvidia").mkdir()
    assert telemetry_notes(reasons, tmp_path)[0].startswith("GPU telemetry: nvml:")
    assert telemetry_notes(None, tmp_path) == []
