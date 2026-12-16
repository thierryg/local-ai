"""Probe rows parsed from the metrics agent always carry every key the templates read."""

from __future__ import annotations

from local_ai_infra.webadmin.services import probes_from_metrics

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
