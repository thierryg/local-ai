"""Prometheus text format parser/renderer and runtime metric normalization."""

from __future__ import annotations

import math

import pytest

from local_ai_infra.monitoring.normalize import TARGETS, detect_runtime, normalize, summarize
from local_ai_infra.monitoring.prometheus import (
    Counter,
    Gauge,
    Histogram,
    MetricFamily,
    Registry,
    format_labels,
    format_value,
    parse_text,
)

VLLM = """\
# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="Qwen/Qwen3-8B"} 2.0
vllm:num_requests_waiting{engine="0",model_name="Qwen/Qwen3-8B"} 1.0
vllm:kv_cache_usage_perc{engine="0",model_name="Qwen/Qwen3-8B"} 0.42
# TYPE vllm:generation_tokens_total counter
vllm:generation_tokens_total{engine="0",model_name="Qwen/Qwen3-8B"} 12345.0
# TYPE vllm:time_to_first_token_seconds histogram
vllm:time_to_first_token_seconds_bucket{le="0.1",model_name="Qwen/Qwen3-8B"} 3.0
vllm:time_to_first_token_seconds_bucket{le="+Inf",model_name="Qwen/Qwen3-8B"} 4.0
vllm:time_to_first_token_seconds_sum{model_name="Qwen/Qwen3-8B"} 0.8
vllm:time_to_first_token_seconds_count{model_name="Qwen/Qwen3-8B"} 4.0
python_gc_objects_collected_total{generation="0"} 1.0
"""

OVMS = """\
# TYPE ovms_llm_ttft_milliseconds histogram
ovms_llm_ttft_milliseconds_bucket{api="chat",le="250"} 5
ovms_llm_ttft_milliseconds_bucket{api="chat",le="+Inf"} 6
ovms_llm_ttft_milliseconds_sum{api="chat"} 1200
ovms_llm_ttft_milliseconds_count{api="chat"} 6
ovms_kv_cache_utilization_percent{name="m"} 37.5
ovms_infer_req_queue_size{name="m"} 3
"""

LLAMA = """\
# HELP llamacpp:prompt_tokens_total Number of prompt tokens processed.
# TYPE llamacpp:prompt_tokens_total counter
llamacpp:prompt_tokens_total 100
llamacpp:tokens_predicted_total 400
llamacpp:predicted_tokens_seconds 41.5
llamacpp:requests_processing 1
llamacpp:requests_deferred 0
"""


def test_parse_labels_escapes_special_values_and_errors() -> None:
    text = (
        'm{a="x\\"y",b="line\\nnext",c="back\\\\slash",} 1 1700000000000\n'
        "n NaN\n"
        "o +Inf\n"
        'p{q="r"} 2 # {trace_id="abc"} 1.0\n'
        "q{bad} 1\n"
        "r\n"
        "{no_name} 1\n"
    )
    parsed = parse_text(text)
    m, n, o, p = parsed.samples
    assert dict(m.labels) == {"a": 'x"y', "b": "line\nnext", "c": "back\\slash"}
    assert m.timestamp_ms == 1_700_000_000_000
    assert math.isnan(n.value)
    assert o.value == math.inf
    assert p.value == 2.0
    assert len(parsed.errors) == 3


def test_types_and_helps() -> None:
    parsed = parse_text(VLLM)
    assert parsed.types["vllm:time_to_first_token_seconds"] == "histogram"  # noqa: S105
    assert parsed.helps["vllm:num_requests_running"].startswith("Number of requests")
    assert len(parsed.by_name("vllm:num_requests_running")) == 1


def test_format_helpers() -> None:
    assert format_value(3.0) == "3"
    assert format_value(0.25) == "0.25"
    assert format_value(math.inf) == "+Inf"
    assert format_value(-math.inf) == "-Inf"
    assert format_value(math.nan) == "NaN"
    assert format_labels({"a": 'q"\\\n'}) == '{a="q\\"\\\\\\n"}'
    assert format_labels({}) == ""


def test_registry_renders_and_round_trips() -> None:
    reg = Registry()
    gauge = reg.register(Gauge("local_ai_test_gauge", "A gauge\nwith newline", ("model",)))
    counter = reg.register(Counter("local_ai_test_total", "A counter", ("model",)))
    hist = reg.register(Histogram("local_ai_test_seconds", "A histogram", ("model",), (0.1, 1.0)))
    gauge.set({"model": 'odd"name'}, 2.5)
    counter.inc({"model": "a"})
    counter.inc({"model": "a"}, 2)
    for value in (0.05, 0.5, 5.0):
        hist.observe({"model": "a"}, value)
    reg.add_callback(lambda: [MetricFamily("local_ai_cb", "gauge", "cb", [("", (), 7.0)])])
    text = reg.render()
    assert "# HELP local_ai_test_gauge A gauge\\nwith newline" in text
    assert "# TYPE local_ai_test_seconds histogram" in text
    parsed = parse_text(text)
    assert parsed.errors == []
    values = {(s.name, tuple(sorted(s.labels.items()))): s.value for s in parsed.samples}
    assert values[("local_ai_test_gauge", (("model", 'odd"name'),))] == 2.5
    assert values[("local_ai_test_total", (("model", "a"),))] == 3.0
    assert values[("local_ai_test_seconds_bucket", (("le", "0.1"), ("model", "a")))] == 1
    assert values[("local_ai_test_seconds_bucket", (("le", "1"), ("model", "a")))] == 2
    assert values[("local_ai_test_seconds_bucket", (("le", "+Inf"), ("model", "a")))] == 3
    assert values[("local_ai_test_seconds_sum", (("model", "a"),))] == pytest.approx(5.55)
    assert values[("local_ai_cb", ())] == 7.0
    gauge.clear()
    assert "local_ai_test_gauge{" not in reg.render()


def test_metric_validation() -> None:
    with pytest.raises(ValueError, match="invalid metric name"):
        Gauge("1bad", "x")
    with pytest.raises(ValueError, match="_total"):
        Counter("local_ai_requests", "x")
    counter = Counter("local_ai_x_total", "x", ("a",))
    with pytest.raises(ValueError, match="labels"):
        counter.inc({"b": "1"})
    with pytest.raises(ValueError, match="only increase"):
        counter.inc({"a": "1"}, -1)


def test_normalize_vllm() -> None:
    parsed = parse_text(VLLM)
    assert detect_runtime(parsed) == "vllm"
    samples = normalize(parsed)
    names = {s.name for s in samples}
    assert "local_ai_runtime_requests_running" in names
    assert "local_ai_runtime_ttft_seconds_bucket" in names
    assert all(dict(s.labels)["runtime"] == "vllm" for s in samples)
    assert not any("python_gc" in s.source for s in samples)
    summary = summarize(samples)
    assert summary["local_ai_runtime_kv_cache_usage_ratio"] == 0.42
    assert summary["local_ai_runtime_generation_tokens_total"] == 12345
    assert summary["local_ai_runtime_ttft_seconds_mean"] == pytest.approx(0.2)


def test_normalize_ovms_rescales_units() -> None:
    samples = normalize(parse_text(OVMS))
    buckets = {dict(s.labels)["le"]: s.value for s in samples if s.name.endswith("_bucket")}
    assert buckets == {"0.25": 5, "+Inf": 6}
    summary = summarize(samples)
    assert summary["local_ai_runtime_ttft_seconds_mean"] == pytest.approx(0.2)
    assert summary["local_ai_runtime_kv_cache_usage_ratio"] == pytest.approx(0.375)
    assert summary["local_ai_runtime_requests_waiting"] == 3


def test_normalize_llama_cpp_and_unknown() -> None:
    summary = summarize(normalize(parse_text(LLAMA)))
    assert summary["local_ai_runtime_generation_tokens_total"] == 400
    assert summary["local_ai_runtime_generation_tokens_per_second"] == 41.5
    assert "local_ai_runtime_ttft_seconds_mean" not in summary  # no TTFT upstream
    assert normalize(parse_text("go_goroutines 10\n")) == []
    assert normalize(parse_text(LLAMA), runtime="vllm") == []


def test_target_catalog_units() -> None:
    for name, target in TARGETS.items():
        assert name.startswith("local_ai_runtime_")
        if target.kind == "counter":
            assert name.endswith("_total")
        if target.kind == "histogram":
            assert name.endswith("_seconds")
