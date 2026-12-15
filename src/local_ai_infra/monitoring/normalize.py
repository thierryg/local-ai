"""Normalize native runtime metrics onto one ``local_ai_runtime_*`` schema.

Mapping source: docs/research/runtimes.md §17 and docs/research/observability.md §2
(verified 2026-12-15). Confidence follows the research: ``H`` read from upstream docs or
source, ``M`` partial (``vllm:num_requests_waiting``, OVMS ``scheduled_requests`` semantics).

The same mapping is implemented as Prometheus recording rules in
``monitoring/prometheus/rules/local-ai.rules.yml`` (preferred for dashboards: no re-export).
This module serves the CLI (``local-ai monitoring scrape``/``status``) and keeps both in sync:
a unit test checks every target below has a recording rule.

Ollama and mlx-lm expose no ``/metrics``: only synthetic probes and process metrics apply.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from local_ai_infra.monitoring.prometheus import ParsedMetrics, format_value

Kind = Literal["gauge", "counter", "histogram"]


@dataclass(frozen=True)
class Target:
    name: str
    kind: Kind
    unit: str
    help: str


TARGETS: dict[str, Target] = {
    t.name: t
    for t in (
        Target(
            "local_ai_runtime_requests_running", "gauge", "requests", "Requests being processed"
        ),
        Target("local_ai_runtime_requests_waiting", "gauge", "requests", "Requests queued"),
        Target("local_ai_runtime_kv_cache_usage_ratio", "gauge", "ratio", "KV cache usage (0-1)"),
        Target(
            "local_ai_runtime_prompt_tokens_total", "counter", "tokens", "Prompt tokens processed"
        ),
        Target("local_ai_runtime_generation_tokens_total", "counter", "tokens", "Tokens generated"),
        Target(
            "local_ai_runtime_generation_tokens_per_second",
            "gauge",
            "tokens/s",
            "Runtime-reported generation throughput",
        ),
        Target("local_ai_runtime_ttft_seconds", "histogram", "seconds", "Time to first token"),
        Target(
            "local_ai_runtime_inter_token_latency_seconds",
            "histogram",
            "seconds",
            "Inter-token latency (TPOT for OVMS)",
        ),
        Target(
            "local_ai_runtime_e2e_request_latency_seconds",
            "histogram",
            "seconds",
            "End-to-end request latency",
        ),
    )
}


@dataclass(frozen=True)
class Rule:
    runtime: str
    source: str
    target: str
    scale: float = 1.0
    confidence: str = "H"


RULES: tuple[Rule, ...] = (
    # vLLM (/metrics always on). kv_cache_usage_perc is a 0-1 ratio despite its name.
    Rule("vllm", "vllm:num_requests_running", "local_ai_runtime_requests_running"),
    Rule("vllm", "vllm:num_requests_waiting", "local_ai_runtime_requests_waiting", confidence="M"),
    Rule("vllm", "vllm:kv_cache_usage_perc", "local_ai_runtime_kv_cache_usage_ratio"),
    Rule("vllm", "vllm:prompt_tokens_total", "local_ai_runtime_prompt_tokens_total"),
    Rule("vllm", "vllm:generation_tokens_total", "local_ai_runtime_generation_tokens_total"),
    Rule("vllm", "vllm:time_to_first_token_seconds", "local_ai_runtime_ttft_seconds"),
    Rule(
        "vllm",
        "vllm:inter_token_latency_seconds",
        "local_ai_runtime_inter_token_latency_seconds",
    ),
    Rule(
        "vllm",
        "vllm:e2e_request_latency_seconds",
        "local_ai_runtime_e2e_request_latency_seconds",
    ),
    # SGLang (--enable-metrics). token_usage is the KV pool usage ratio.
    Rule("sglang", "sglang:num_running_reqs", "local_ai_runtime_requests_running"),
    Rule("sglang", "sglang:num_queue_reqs", "local_ai_runtime_requests_waiting"),
    Rule("sglang", "sglang:token_usage", "local_ai_runtime_kv_cache_usage_ratio"),
    Rule("sglang", "sglang:prompt_tokens_total", "local_ai_runtime_prompt_tokens_total"),
    Rule("sglang", "sglang:generation_tokens_total", "local_ai_runtime_generation_tokens_total"),
    Rule("sglang", "sglang:gen_throughput", "local_ai_runtime_generation_tokens_per_second"),
    Rule("sglang", "sglang:time_to_first_token_seconds", "local_ai_runtime_ttft_seconds"),
    Rule(
        "sglang",
        "sglang:inter_token_latency_seconds",
        "local_ai_runtime_inter_token_latency_seconds",
    ),
    Rule(
        "sglang",
        "sglang:e2e_request_latency_seconds",
        "local_ai_runtime_e2e_request_latency_seconds",
    ),
    # llama.cpp llama-server (--metrics). No TTFT histogram upstream: use the probes.
    Rule("llama.cpp", "llamacpp:requests_processing", "local_ai_runtime_requests_running"),
    Rule("llama.cpp", "llamacpp:requests_deferred", "local_ai_runtime_requests_waiting"),
    Rule("llama.cpp", "llamacpp:prompt_tokens_total", "local_ai_runtime_prompt_tokens_total"),
    Rule(
        "llama.cpp", "llamacpp:tokens_predicted_total", "local_ai_runtime_generation_tokens_total"
    ),
    Rule(
        "llama.cpp",
        "llamacpp:predicted_tokens_seconds",
        "local_ai_runtime_generation_tokens_per_second",
    ),
    # OpenVINO Model Server (--metrics_enable). Milliseconds and percent are rescaled.
    Rule(
        "ovms",
        "ovms_llm_scheduled_requests",
        "local_ai_runtime_requests_running",
        confidence="M",
    ),
    Rule("ovms", "ovms_infer_req_queue_size", "local_ai_runtime_requests_waiting"),
    Rule(
        "ovms", "ovms_kv_cache_utilization_percent", "local_ai_runtime_kv_cache_usage_ratio", 0.01
    ),
    Rule("ovms", "ovms_llm_ttft_milliseconds", "local_ai_runtime_ttft_seconds", 0.001),
    Rule(
        "ovms", "ovms_llm_tpot_milliseconds", "local_ai_runtime_inter_token_latency_seconds", 0.001
    ),
)

_PREFIXES = {"vllm:": "vllm", "sglang:": "sglang", "llamacpp:": "llama.cpp", "ovms_": "ovms"}


@dataclass(frozen=True)
class NormalizedSample:
    name: str
    labels: tuple[tuple[str, str], ...]
    value: float
    source: str


def detect_runtime(parsed: ParsedMetrics) -> str | None:
    """Guess the runtime from metric name prefixes (most frequent wins)."""
    counts: dict[str, int] = {}
    for sample in parsed.samples:
        for prefix, runtime in _PREFIXES.items():
            if sample.name.startswith(prefix):
                counts[runtime] = counts.get(runtime, 0) + 1
    return max(counts, key=lambda r: counts[r]) if counts else None


def normalize(parsed: ParsedMetrics, runtime: str | None = None) -> list[NormalizedSample]:
    runtime = runtime or detect_runtime(parsed)
    if runtime is None:
        return []
    rules = {r.source: r for r in RULES if r.runtime == runtime}
    out: list[NormalizedSample] = []
    for sample in parsed.samples:
        rule, suffix = _match(rules, sample.name)
        if rule is None:
            continue
        target = TARGETS[rule.target]
        labels = dict(sample.labels)
        value = sample.value
        if target.kind == "histogram":
            if suffix == "_bucket" and "le" in labels and labels["le"] != "+Inf":
                labels["le"] = format_value(float(labels["le"]) * rule.scale)
            elif suffix == "_sum":
                value *= rule.scale
        else:
            value *= rule.scale
        labels["runtime"] = runtime
        out.append(
            NormalizedSample(
                target.name + suffix, tuple(sorted(labels.items())), value, rule.source
            )
        )
    return out


def _match(rules: dict[str, Rule], name: str) -> tuple[Rule | None, str]:
    if name in rules:
        return rules[name], ""
    for suffix in ("_bucket", "_sum", "_count"):
        if name.endswith(suffix):
            base = name[: -len(suffix)]
            rule = rules.get(base)
            if rule is not None and TARGETS[rule.target].kind == "histogram":
                return rule, suffix
    return None, ""


def summarize(samples: Iterable[NormalizedSample]) -> dict[str, float]:
    """One number per target for a CLI view.

    Gauges and counters are summed over label sets; histograms give their mean
    (``_sum / _count``) since the runtime started.
    """
    sums: dict[str, float] = {}
    for s in samples:
        sums[s.name] = sums.get(s.name, 0.0) + s.value
    result: dict[str, float] = {}
    for name, target in TARGETS.items():
        if target.kind == "histogram":
            count = sums.get(name + "_count")
            total = sums.get(name + "_sum")
            if count and total is not None and not math.isnan(total):
                result[name + "_mean"] = total / count
        elif name in sums:
            result[name] = sums[name]
    return result
