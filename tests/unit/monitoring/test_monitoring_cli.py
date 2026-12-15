"""`local-ai monitoring ...` through typer.testing.CliRunner (no host access, no network)."""

from __future__ import annotations

import functools
import json
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import psutil
import pytest
from typer.testing import CliRunner

from local_ai_infra.cli import monitoring as cli_monitoring
from local_ai_infra.cli.main import app
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.monitoring import service
from local_ai_infra.monitoring.agent import MetricsAgent
from local_ai_infra.monitoring.collectors import ProcessInfo, Sampler, build_collectors
from local_ai_infra.monitoring.gpu import GpuProbe
from local_ai_infra.monitoring.probe import ProbeClient

CpuTimes = namedtuple("CpuTimes", "user nice system idle iowait")
NetIO = namedtuple(
    "NetIO", "bytes_sent bytes_recv packets_sent packets_recv errin errout dropin dropout"
)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def fake_host(fake_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proc = fake_root / "proc"
    (proc / "pressure").mkdir(parents=True)
    (proc / "pressure" / "memory").write_text("some avg10=2.00 avg60=1.00 avg300=0.50 total=10\n")
    (proc / "vmstat").write_text("oom_kill 1\n")
    (proc / "diskstats").write_text(" 8 0 sda 1 0 8 1 1 0 8 1 0 1 2\n")
    ticks = iter(range(1000))

    def cpu_times(percpu: bool = False) -> list[CpuTimes]:
        t = next(ticks) * 10.0
        return [CpuTimes(t, 0, 0, t, 0)]

    monkeypatch.setattr(psutil, "cpu_times", cpu_times)
    monkeypatch.setattr(psutil, "getloadavg", lambda: (0.5, 0.4, 0.3))
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=8 * 2**30, available=4 * 2**30, percent=50.0),
    )
    monkeypatch.setattr(
        psutil, "swap_memory", lambda: SimpleNamespace(total=0, used=0, percent=0.0, sin=0, sout=0)
    )
    monkeypatch.setattr(
        psutil, "net_io_counters", lambda pernic=False: {"eth0": NetIO(1, 2, 3, 4, 0, 0, 0, 0)}
    )
    monkeypatch.setattr(psutil, "net_connections", lambda kind="inet": [])
    monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: [])
    monkeypatch.setattr(
        psutil, "disk_usage", lambda p: SimpleNamespace(total=100, used=10, free=90, percent=10.0)
    )

    def no_gpu(name: str) -> Any:
        raise ImportError(name)

    def make_sampler(ctx: Any, sections: Any, *, gpu: bool = True) -> Sampler:
        procs = {
            7: ProcessInfo(7, "llama-server", "u", ("llama-server", "-m", "/m/x.gguf"), 1.0, 2**20)
        }
        return Sampler(
            build_collectors(sections),
            proc_root=ctx.paths.host("/proc"),
            sys_root=ctx.paths.host("/sys"),
            model_store=ctx.paths.models,
            gpu_probe=GpuProbe(importer=no_gpu),
            sleep=lambda s: None,
            process_reader=lambda: procs,
        )

    monkeypatch.setattr(service, "make_sampler", make_sampler)


@pytest.mark.usefixtures("fake_host")
@pytest.mark.parametrize(
    ("command", "section"),
    [("resources", "cpu"), ("gpu", "gpu"), ("network", "network"), ("storage", "disk")],
)
def test_views_json(runner: CliRunner, command: str, section: str) -> None:
    result = runner.invoke(app, ["monitoring", command, "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert section in data
    assert data["interval_seconds"] is not None


@pytest.mark.usefixtures("fake_host")
def test_resources_human_and_watch(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_monitoring.time, "sleep", lambda s: None)
    result = runner.invoke(app, ["monitoring", "resources"])
    assert result.exit_code == 0
    assert "CPU" in result.output
    assert "Memory" in result.output
    result = runner.invoke(app, ["monitoring", "gpu", "--watch", "1", "--count", "2"])
    assert result.exit_code == 0, result.output
    assert result.output.count("Inference runtime processes") == 2
    assert "x.gguf" in result.output
    assert "pynvml" in result.output  # reason shown when GPU is unavailable


def test_probe_command(runner: CliRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = (
        b'data: {"choices":[{"delta":{"content":"1"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":" 2"}}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":2}}\n\n'
        b"data: [DONE]\n\n"
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(body))

    monkeypatch.setattr(
        cli_monitoring,
        "ProbeClient",
        functools.partial(ProbeClient, transport=httpx.MockTransport(handler)),
    )
    token = tmp_path / "token"
    token.write_text("lai_" + "s" * 30 + "\n")
    token.chmod(0o600)
    result = runner.invoke(
        app,
        [
            "--json",
            "monitoring",
            "probe",
            "--url",
            "http://127.0.0.1:9931",
            "--model",
            "m",
            "--token-file",
            str(token),
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["ok"] is True
    assert data["completion_tokens"] == 2
    assert "s" * 30 not in result.output
    assert seen[0].headers["authorization"].endswith("s" * 30)

    bad = runner.invoke(app, ["monitoring", "probe", "--url", "ftp://x", "--model", "m"])
    assert bad.exit_code == ExitCode.USAGE


def test_status_command(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port in (9090, 3000):
            return httpx.Response(200, text="ok")
        if request.url.port == 9931:
            return httpx.Response(404)
        raise httpx.ConnectError("refused", request=request)

    original = service.stack_status
    monkeypatch.setattr(
        service, "stack_status", functools.partial(original, transport=httpx.MockTransport(handler))
    )
    result = runner.invoke(app, ["monitoring", "status", "--json"])
    assert result.exit_code == ExitCode.DEGRADED
    components = {c["name"]: c for c in json.loads(result.stdout)["components"]}
    assert components["prometheus"]["ok"]
    assert components["grafana"]["ok"]
    assert {"loki", "alloy", "node-exporter", "agent"} <= set(components)
    assert "--metrics" in components["llama.cpp"]["detail"]


def test_scrape_command(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    text = "llamacpp:tokens_predicted_total 10\nllamacpp:requests_deferred 2\n"
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text=text))
    monkeypatch.setattr(service, "scrape", functools.partial(service.scrape, transport=transport))
    result = runner.invoke(
        app, ["monitoring", "scrape", "--url", "http://127.0.0.1:9931/metrics", "--json"]
    )
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)["summary"]
    assert summary == {
        "local_ai_runtime_generation_tokens_total": 10,
        "local_ai_runtime_requests_waiting": 2,
    }


def test_agent_once_and_bind_refusal(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, fake_root: Path
) -> None:
    def build(ctx: Any, *, token_file: Any, interval: Any = None) -> MetricsAgent:
        return MetricsAgent([], probe_client=ProbeClient())

    monkeypatch.setattr(service, "build_agent", build)
    result = runner.invoke(app, ["monitoring", "agent", "--once"])
    assert result.exit_code == 0, result.output
    assert "# TYPE local_ai_agent_info gauge" in result.stdout
    refused = runner.invoke(app, ["monitoring", "agent", "--listen", "0.0.0.0:9464", "--once"])
    assert refused.exit_code == ExitCode.CONFIG
    assert "non-loopback" in refused.output


def test_install_command_dry_run(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, fake_root: Path
) -> None:
    calls: list[list[str]] = []

    def fake_install(ctx: Any, tx: Any, plan: Any, *, allow_unverified: bool = False) -> None:
        calls.append([p.name for p in plan if p.selected])

    monkeypatch.setattr(cli_monitoring, "install_monitoring_stack", fake_install)
    monkeypatch.setattr(cli_monitoring, "plan_monitoring_stack", lambda ctx, inv: [])
    result = runner.invoke(app, ["--dry-run", "--json", "monitoring", "install"])
    assert result.exit_code == 0, result.output
    assert calls == [[]]
    bad = runner.invoke(app, ["monitoring", "install", "--components", "promtail"])
    assert bad.exit_code == ExitCode.USAGE
