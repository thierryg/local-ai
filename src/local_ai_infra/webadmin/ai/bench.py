"""Short load tests through the API front (background job), with history and comparison.

A run sends streamed chat completions with a synthetic prompt of about ``prompt_tokens``
tokens and ``max_tokens = output_tokens`` (temperature 0), from ``concurrency`` workers,
for ``duration_s`` seconds (or ``max_requests``). Per request: TTFT, end-to-end latency,
completion tokens. Summary: requests/s, output tokens/s, error rate, p50/p90/p99 of TTFT
and latency, time per output token. Results are kept as JSON in
``/var/lib/local-ai/web/benchmarks/`` (the last :data:`KEEP` runs).

This is a **smoke-level** benchmark for comparing configurations on the same host, not a
substitute for a full harness (no warm-up control, synthetic prompts, presets and limits
of the API front apply).
"""

from __future__ import annotations

import json
import math
import secrets
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from local_ai_infra.core.errors import UsageError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.i18n import gettext

if TYPE_CHECKING:
    from local_ai_infra.webadmin.ai.inference import InferenceClient, RunMetrics
    from local_ai_infra.webadmin.jobs import JobHandle

KEEP = 50
WORDS = [
    "the",
    "quick",
    "brown",
    "fox",
    "jumps",
    "over",
    "a",
    "lazy",
    "dog",
    "while",
    "engineers",
    "measure",
    "latency",
    "throughput",
    "and",
    "memory",
    "of",
    "local",
    "inference",
    "servers",
]


class BenchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")
    concurrency: int = Field(4, ge=1, le=64)
    prompt_tokens: int = Field(256, ge=8, le=32768)
    output_tokens: int = Field(128, ge=1, le=4096)
    duration_s: int = Field(30, ge=3, le=600)
    max_requests: int = Field(0, ge=0, le=100000)
    label: str = Field("", max_length=80)


def parse_config(values: Mapping[str, Any]) -> BenchConfig:
    data = {k: v for k, v in values.items() if k in BenchConfig.model_fields and v != ""}
    try:
        return BenchConfig.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{e['loc'][0] if e['loc'] else '-'}: {e['msg']}" for e in exc.errors()
        )
        raise UsageError(
            gettext("invalid benchmark settings: %(problems)s", problems=problems)
        ) from None


def synthetic_prompt(tokens: int, seed: int) -> str:
    words = [WORDS[(seed + i) % len(WORDS)] for i in range(max(1, int(tokens * 0.75)))]
    return "Summarize in detail: " + " ".join(words)


def percentile(values: Sequence[float], p: float) -> float | None:
    data = sorted(values)
    if not data:
        return None
    k = (len(data) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return data[lo] + (data[hi] - data[lo]) * (k - lo)


@dataclass
class Sample:
    start: float
    end: float
    ok: bool
    status: int
    ttft_ms: float | None
    latency_ms: float
    completion_tokens: int
    error: str | None = None


def summarize(cfg: BenchConfig, samples: Sequence[Sample], elapsed: float) -> dict[str, Any]:
    ok = [s for s in samples if s.ok]
    ttft = [s.ttft_ms for s in ok if s.ttft_ms is not None]
    lat = [s.latency_ms for s in ok]
    tokens = sum(s.completion_tokens for s in ok)
    tpot = [
        (s.latency_ms - (s.ttft_ms or 0)) / (s.completion_tokens - 1)
        for s in ok
        if s.completion_tokens > 1
    ]
    seconds = max(1, math.ceil(elapsed))
    timeline_tokens = [0.0] * seconds
    timeline_requests = [0.0] * seconds
    for s in ok:
        idx = min(seconds - 1, max(0, int(s.end)))
        timeline_tokens[idx] += s.completion_tokens
        timeline_requests[idx] += 1
    errors: dict[str, int] = {}
    for s in samples:
        if not s.ok:
            key = f"{s.status} {s.error or ''}".strip()[:120]
            errors[key] = errors.get(key, 0) + 1
    return {
        "requests": len(samples),
        "succeeded": len(ok),
        "failed": len(samples) - len(ok),
        "error_rate": (len(samples) - len(ok)) / len(samples) if samples else 0.0,
        "elapsed_s": round(elapsed, 2),
        "requests_per_s": round(len(ok) / elapsed, 3) if elapsed else None,
        "output_tokens_per_s": round(tokens / elapsed, 1) if elapsed else None,
        "output_tokens": tokens,
        "ttft_ms": {f"p{p}": _r(percentile(ttft, p)) for p in (50, 90, 99)},
        "latency_ms": {f"p{p}": _r(percentile(lat, p)) for p in (50, 90, 99)},
        "tpot_ms": {f"p{p}": _r(percentile(tpot, p)) for p in (50, 90, 99)},
        "timeline_tokens_per_s": timeline_tokens,
        "timeline_requests": timeline_requests,
        "errors": errors,
    }


def _r(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


class BenchStore:
    def __init__(self, directory: Path) -> None:
        self.dir = directory

    def save(self, run: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o750)
        atomic_write(self.dir / f"{run['id']}.json", json.dumps(run, indent=1).encode(), 0o640)
        for old in sorted(self.dir.glob("bench_*.json"), key=lambda p: p.stat().st_mtime)[:-KEEP]:
            old.unlink(missing_ok=True)

    def list(self) -> list[dict[str, Any]]:
        runs = []
        for path in self.dir.glob("bench_*.json") if self.dir.is_dir() else []:
            try:
                runs.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(runs, key=lambda r: r.get("started", 0), reverse=True)

    def get(self, run_id: str) -> dict[str, Any]:
        if not run_id.startswith("bench_") or not run_id[6:].isalnum():
            raise UsageError(gettext("invalid benchmark id"))
        try:
            data: dict[str, Any] = json.loads((self.dir / f"{run_id}.json").read_text("utf-8"))
        except FileNotFoundError:
            raise UsageError(gettext("unknown benchmark %(id)s", id=run_id)) from None
        return data

    def delete(self, run_id: str) -> None:
        self.get(run_id)
        (self.dir / f"{run_id}.json").unlink(missing_ok=True)


def new_id() -> str:
    return "bench_" + secrets.token_hex(5)


def run_benchmark(
    client: InferenceClient,
    cfg: BenchConfig,
    job: JobHandle,
    store: BenchStore,
    *,
    run_id: str,
    actor: str,
    clock: Any = time.monotonic,
) -> dict[str, Any]:
    """Run the load test (blocking: call it from a background job)."""
    samples: list[Sample] = []
    lock = threading.Lock()
    started = clock()
    deadline = started + cfg.duration_s
    counter = iter(range(10**9))
    job.log(
        f"benchmark {run_id}: {cfg.model}, concurrency {cfg.concurrency}, prompt "
        f"~{cfg.prompt_tokens} tok, output {cfg.output_tokens} tok, {cfg.duration_s}s"
    )

    def worker() -> None:
        while not job.cancelled() and clock() < deadline:
            with lock:
                n = next(counter)
                if cfg.max_requests and n >= cfg.max_requests:
                    return
            body = {
                "model": cfg.model,
                "messages": [{"role": "user", "content": synthetic_prompt(cfg.prompt_tokens, n)}],
                "max_tokens": cfg.output_tokens,
                "temperature": 0,
            }
            t0 = clock() - started
            m: RunMetrics = client.run_chat(body)
            sample = Sample(
                t0,
                clock() - started,
                m.ok,
                m.status,
                m.ttft_ms,
                m.latency_ms,
                m.completion_tokens,
                m.error,
            )
            with lock:
                samples.append(sample)
                done = len(samples)
            elapsed = clock() - started
            job.progress(min(99.0, 100 * elapsed / cfg.duration_s))
            if done % 10 == 0:
                job.log(f"{done} requests, {sum(1 for s in samples if not s.ok)} errors")
            if not m.ok and m.status in (401, 403, 404, 0):
                job.log(f"stopping: {m.status} {m.error}")
                return

    with ThreadPoolExecutor(max_workers=cfg.concurrency, thread_name_prefix="lai-bench") as pool:
        for _ in range(cfg.concurrency):
            pool.submit(worker)
    elapsed = max(clock() - started, 1e-6)
    summary = summarize(cfg, samples, elapsed)
    run = {
        "id": run_id,
        "config": cfg.model_dump(),
        "actor": actor,
        "started": time.time() - elapsed,
        "finished": time.time(),
        "job": job.id,
        "summary": summary,
        "samples": [asdict(s) for s in samples[:2000]],
    }
    store.save(run)
    job.set_result(benchmark=run_id, **{k: summary[k] for k in ("requests", "failed")})
    job.log(
        f"done: {summary['succeeded']}/{summary['requests']} ok, "
        f"{summary['output_tokens_per_s']} tok/s, TTFT p50 {summary['ttft_ms']['p50']} ms"
    )
    if samples and not any(s.ok for s in samples):
        raise UsageError(f"every request failed: {next(iter(summary['errors']), '')}")
    return run


__all__ = [
    "BenchConfig",
    "BenchStore",
    "new_id",
    "parse_config",
    "percentile",
    "run_benchmark",
    "summarize",
]
