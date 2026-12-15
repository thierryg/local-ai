"""`local-ai monitoring` commands: Resource and AI metrics.

Thin adapters: options are parsed here, the work happens in :mod:`local_ai_infra.monitoring`.
Read-only commands never need root; ``install`` does.
"""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Annotated

import typer
from rich.console import Group
from rich.live import Live
from rich.markup import escape
from rich.table import Table

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, UsageError
from local_ai_infra.monitoring import service
from local_ai_infra.monitoring.agent import AgentServer, check_bind_address, parse_listen
from local_ai_infra.monitoring.collectors import PRESETS, Snapshot
from local_ai_infra.monitoring.normalize import TARGETS, summarize
from local_ai_infra.monitoring.probe import ProbeClient, ProbeTarget, default_token_file
from local_ai_infra.monitoring.report import TABLES_BY_VIEW, TableModel, probe_table
from local_ai_infra.monitoring.stack import (
    install_monitoring_stack,
    plan_monitoring_stack,
    select_components,
    verify_monitoring_stack,
)

app = typer.Typer(help="Resource and AI metrics.", no_args_is_help=True)

WatchOpt = Annotated[
    float | None,
    typer.Option("--watch", "-w", min=0.5, help="Refresh every SECONDS (Ctrl-C to stop)."),
]
CountOpt = Annotated[
    int | None, typer.Option("--count", "-n", min=1, help="Stop after N refreshes (with --watch).")
]
JsonOpt = Annotated[bool, typer.Option("--json", help="One JSON snapshot on stdout.")]
IntervalOpt = Annotated[
    float,
    typer.Option("--interval", min=0.1, max=60, help="Sampling window for rates (one-shot)."),
]


def _ctx(ctx: typer.Context, json_out: bool = False) -> AppContext:
    app_ctx = get_ctx(ctx)
    if json_out:
        app_ctx.console.json_mode = True
    return app_ctx


def _rich_table(model: TableModel) -> Table:
    table = Table(title=model.title, title_justify="left", header_style="key")
    for column in model.columns:
        table.add_column(column, overflow="fold")
    for row in model.rows:
        table.add_row(*(escape(cell) for cell in row))
    return table


def _print_tables(app_ctx: AppContext, models: list[TableModel]) -> None:
    for model in models:
        app_ctx.console.table(model.title, model.columns, model.rows)


def _run_view(
    app_ctx: AppContext,
    view: str,
    *,
    watch: float | None,
    count: int | None,
    interval: float,
) -> None:
    builder: Callable[[Snapshot], list[TableModel]] = TABLES_BY_VIEW[view]
    sampler = service.make_sampler(app_ctx, PRESETS[view])
    console = app_ctx.console
    try:
        if watch is None or console.json_mode:
            if watch is not None:
                console.verbose("--json returns a single snapshot; --watch ignored")
            snap = sampler.snapshot(interval)
            console.result(snap.to_dict())
            _print_tables(app_ctx, builder(snap))
            return
        sampler.sample()  # prime counters so the first refresh already has rates
        time.sleep(min(watch, 1.0))
        done = 0
        if console.rich.is_terminal:
            with Live(console=console.rich, auto_refresh=False, transient=False) as live:
                while count is None or done < count:
                    snap = sampler.sample()
                    stamp = time.strftime("%H:%M:%S", time.localtime(snap.timestamp))
                    tables = [_rich_table(m) for m in builder(snap)]
                    live.update(
                        Group(f"[dim]{view} at {stamp}, every {watch:g}s[/dim]", *tables),
                        refresh=True,
                    )
                    done += 1
                    if count is None or done < count:
                        time.sleep(watch)
        else:
            while count is None or done < count:
                snap = sampler.sample()
                console.heading(f"{view} at {time.strftime('%H:%M:%S')}")
                _print_tables(app_ctx, builder(snap))
                done += 1
                if count is None or done < count:
                    time.sleep(watch)
    finally:
        sampler.close()


@app.command()
def status(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Which stack components, exporters and runtimes answer on their loopback ports."""
    app_ctx = _ctx(ctx, json_out)
    with handle_errors(app_ctx):
        rows = service.stack_status(app_ctx)
        app_ctx.console.table(
            "Monitoring stack",
            ("Component", "Kind", "URL", "State", "Detail"),
            [(e.name, e.kind, e.url, "up" if r.ok else "down", r.detail) for e, r in rows],
        )
        app_ctx.console.result(
            {
                "ok": all(r.ok for _, r in rows),
                "components": [r.to_dict() | {"kind": e.kind} for e, r in rows],
            }
        )
        if not any(r.ok for e, r in rows if e.kind == "stack"):
            app_ctx.console.info("no stack component answers: see `local-ai monitoring install`")
        exit_with(ExitCode.OK if all(r.ok for _, r in rows) else ExitCode.DEGRADED)


@app.command()
def resources(
    ctx: typer.Context,
    watch: WatchOpt = None,
    count: CountOpt = None,
    interval: IntervalOpt = 1.0,
    json_out: JsonOpt = False,
) -> None:
    """CPU (per core, load, PSI), RAM/swap (PSI, OOM kills) and top processes."""
    app_ctx = _ctx(ctx, json_out)
    with handle_errors(app_ctx):
        _run_view(app_ctx, "resources", watch=watch, count=count, interval=interval)


@app.command()
def gpu(
    ctx: typer.Context,
    watch: WatchOpt = None,
    count: CountOpt = None,
    interval: IntervalOpt = 1.0,
    json_out: JsonOpt = False,
) -> None:
    """GPU utilization, VRAM, temperature, power, ECC, and runtime processes (NVML/amdsmi)."""
    app_ctx = _ctx(ctx, json_out)
    with handle_errors(app_ctx):
        _run_view(app_ctx, "gpu", watch=watch, count=count, interval=interval)


@app.command()
def network(
    ctx: typer.Context,
    watch: WatchOpt = None,
    count: CountOpt = None,
    interval: IntervalOpt = 1.0,
    json_out: JsonOpt = False,
) -> None:
    """Per-interface in/out rates, packets, errors, drops; TCP states and UDP sockets."""
    app_ctx = _ctx(ctx, json_out)
    with handle_errors(app_ctx):
        _run_view(app_ctx, "network", watch=watch, count=count, interval=interval)


@app.command()
def storage(
    ctx: typer.Context,
    watch: WatchOpt = None,
    count: CountOpt = None,
    interval: IntervalOpt = 1.0,
    json_out: JsonOpt = False,
) -> None:
    """Disk I/O rates, IOPS, await, utilization, I/O PSI, and filesystem usage."""
    app_ctx = _ctx(ctx, json_out)
    with handle_errors(app_ctx):
        _run_view(app_ctx, "storage", watch=watch, count=count, interval=interval)


@app.command()
def probe(  # noqa: PLR0917 - Typer maps parameters to options
    ctx: typer.Context,
    url: Annotated[str, typer.Option("--url", help="Base URL, e.g. http://127.0.0.1:9931")],
    model: Annotated[str, typer.Option("--model", "-m", help="Model name as served.")],
    token_file: Annotated[
        Path | None,
        typer.Option("--token-file", help="File holding a bearer token.", dir_okay=False),
    ] = None,
    runtime: Annotated[str, typer.Option("--runtime", help="Label for the result.")] = "unknown",
    max_tokens: Annotated[int, typer.Option("--max-tokens", min=1, max=1024)] = 32,
    timeout: Annotated[float, typer.Option("--timeout", min=1)] = 60.0,
    json_out: JsonOpt = False,
) -> None:
    """Run one synthetic streaming probe (TTFT, inter-token latency, tokens/s)."""
    app_ctx = _ctx(ctx, json_out)
    with handle_errors(app_ctx):
        if not url.startswith(("http://", "https://")):
            raise UsageError(f"invalid URL {url!r}", hint="use http://HOST:PORT or https://...")
        token = service.load_token(app_ctx, token_file)
        result = ProbeClient(timeout=timeout, max_tokens=max_tokens).run(
            ProbeTarget(url, model, runtime, token)
        )
        table = probe_table(result)
        app_ctx.console.table(table.title, table.columns, table.rows)
        app_ctx.console.result(result.to_dict())
        exit_with(ExitCode.OK if result.ok else ExitCode.NETWORK)


@app.command()
def scrape(
    ctx: typer.Context,
    url: Annotated[str, typer.Option("--url", help="Runtime metrics URL (…/metrics).")],
    runtime: Annotated[
        str | None, typer.Option("--runtime", help="vllm, sglang, llama.cpp or ovms (auto).")
    ] = None,
    token_file: Annotated[Path | None, typer.Option("--token-file", dir_okay=False)] = None,
    json_out: JsonOpt = False,
) -> None:
    """Scrape a runtime /metrics endpoint and show it normalized to local_ai_runtime_*."""
    app_ctx = _ctx(ctx, json_out)
    with handle_errors(app_ctx):
        token = service.load_token(app_ctx, token_file)
        parsed, normalized = service.scrape(url, runtime=runtime, token=token)
        summary = summarize(normalized)
        rows = [(name, f"{value:.4g}") for name, value in sorted(summary.items())]
        app_ctx.console.table(
            f"Normalized runtime metrics ({len(parsed.samples)} samples scraped)",
            ("Metric", "Value"),
            rows,
        )
        if not normalized:
            app_ctx.console.warn("no known runtime metric found (Ollama has no /metrics)")
        app_ctx.console.result(
            {
                "url": url,
                "samples": len(parsed.samples),
                "parse_errors": parsed.errors,
                "summary": summary,
                "normalized": [
                    {"name": s.name, "labels": dict(s.labels), "value": s.value, "source": s.source}
                    for s in normalized
                ],
                "catalog": sorted(TARGETS),
            }
        )


@app.command()
def agent(
    ctx: typer.Context,
    listen: Annotated[
        str | None,
        typer.Option("--listen", help="HOST:PORT (default: monitoring.agent_bind:agent_port)."),
    ] = None,
    token_file: Annotated[
        Path | None,
        typer.Option(
            "--token-file",
            dir_okay=False,
            help="Bearer token for probes (default: systemd credential "
            "probe-token, then /etc/local-ai/tokens/monitoring.token).",
        ),
    ] = None,
    interval: Annotated[
        float | None, typer.Option("--interval", min=5, help="Probe interval override (s).")
    ] = None,
    once: Annotated[
        bool, typer.Option("--once", help="Probe once, print the exposition, exit.")
    ] = False,
) -> None:
    """Serve Prometheus metrics (synthetic probes, model info, per-process attribution)."""
    app_ctx = _ctx(ctx)
    with handle_errors(app_ctx):
        settings = app_ctx.settings.monitoring
        host, port = parse_listen(listen or f"{settings.agent_bind}:{settings.agent_port}")
        check_bind_address(host, allow_non_loopback=settings.allow_non_loopback)
        token_path = token_file or default_token_file(app_ctx.paths.etc)
        metrics_agent = service.build_agent(app_ctx, token_file=token_path, interval=interval)
        if once:
            metrics_agent.probe_once()
            typer.echo(metrics_agent.render(), nl=False)
            return
        server = AgentServer(metrics_agent, host, port)
        stop = threading.Event()

        def on_signal(signum: int, _frame: FrameType | None) -> None:
            stop.set()

        signal.signal(signal.SIGTERM, on_signal)
        server.start()
        app_ctx.console.ok(
            f"agent listening on http://{host}:{port}/metrics "
            f"({len(metrics_agent.targets)} probe target(s), every "
            f"{metrics_agent.interval:g}s)"
        )
        try:
            while not stop.wait(1.0):
                pass
        finally:
            server.stop()
            app_ctx.console.info("agent stopped")


@app.command()
def install(
    ctx: typer.Context,
    components: Annotated[
        str | None,
        typer.Option("--components", help="Comma-separated subset (default: the whole plan)."),
    ] = None,
    allow_unverified_download: Annotated[
        bool,
        typer.Option(
            "--allow-unverified-download",
            help="Install archives without a pinned SHA-256 (not recommended).",
        ),
    ] = False,
    no_verify: Annotated[
        bool, typer.Option("--no-verify", help="Skip the post-install readiness checks.")
    ] = False,
) -> None:
    """Install Prometheus, Alertmanager, exporters, Loki, Alloy, Grafana and the agent."""
    app_ctx = _ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("local-ai monitoring install")
        names = components.split(",") if components else None
        plan = select_components(plan_monitoring_stack(app_ctx, None), names)
        app_ctx.console.table(
            "Monitoring stack plan",
            ("Component", "Version", "Method", "Port", "Reason"),
            [(p.name, p.version or "-", p.method, str(p.port or "-"), p.reason) for p in plan],
        )
        app_ctx.start_operation_log("monitoring-install")
        with app_ctx.transaction("monitoring-install") as tx:
            install_monitoring_stack(app_ctx, tx, plan, allow_unverified=allow_unverified_download)
        results = []
        if not app_ctx.dry_run and not no_verify:
            time.sleep(2.0)  # let services bind their ports
            results = verify_monitoring_stack(app_ctx, plan)
            app_ctx.console.table(
                "Readiness",
                ("Check", "State", "Detail"),
                [(r.name, "ok" if r.ok else "FAIL", r.detail) for r in results],
            )
        app_ctx.console.result(
            {
                "ok": all(r.ok for r in results),
                "plan": [p.to_dict() for p in plan],
                "checks": [r.to_dict() for r in results],
            }
        )
        exit_with(ExitCode.OK if all(r.ok for r in results) else ExitCode.VERIFY)
