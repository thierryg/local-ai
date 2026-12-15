"""``local-ai tune``: host and runtime optimizations derived from the hardware inventory.

* ``plan``             read-only report grouped by category (risk, impact, state).
* ``apply``            apply the selected optimizations in one transaction (root).
* ``status``           applied / not applied / drifted.
* ``revert``           remove local-ai tuning drop-ins and restore previous values (root).
* ``runtime-profile``  recommended runtime arguments/environment (estimates).
* ``warmup``           read model files once to warm the page cache (read-only).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, ExitCode, UsageError
from local_ai_infra.tuning import (
    EXCLUDED,
    NOT_IMPLEMENTED,
    PROFILES,
    HostFacts,
    Proposal,
    RuntimeProfile,
    apply_optimizations,
    build_facts,
    evaluate,
    recommend_runtime_profile,
    resolve_models,
    revert_optimizations,
    select_optimizations,
    tuning_status,
    verify_optimizations,
)
from local_ai_infra.tuning.engine import profile_default
from local_ai_infra.tuning.warmup import warm_page_cache, weight_files

app = typer.Typer(help="Optimize the host and runtimes for local inference.", no_args_is_help=True)

ProfileOpt = Annotated[
    str, typer.Option("--profile", "-p", help="safe (low risk), balanced (+medium), max (+high).")
]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable result on stdout.")]
InventoryOpt = Annotated[
    Path | None,
    typer.Option(
        "--inventory",
        help="Use a saved inventory JSON (local-ai system inventory "
        "--json) instead of probing the host.",
        exists=True,
        dir_okay=False,
    ),
]
IdsOpt = Annotated[
    list[str] | None, typer.Option(help="Optimization ids (repeat or comma-separate).")
]


def _ids(values: list[str] | None) -> list[str]:
    return [i.strip() for v in values or [] for i in v.split(",") if i.strip()]


def _inventory(app_ctx: AppContext, path: Path | None) -> dict[str, Any]:
    if path is not None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError(f"cannot read inventory {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"{path}: inventory must be a JSON object")
        return data.get("inventory", data) if isinstance(data.get("inventory"), dict) else data
    from local_ai_infra.hardware.inventory import collect_inventory  # noqa: PLC0415 - heavy

    return collect_inventory(app_ctx).to_dict()


def _facts(app_ctx: AppContext, path: Path | None) -> HostFacts:
    return build_facts(app_ctx, _inventory(app_ctx, path))


def _check_profile(profile: str) -> None:
    if profile not in PROFILES:
        raise UsageError(f"unknown profile {profile!r}", hint="use safe, balanced or max")


def _profiles(
    app_ctx: AppContext, facts: HostFacts, models: list[str] | None
) -> dict[str, RuntimeProfile]:
    settings = app_ctx.settings
    selections: list[Any] = list(models) if models else list(settings.models.selected)
    specs = resolve_models(app_ctx.paths, selections)
    return recommend_runtime_profile(facts, settings, specs)


@app.command()
def plan(
    ctx: typer.Context,
    profile: ProfileOpt = "safe",
    json_out: JsonOpt = False,
    inventory: InventoryOpt = None,
) -> None:
    """Show every applicable optimization grouped by category (read-only)."""
    app_ctx = get_ctx(ctx)
    if json_out:
        app_ctx.console.json_mode = True
    with handle_errors(app_ctx):
        _check_profile(profile)
        facts = _facts(app_ctx, inventory)
        result = evaluate(app_ctx, None, app_ctx.settings, facts=facts)
        console = app_ctx.console
        categories: dict[str, list[Proposal]] = {}
        for p in result.proposals:
            categories.setdefault(p.category, []).append(p)
        for category, items in categories.items():
            console.table(
                f"{category}",
                ("id", "risk", "selected", "state", "title", "affects"),
                [
                    (
                        p.optimization_id,
                        p.risk,
                        "advice"
                        if p.advisory
                        else ("yes" if profile_default(p, profile) else "no"),
                        "applied" if p.already_applied else ("-" if p.advisory else "not applied"),
                        p.title,
                        p.metric,
                    )
                    for p in items
                ],
            )
        for p in result.proposals:
            if profile_default(p, profile) or p.advisory:
                console.verbose(f"{p.optimization_id}: impact: {p.impact}; why: {p.reason}")
                for line in p.plan_lines:
                    console.verbose(f"{p.optimization_id}: {line}")
        if result.skipped:
            console.table(
                "Not proposed on this host",
                ("id", "reason"),
                [(s.optimization_id, s.reason) for s in result.skipped],
            )
        profiles = _profiles(app_ctx, facts, None)
        for name, rp in profiles.items():
            console.info(
                f"runtime {name}: {' '.join(rp.args) or '(defaults)'} "
                + " ".join(f"{k}={v}" for k, v in sorted(rp.env.items()))
            )
        selected = [p for p in result.proposals if profile_default(p, profile)]
        console.info(
            f"profile {profile}: {len(selected)} change(s) selected, "
            f"{sum(p.advisory for p in result.proposals)} advice item(s); "
            "details: local-ai -v tune plan; apply: sudo local-ai tune apply"
        )
        console.result(
            {
                "profile": profile,
                "proposals": [
                    p.to_dict() | {"selected": profile_default(p, profile)}
                    for p in result.proposals
                ],
                "skipped": [s.to_dict() for s in result.skipped],
                "excluded": [e.__dict__ for e in EXCLUDED],
                "not_implemented": [e.__dict__ for e in NOT_IMPLEMENTED],
                "runtime_profiles": {k: v.to_dict() for k, v in profiles.items()},
            }
        )


@app.command()
def apply(
    ctx: typer.Context,
    profile: ProfileOpt = "safe",
    include: IdsOpt = None,
    exclude: IdsOpt = None,
    inventory: InventoryOpt = None,
) -> None:
    """Apply the selected optimizations (one transaction, rolled back on failure)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        _check_profile(profile)
        app_ctx.require_root("tune apply")
        facts = _facts(app_ctx, inventory)
        result = evaluate(app_ctx, None, app_ctx.settings, facts=facts)
        selected = select_optimizations(
            app_ctx, result.proposals, include=_ids(include), exclude=_ids(exclude), profile=profile
        )
        todo = [p for p in selected if not p.already_applied]
        if not todo:
            app_ctx.console.ok("nothing to apply: host already tuned for this profile")
            app_ctx.console.result({"ok": True, "applied": []})
            return
        for p in todo:
            app_ctx.console.step(f"{p.optimization_id} ({p.risk} risk)")
            for line in p.plan_lines:
                app_ctx.console.info(f"  {line}")
        app_ctx.confirm(
            f"apply {len(todo)} optimization(s)?", critical=any(p.risk != "low" for p in todo)
        )
        app_ctx.start_operation_log("tune")
        with app_ctx.transaction("tune") as tx:
            apply_optimizations(app_ctx, tx, todo)
        checks = [] if app_ctx.dry_run else verify_optimizations(app_ctx, todo)
        for check in checks:
            (app_ctx.console.ok if check.ok else app_ctx.console.warn)(
                f"verify {check.name}: {check.detail}"
            )
        if any(p.requires_reboot for p in todo):
            app_ctx.console.warn("a reboot is required for some changes to take effect")
        app_ctx.console.info(
            "measure the effect: local-ai monitoring probe (TTFT, tokens/s) "
            "before/after; undo: sudo local-ai tune revert"
        )
        app_ctx.console.result(
            {
                "ok": all(c.ok for c in checks),
                "applied": [p.optimization_id for p in todo],
                "checks": [c.to_dict() for c in checks],
            }
        )
    exit_with(ExitCode.OK if all(c.ok for c in checks) else ExitCode.VERIFY)


@app.command()
def status(ctx: typer.Context, inventory: InventoryOpt = None) -> None:
    """Applied / not applied / drifted state of every actionable optimization."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        facts = _facts(app_ctx, inventory)
        rows = tuning_status(app_ctx, facts, app_ctx.settings)
        app_ctx.console.table(
            "Tuning status",
            ("id", "status", "detail"),
            [(r.optimization_id, r.status, r.detail) for r in rows],
        )
        app_ctx.console.result([r.to_dict() for r in rows])
    exit_with(ExitCode.DEGRADED if any(r.status == "drifted" for r in rows) else ExitCode.OK)


@app.command()
def revert(
    ctx: typer.Context,
    ids: IdsOpt = None,
    everything: Annotated[
        bool, typer.Option("--all", help="Also remove local-ai tuning files not in the record.")
    ] = False,
    inventory: InventoryOpt = None,
) -> None:
    """Remove local-ai tuning drop-ins and restore the recorded previous values."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("tune revert")
        facts = _facts(app_ctx, inventory)
        app_ctx.confirm("revert local-ai tuning?")
        app_ctx.start_operation_log("tune-revert")
        with app_ctx.transaction("tune-revert") as tx:
            done = revert_optimizations(
                app_ctx, tx, facts, app_ctx.settings, ids=_ids(ids) or None, everything=everything
            )
        if not done:
            app_ctx.console.ok("nothing to revert")
        app_ctx.console.result({"ok": True, "reverted": done})


@app.command("runtime-profile")
def runtime_profile(
    ctx: typer.Context,
    runtime: Annotated[str | None, typer.Option(help="llama.cpp, vllm or ollama.")] = None,
    model: Annotated[
        list[str] | None, typer.Option(help="Catalog id (repeatable); default: models.selected.")
    ] = None,
    inventory: InventoryOpt = None,
) -> None:
    """Recommended runtime arguments and environment (all numbers are estimates)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        facts = _facts(app_ctx, inventory)
        profiles = _profiles(app_ctx, facts, model)
        if runtime is not None:
            key = {"llamacpp": "llama.cpp", "llama": "llama.cpp"}.get(runtime, runtime)
            if key not in profiles:
                raise UsageError(
                    f"no profile for runtime {runtime!r} on this host",
                    hint=f"available: {', '.join(profiles)}",
                )
            profiles = {key: profiles[key]}
        console = app_ctx.console
        for name, rp in profiles.items():
            console.heading(f"{name} (estimate)")
            console.kv(
                "parameters",
                {
                    "args": " ".join(rp.args) or "(defaults)",
                    "env": " ".join(f"{k}={v}" for k, v in sorted(rp.env.items())) or "-",
                    **{f"setting {k}": v for k, v in rp.settings_overrides.items()},
                },
            )
            if rp.models:
                console.table(
                    "models",
                    (
                        "model",
                        "fit",
                        "quant",
                        "ctx/slot",
                        "slots",
                        "kv",
                        "est. GiB",
                        "gpu layers",
                        "warnings",
                    ),
                    [
                        (
                            m.model_id,
                            m.fit,
                            m.quantization or "-",
                            m.context_per_slot or "-",
                            m.slots,
                            m.kv_cache_type,
                            f"{m.total_bytes / 1024**3:.1f}" if m.total_bytes else "?",
                            m.gpu_layers or "-",
                            "; ".join(m.warnings) or "-",
                        )
                        for m in rp.models
                    ],
                )
            for note in rp.notes:
                console.info(note)
        console.result({k: v.to_dict() for k, v in profiles.items()})


@app.command()
def warmup(
    ctx: typer.Context,
    path: Annotated[
        Path | None, typer.Option(help="File or directory (default: model store).", exists=True)
    ] = None,
) -> None:
    """Read model files once so the next load comes from the page cache (read-only)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        root = path or app_ctx.paths.models
        files = weight_files(root) if root.exists() else []
        if not files:
            app_ctx.console.warn(f"no model files under {root}")
            app_ctx.console.result({"files": 0, "bytes_read": 0, "seconds": 0})
            return
        result = warm_page_cache(files)
        app_ctx.console.ok(
            f"read {result.files} file(s), {result.bytes_read / 1024**3:.1f} GiB "
            f"in {result.seconds:.1f}s"
        )
        app_ctx.console.result(result.to_dict())
