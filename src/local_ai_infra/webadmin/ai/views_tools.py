"""AI console tools: overview KPIs, playground, benchmarks, memory planner, GPU & tuning."""

# ruff: noqa: PLR0915 - route tables
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse

from local_ai_infra.core.errors import LocalAIError, UsageError, VerificationError
from local_ai_infra.i18n import SOURCE_LANGUAGE, gettext, use_language
from local_ai_infra.webadmin.ai import bench, charts, inference, planner

# Imported at load time: FastAPI resolves the dependency annotations (this module is
# imported lazily by webadmin.ai.register, after webadmin.app).
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, client_ip

if TYPE_CHECKING:
    from local_ai_infra.webadmin.ai.context import AiConsole
    from local_ai_infra.webadmin.jobs import JobHandle

MAX_COMPARE = 3
MAX_PROMPT = 32_000

_TTFT = "sum by (le) (rate(local_ai_api_ttft_seconds_bucket[5m]))"
# PromQL over the API front metrics (apifront/metrics.py) and the agent; 5-minute windows.
KPI_QUERIES: dict[str, str] = {
    "requests_per_s": "sum(rate(local_ai_api_requests_total[5m]))",
    "tokens_per_s": 'sum(rate(local_ai_api_tokens_total{type="completion"}[5m]))',
    "ttft_p50_s": f"histogram_quantile(0.5, {_TTFT})",
    "ttft_p95_s": f"histogram_quantile(0.95, {_TTFT})",
    "error_rate": 'sum(rate(local_ai_api_requests_total{status=~"5.."}[5m])) / '
    "sum(rate(local_ai_api_requests_total[5m]))",
    "rate_limited_per_s": 'sum(rate(local_ai_api_requests_total{status="429"}[5m]))',
    "active_clients": "count(sum by (client) (increase(local_ai_api_requests_total[15m])) > 0)",
}
DEMO_KPIS = {
    "requests_per_s": 2.4,
    "tokens_per_s": 186.0,
    "ttft_p50_s": 0.21,
    "ttft_p95_s": 0.74,
    "error_rate": 0.004,
    "rate_limited_per_s": 0.0,
    "active_clients": 5.0,
}


def prometheus_kpis(
    url: str, transport: httpx.BaseTransport | None, timeout: float = 2.0
) -> dict[str, Any]:
    """KPI values (``None`` when absent); ``error`` set when Prometheus is unreachable."""
    out: dict[str, Any] = {"source": "prometheus", "error": None, "values": {}}
    try:
        with httpx.Client(
            base_url=url, transport=transport, timeout=timeout, trust_env=False
        ) as client:
            for key, expr in KPI_QUERIES.items():
                response = client.get("/api/v1/query", params={"query": expr})
                response.raise_for_status()
                result = response.json().get("data", {}).get("result", [])
                value = None
                if result:
                    try:
                        value = float(result[0]["value"][1])
                    except (KeyError, IndexError, TypeError, ValueError):
                        value = None
                    if value is not None and math.isnan(value):  # no traffic
                        value = None
                out["values"][key] = value
    except (httpx.HTTPError, UsageError, ValueError) as exc:
        out["error"] = gettext(
            "Prometheus not available (%(error)s): KPIs need the monitoring stack "
            "(monitoring.stack: prometheus-grafana)",
            error=type(exc).__name__,
        )
    return out


def register(
    app: FastAPI,
    ai: AiConsole,
    *,
    render: Callable[..., Response],
    confirm_page: Callable[..., Response | None],
    submit_job: Callable[..., str],
) -> None:
    from local_ai_infra.webadmin import cert_view, security_view  # noqa: PLC0415

    state = ai.state
    del confirm_page

    def english() -> Any:
        """JSON API (machine clients): messages produced by shared helpers stay English."""
        return use_language(SOURCE_LANGUAGE)

    def flash(p: Principal, kind: str, message: str) -> None:
        if p.session is not None:
            p.session.flash.append((kind, message))

    def back(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    def audit(
        request: Request, p: Principal, action: str, result: str = "ok", **details: Any
    ) -> None:
        state.audit.record(
            actor=p.user, action=action, result=result, ip=client_ip(request), **details
        )

    async def form_of(request: Request) -> tuple[dict[str, str], dict[str, list[str]]]:
        form = await request.form()
        single = {k: str(v) for k, v in form.items() if isinstance(v, str)}
        multi = {k: [str(x) for x in form.getlist(k) if isinstance(x, str)] for k in form}
        return single, multi

    async def api_json(request: Request, *, mutating: bool = True) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        if mutating and body.get("confirm") is not True:
            raise HTTPException(400, 'this API call requires "confirm": true')
        return body

    # -- overview ---------------------------------------------------------------------------------
    def overview_data() -> dict[str, Any]:
        if ai.demo and ai.prometheus_transport is None:
            kpis: dict[str, Any] = {"source": "demo", "error": None, "values": dict(DEMO_KPIS)}
        else:
            kpis = prometheus_kpis(ai.prometheus_url, ai.prometheus_transport)
        snap = ai.snapshot()
        try:
            runtimes = state.services.runtimes.list()
            rt_error = None
        except LocalAIError as exc:
            runtimes, rt_error = [], exc.message
        gpus = snap.get("gpus", []) or []
        used = sum(int(g.get("mem_used") or 0) for g in gpus)
        total = sum(int(g.get("mem_total") or 0) for g in gpus)
        cert = None
        if state.certs is not None:
            try:
                cert = cert_view.banner(state.certs.peek())
            except (LocalAIError, OSError):
                cert = None
        security: dict[str, Any] | None = None
        if state.services.security is not None:
            try:
                view = security_view.overview(state.services.security.latest() or {}, time.time())
                security = {
                    k: view.get(k) for k in ("status", "status_class", "totals", "age", "scanned")
                }
            except (LocalAIError, OSError, AttributeError):
                security = None
        jobs = [
            j.to_dict(with_lines=False)
            for j in state.jobs.list()
            if j.kind.startswith(("ai-", "model-", "bench"))
        ][:6]
        return {
            "kpis": kpis,
            "runtimes": runtimes,
            "runtimes_error": rt_error,
            "gpu_mem_used": used,
            "gpu_mem_total": total,
            "gpus": gpus,
            "alerts": snap.get("alerts", []) or [],
            "probes": snap.get("probes", []) or [],
            "changes": ai.history.list()[:5],
            "jobs": jobs,
            "cert": cert,
            "security": security,
            "demo": ai.demo,
        }

    @app.get("/admin/ai/overview", response_class=HTMLResponse)
    async def overview_page(request: Request, p: AdminDep) -> Response:
        data = await run_in_threadpool(overview_data)
        return render(request, "ai/overview.html", p, page="ai-overview", **data)

    @app.get("/admin/ai/partials/overview", response_class=HTMLResponse)
    async def overview_partial(request: Request, p: AdminDep) -> Response:
        data = await run_in_threadpool(overview_data)
        return render(request, "ai/_overview.html", p, **data)

    @app.get("/admin/api/ai/overview")
    async def api_overview(_p: AdminDep) -> Any:
        with english():
            data = await run_in_threadpool(overview_data)
        return json.loads(json.dumps(data, default=str))

    # -- playground ------------------------------------------------------------------------------
    def playground_models() -> tuple[list[str], str | None]:
        try:
            return ai.client().models(), None
        except LocalAIError as exc:
            return ai.served_models(), exc.message

    def parse_run(form: Mapping[str, str], models: list[str]) -> tuple[list[str], dict[str, Any]]:
        chosen = [m.strip() for m in models if m.strip()][:MAX_COMPARE]
        if not chosen:
            raise UsageError(gettext("choose at least one model"))
        prompt = (form.get("prompt") or "").strip()
        if not prompt:
            raise UsageError(gettext("the prompt is empty"))
        if len(prompt) > MAX_PROMPT or len(form.get("system") or "") > MAX_PROMPT:
            raise UsageError(
                gettext("prompt and system prompt: at most %(max)d characters", max=MAX_PROMPT)
            )
        params = inference.parse_generation(form)
        return chosen, params

    def run_many(
        models: list[str], form: Mapping[str, str], params: dict[str, Any]
    ) -> list[inference.RunMetrics]:
        client = ai.client()
        bodies = [
            inference.build_body(m, form.get("prompt", ""), form.get("system") or None, params)
            for m in models
        ]
        with ThreadPoolExecutor(max_workers=len(bodies)) as pool:
            return list(pool.map(client.run_chat, bodies))

    @app.get("/admin/ai/playground", response_class=HTMLResponse)
    async def playground_page(request: Request, p: AdminDep) -> Response:
        models, err = await run_in_threadpool(playground_models)
        return render(
            request,
            "ai/playground.html",
            p,
            page="ai-playground",
            models=models,
            models_error=err,
            results=None,
            form={},
            selected=models[:1],
        )

    @app.post("/admin/ai/playground/run", response_class=HTMLResponse)
    async def playground_run(request: Request, p: CsrfDep) -> Response:
        form, multi = await form_of(request)
        models, err = await run_in_threadpool(playground_models)
        try:
            chosen, params = parse_run(form, multi.get("models", []))
        except UsageError as exc:
            flash(p, "error", exc.message)
            return back("/admin/ai/playground")
        results = await run_in_threadpool(run_many, chosen, form, params)
        audit(
            request,
            p,
            "ai.playground.run",
            target=",".join(chosen),
            prompt_chars=len(form.get("prompt", "")),
            ok=all(r.ok for r in results),
        )
        return render(
            request,
            "ai/playground.html",
            p,
            page="ai-playground",
            models=models,
            models_error=err,
            results=results,
            form=form,
            selected=chosen,
        )

    @app.post("/admin/ai/playground/stream")
    async def playground_stream(request: Request, p: CsrfDep) -> Response:
        form, multi = await form_of(request)
        try:
            chosen, params = parse_run(form, multi.get("models", []) or [form.get("model", "")])
        except UsageError as exc:
            raise HTTPException(400, exc.message) from None
        model = chosen[0]
        body = inference.build_body(
            model, form.get("prompt", ""), form.get("system") or None, params
        )
        client = ai.client()
        audit(
            request,
            p,
            "ai.playground.stream",
            target=model,
            prompt_chars=len(form.get("prompt", "")),
        )

        def events() -> Iterator[bytes]:
            for event in client.stream_chat(body):
                out = event
                if event["type"] == "done":  # text already streamed as deltas
                    out = {"type": "done", "metrics": event["metrics"]}
                yield (json.dumps(out) + "\n").encode()

        return StreamingResponse(
            events(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"}
        )

    @app.post("/admin/api/ai/playground/run")
    async def api_playground(request: Request, p: CsrfDep) -> Any:
        body = await api_json(request, mutating=False)
        models = body.get("models") or ([body["model"]] if body.get("model") else [])
        if not isinstance(models, list):
            raise HTTPException(400, "models: list expected")
        form = {k: str(v) for k, v in (body.get("params") or {}).items() if v is not None}
        if isinstance((body.get("params") or {}).get("stop"), list):
            form["stop"] = "\n".join(str(s) for s in body["params"]["stop"])
        form["prompt"] = str(body.get("prompt", ""))
        form["system"] = str(body.get("system") or "")
        try:
            with english():
                chosen, params = parse_run(form, [str(m) for m in models])
        except UsageError as exc:
            raise HTTPException(400, exc.message) from None
        results = await run_in_threadpool(run_many, chosen, form, params)
        audit(
            request,
            p,
            "ai.playground.run",
            target=",".join(chosen),
            prompt_chars=len(form["prompt"]),
        )
        return {"results": [r.to_dict(with_text=True) for r in results]}

    # -- benchmarks ------------------------------------------------------------------------------
    def compare_charts(runs: list[dict[str, Any]]) -> dict[str, Any]:
        names = [
            f"{r['config'].get('label') or r['config']['model']} ({r['id'][6:]})" for r in runs
        ]
        pcts = ("p50", "p90", "p99")
        ttft = charts.grouped_bars(
            [p.upper() for p in pcts],
            [
                (n, [r["summary"]["ttft_ms"].get(p) for p in pcts])
                for n, r in zip(names, runs, strict=True)
            ],
            unit="ms",
            title=gettext("Time to first token percentiles"),
        )
        latency = charts.grouped_bars(
            [p.upper() for p in pcts],
            [
                (n, [r["summary"]["latency_ms"].get(p) for p in pcts])
                for n, r in zip(names, runs, strict=True)
            ],
            unit="ms",
            title=gettext("End-to-end latency percentiles"),
        )
        throughput = charts.lines(
            [
                (n, r["summary"].get("timeline_tokens_per_s") or [])
                for n, r in zip(names, runs, strict=True)
            ],
            unit=gettext("tokens/s"),
            title=gettext("Output tokens per second over the run"),
        )
        return {
            "names": names,
            "ttft_chart": ttft,
            "latency_chart": latency,
            "throughput_chart": throughput,
        }

    @app.get("/admin/ai/benchmarks", response_class=HTMLResponse)
    async def bench_page(request: Request, p: AdminDep) -> Response:
        runs = ai.bench.list()
        wanted = request.query_params.getlist("compare")[:MAX_COMPARE]
        selected = [r for r in runs if r["id"] in wanted] or runs[:1]
        models, err = await run_in_threadpool(playground_models)
        context: dict[str, Any] = {
            "runs": runs,
            "selected": selected,
            "models": models,
            "models_error": err,
        }
        if selected:
            context.update(compare_charts(selected))
        return render(request, "ai/benchmarks.html", p, page="ai-bench", **context)

    def start_benchmark(request: Request, p: Principal, values: Mapping[str, Any]) -> str:
        cfg = bench.parse_config(values)
        run_id = bench.new_id()
        client = ai.client()
        store = ai.bench
        actor = p.user

        def work(job: JobHandle) -> None:
            bench.run_benchmark(client, cfg, job, store, run_id=run_id, actor=actor)

        return submit_job(
            request,
            p,
            "bench",
            f"Benchmark {cfg.model} x{cfg.concurrency}",
            work,
            model=cfg.model,
            benchmark=run_id,
            concurrency=cfg.concurrency,
            duration=cfg.duration_s,
        )

    @app.post("/admin/ai/benchmarks")
    async def bench_start(request: Request, p: CsrfDep) -> Response:
        form, _ = await form_of(request)
        try:
            jid = start_benchmark(request, p, form)
        except LocalAIError as exc:
            flash(p, "error", exc.message)
            return back("/admin/ai/benchmarks")
        return back(f"/admin/jobs/{jid}")

    @app.get("/admin/ai/benchmarks/{run_id}", response_class=HTMLResponse)
    def bench_detail(request: Request, run_id: str, p: AdminDep) -> Response:
        try:
            run = ai.bench.get(run_id)
        except UsageError as exc:
            raise HTTPException(404, exc.message) from None
        return render(
            request, "ai/benchmark.html", p, page="ai-bench", run=run, **compare_charts([run])
        )

    @app.post("/admin/ai/benchmarks/{run_id}/delete")
    async def bench_delete(request: Request, run_id: str, p: CsrfDep) -> Response:
        try:
            ai.bench.delete(run_id)
        except UsageError as exc:
            raise HTTPException(404, exc.message) from None
        audit(request, p, "ai.bench.delete", target=run_id)
        flash(p, "ok", gettext("Benchmark %(id)s deleted.", id=run_id))
        return back("/admin/ai/benchmarks")

    @app.get("/admin/api/ai/benchmarks")
    def api_bench_list(_p: AdminDep) -> Any:
        return {"runs": [{k: v for k, v in r.items() if k != "samples"} for r in ai.bench.list()]}

    @app.get("/admin/api/ai/benchmarks/{run_id}")
    def api_bench_get(run_id: str, _p: AdminDep) -> Any:
        try:
            with english():
                return ai.bench.get(run_id)
        except UsageError as exc:
            raise HTTPException(404, exc.message) from None

    @app.post("/admin/api/ai/benchmarks", status_code=202)
    async def api_bench_start(request: Request, p: CsrfDep) -> Any:
        body = await api_json(request)
        try:
            with english():
                return {"job": start_benchmark(request, p, body)}
        except LocalAIError as exc:
            raise HTTPException(400, exc.message) from None

    # -- memory planner ----------------------------------------------------------------------
    def plan_from_query(q: Mapping[str, str], display: bool = False) -> dict[str, Any]:
        def num(key: str, default: Any, cast: Callable[[str], Any] = int) -> Any:
            raw = (q.get(key) or "").strip()
            if not raw:
                return default
            try:
                return cast(raw)
            except ValueError:
                raise UsageError(gettext("%(key)s: not a number", key=key)) from None

        runtime = q.get("runtime") or "llama.cpp"
        if runtime not in ("llama.cpp", "vllm", "ollama"):
            raise UsageError(gettext("runtime: llama.cpp, vllm or ollama"))
        settings = ai.ctx.settings
        inp = planner.PlanInput(
            model_id=(q.get("model") or "").strip() or None,
            runtime=runtime,
            quantization=(q.get("quant") or "").strip().upper() or None,
            context=max(256, min(num("context", 8192), 4_194_304)),
            parallel=max(1, min(num("parallel", 1), 1024)),
            kv_k=q.get("kv_k") or "f16",
            kv_v=q.get("kv_v") or q.get("kv_k") or "f16",
            split="none" if q.get("split") == "none" else "layer",
            main_gpu=num("main_gpu", 0),
            gpu_util=max(0.1, min(num("gpu_util", 0.9, float), 1.0)),
            tensor_parallel=max(1, min(num("tp", 1), 64)),
            margin=settings.models.vram_safety_margin,
            params_b=num("params_b", None, float),
            layers=num("layers", None),
            kv_heads=num("kv_heads", None),
            head_dim=num("head_dim", None),
        )
        selected_gpus = [int(g) for g in q.get("gpus", "").split(",") if g.strip().isdigit()]
        inp.gpu_indexes = tuple(selected_gpus) if selected_gpus else None
        if inp.kv_k not in planner.KV_BYTES or inp.kv_v not in planner.KV_BYTES:
            raise UsageError(gettext("unknown KV cache type"))
        entry = planner.load_entry(ai.ctx, inp.model_id)
        if inp.model_id and entry is None and not inp.params_b:
            raise UsageError(
                gettext(
                    "%(model)s is not in the catalog: enter a parameter count",
                    model=inp.model_id,
                )
            )
        gpus = planner.gpus_from(ai.snapshot(), state.inventory.load())
        result = planner.plan(inp, entry, gpus)
        return {
            "plan": result.to_dict(display=display),
            "input": inp,
            "gpus": gpus,
            "suggested": planner.suggested_params(inp),
        }

    @app.get("/admin/ai/planner", response_class=HTMLResponse)
    async def planner_page(request: Request, p: AdminDep) -> Response:
        q = dict(request.query_params)
        context: dict[str, Any] = {
            "q": q,
            "catalog": planner.catalog_choices(ai.ctx),
            "kv_types": sorted(planner.KV_BYTES),
            "error": None,
            "result": None,
        }
        if q.get("run") or q.get("model") or q.get("params_b"):
            try:
                result = await run_in_threadpool(plan_from_query, q, True)
                plan = result["plan"]
                result["bar"] = charts.meter_bar(
                    [
                        (gettext("weights"), plan["weights_bytes"][1], "viz-s1"),
                        (gettext("KV cache"), plan["kv_cache_bytes"], "viz-s2"),
                        (gettext("overhead"), plan["overhead_bytes"][1], "viz-s3"),
                    ],
                    float(sum(g.memory for g in result["gpus"])) or float(plan["high_bytes"]),
                    title=gettext("Memory estimate against total GPU memory"),
                )
                context["result"] = result
            except LocalAIError as exc:
                context["error"] = exc.message
        return render(request, "ai/planner.html", p, page="ai-planner", **context)

    @app.get("/admin/api/ai/planner")
    async def api_planner(request: Request, _p: AdminDep) -> Any:
        try:
            with english():
                result = await run_in_threadpool(plan_from_query, dict(request.query_params))
        except LocalAIError as exc:
            raise HTTPException(400, exc.message) from None
        return {
            "plan": result["plan"],
            "suggested_params": result["suggested"],
            "gpus": [g.__dict__ for g in result["gpus"]],
        }

    # -- GPU live & tuning -------------------------------------------------------------------------
    def tuning_view() -> dict[str, Any]:
        from local_ai_infra.tuning import engine  # noqa: PLC0415

        record = state.inventory.load()
        inventory = record.get("inventory") or {}
        try:
            from local_ai_infra.tuning.facts import HostFacts  # noqa: PLC0415

            facts = None
            if ai.demo:  # demo inventory: do not probe the development host
                facts = HostFacts.from_inventory_dict(inventory)
            evaluation = engine.evaluate(ai.ctx, inventory, ai.ctx.settings, facts=facts)
            status = engine.tuning_status(ai.ctx, evaluation.facts, ai.ctx.settings)
        except (LocalAIError, OSError, ValueError) as exc:
            return {"proposals": [], "skipped": [], "status": [], "tuning_error": str(exc)}
        return {
            "proposals": [p.to_dict() for p in evaluation.proposals],
            "skipped": [s.to_dict() for s in evaluation.skipped],
            "status": [r.to_dict() for r in status],
            "tuning_error": None,
        }

    def gpu_view() -> dict[str, Any]:
        snap = ai.snapshot()
        try:
            procs = state.services.metrics.gpu_processes()
            perr = None
        except LocalAIError as exc:
            procs, perr = [], exc.message
        return {
            "gpus": snap.get("gpus", []) or [],
            "procs": procs,
            "procs_error": perr,
            "snap_time": snap.get("time"),
            "source": snap.get("source"),
        }

    @app.get("/admin/ai/hardware", response_class=HTMLResponse)
    async def hardware_page(request: Request, p: AdminDep) -> Response:
        gpus = await run_in_threadpool(gpu_view)
        tuning = await run_in_threadpool(tuning_view)
        return render(
            request,
            "ai/hardware.html",
            p,
            page="ai-hardware",
            **gpus,
            **tuning,
            live_default=state.settings.live_refresh_seconds,
        )

    @app.get("/admin/ai/partials/gpus", response_class=HTMLResponse)
    async def gpus_partial(request: Request, p: AdminDep) -> Response:
        data = await run_in_threadpool(gpu_view)
        return render(request, "ai/_gpus.html", p, **data)

    @app.get("/admin/api/ai/hardware")
    async def api_hardware(_p: AdminDep) -> Any:
        with english():
            gpus = await run_in_threadpool(gpu_view)
            tuning = await run_in_threadpool(tuning_view)
        return json.loads(json.dumps({**gpus, **tuning}, default=str))

    def tuning_work(action: str, ids: list[str]) -> Callable[[JobHandle], None]:
        ctx = ai.ctx
        demo = ai.demo

        def work(job: JobHandle) -> None:
            from local_ai_infra.tuning import engine  # noqa: PLC0415

            if demo:
                for opt in ids:
                    job.log(f"demo mode: would {action} {opt} (no host change)")
                job.set_result(action=action, ids=ids, demo=True)
                return
            record = state.inventory.load()
            evaluation = engine.evaluate(ctx, record.get("inventory") or {}, ctx.settings)
            if action == "apply":
                chosen = [
                    p for p in evaluation.proposals if p.optimization_id in ids and not p.advisory
                ]
                if not chosen:
                    raise UsageError("nothing to apply (unknown, advice-only or not applicable)")
                with ctx.transaction("web-tune-apply") as tx:
                    engine.apply_optimizations(ctx, tx, chosen)
                    results = engine.verify_optimizations(ctx, chosen)
                    for res in results:
                        job.log(f"verify: {res}")
                    failed = [r for r in results if not getattr(r, "ok", True)]
                    if failed:
                        raise VerificationError(
                            f"{len(failed)} optimization(s) not verified: rolled back"
                        )
                job.set_result(
                    action=action, ids=[c.optimization_id for c in chosen], op_id=tx.op_id
                )
            else:
                with ctx.transaction("web-tune-revert") as tx:
                    done = engine.revert_optimizations(
                        ctx, tx, evaluation.facts, ctx.settings, ids=ids or None
                    )
                job.set_result(action=action, ids=done, op_id=tx.op_id)

        return work

    @app.post("/admin/ai/hardware/tuning/{action}")
    async def tuning_action(request: Request, action: str, p: CsrfDep) -> Response:
        if action not in ("apply", "revert"):
            raise HTTPException(404, gettext("unknown action"))
        _, multi = await form_of(request)
        ids = [i for i in multi.get("ids", []) if i][:64]
        if action == "apply" and not ids:
            flash(p, "error", gettext("Select at least one optimization."))
            return back("/admin/ai/hardware")
        jid = submit_job(
            request,
            p,
            f"tune-{action}",
            f"Host tuning: {action}",
            tuning_work(action, ids),
            ids=ids,
        )
        return back(f"/admin/jobs/{jid}")

    @app.post("/admin/api/ai/hardware/tuning/{action}", status_code=202)
    async def api_tuning_action(request: Request, action: str, p: CsrfDep) -> Any:
        if action not in ("apply", "revert"):
            raise HTTPException(404, "unknown action")
        body = await api_json(request)
        ids = [str(i) for i in body.get("ids") or []][:64]
        return {
            "job": submit_job(
                request,
                p,
                f"tune-{action}",
                f"Host tuning: {action}",
                tuning_work(action, ids),
                ids=ids,
            )
        }


__all__ = ["DEMO_KPIS", "KPI_QUERIES", "prometheus_kpis", "register"]
