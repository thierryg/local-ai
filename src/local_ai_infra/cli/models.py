"""`local-ai models` commands: Search, install and manage models."""

from __future__ import annotations

from typing import Annotated, Any

import typer

from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.errors import ExitCode, UsageError
from local_ai_infra.models import service
from local_ai_infra.models.catalog import license_info
from local_ai_infra.models.estimator import check_fit, estimate_memory, human_bytes
from local_ai_infra.models.schema import CATEGORIES, CatalogEntry
from local_ai_infra.models.store import ModelLock
from local_ai_infra.services.model_switch import switch_served_model

app = typer.Typer(help="Search, install and manage models.", no_args_is_help=True)

GIB = 1024**3


def _params(value: int | None) -> str:
    return f"{value / 1e9:.2f}B" if value else "-"


@app.command("list")
def list_models(
    ctx: typer.Context,
    installed: Annotated[bool, typer.Option("--installed", help="Only installed models.")] = False,
    category: Annotated[
        str | None, typer.Option("--category", help=f"Filter: {', '.join(CATEGORIES)}.")
    ] = None,
) -> None:
    """List catalog models (curated seed + refreshed facts)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        if category is not None and category not in CATEGORIES:
            raise UsageError(f"unknown category {category!r}", hint=", ".join(CATEGORIES))
        catalog = service.load(app_ctx)
        lock = ModelLock.load(app_ctx.paths)
        installed_ids = {e.id for e in lock.entries}
        entries = [
            e for e in catalog.filter(category=category) if not installed or e.id in installed_ids
        ]
        if catalog.from_seed:
            app_ctx.console.warn(
                "catalog not refreshed yet: showing seed data (run 'local-ai models refresh')"
            )
        rows = [
            (
                e.id,
                e.category,
                _params(e.parameters),
                e.context_length or "-",
                license_info(e).license_class,
                ",".join(e.formats or []) or "-",
                "yes" if e.id in installed_ids else "",
                e.retrieved_at[:10],
            )
            for e in entries
        ]
        app_ctx.console.table(
            f"Models ({len(entries)})",
            ("Id", "Category", "Params", "Context", "License", "Formats", "Installed", "Retrieved"),
            rows,
        )
        app_ctx.console.result(
            {"ok": True, "models": [_summary(e, e.id in installed_ids) for e in entries]}
        )


def _summary(entry: CatalogEntry, installed: bool) -> dict[str, Any]:
    info = license_info(entry)
    return {
        "id": entry.id,
        "name": entry.name,
        "category": entry.category,
        "source": entry.source.model_dump(),
        "parameters": entry.parameters,
        "context_length": entry.context_length,
        "license": entry.license,
        "license_name": entry.license_name,
        "license_class": info.license_class,
        "formats": entry.formats,
        "curated": entry.curated,
        "installed": installed,
        "sha": entry.sha,
        "retrieved_at": entry.retrieved_at,
    }


@app.command()
def search(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Search text (Hugging Face).")],
    limit: Annotated[int, typer.Option("--limit", min=1, max=100)] = 20,
    all_formats: Annotated[
        bool, typer.Option("--all-formats", help="Do not restrict to GGUF repositories.")
    ] = False,
) -> None:
    """Discover models on Hugging Face (results are NOT curated)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        results = service.search_models(app_ctx, query, limit=limit, gguf_only=not all_formats)
        rows = [
            (
                r.repo,
                r.pipeline_tag or "-",
                r.license or "-",
                r.downloads,
                r.likes,
                "curated" if r.curated else "not curated",
            )
            for r in results
        ]
        app_ctx.console.table(
            f"Hugging Face search: {query}",
            ("Repository", "Task", "License", "Downloads", "Likes", "Status"),
            rows,
        )
        app_ctx.console.info(
            "install an uncurated repo with: local-ai models install hf:<org>/<repo>"
        )
        app_ctx.console.result({"ok": True, "results": [r.to_json() for r in results]})


@app.command()
def refresh(
    ctx: typer.Context,
    ids: Annotated[list[str] | None, typer.Argument(help="Only these model ids.")] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Show the diff; write nothing (same as global).")
    ] = False,
) -> None:
    """Refresh catalog facts from Hugging Face and the Ollama registry (honors --dry-run)."""
    app_ctx = get_ctx(ctx)
    if dry_run:
        app_ctx.dry_run = True
    with handle_errors(app_ctx):
        report = service.refresh_catalog(app_ctx, ids=ids or None)
        code = service.refresh_exit_code(report)
        summary = f"{len(report.refreshed)} refreshed, {len(report.failures)} failed"
        if code is ExitCode.OK:
            app_ctx.console.ok(summary)
        elif code is ExitCode.DEGRADED:
            app_ctx.console.warn(summary)
        else:
            app_ctx.console.fail(summary, hint="check network access to the model sources")
        app_ctx.console.result(
            {"ok": code is ExitCode.OK, "exit_code": int(code), **report.to_json()}
        )
    exit_with(code)


@app.command()
def inspect(
    ctx: typer.Context,
    *,
    model_id: Annotated[str, typer.Argument(metavar="ID")],
    quant: Annotated[str | None, typer.Option("--quant", help="Quantization to estimate.")] = None,
    context: Annotated[int | None, typer.Option("--context", min=256)] = None,
    batch: Annotated[int, typer.Option("--parallel", min=1, help="Concurrent sequences.")] = 1,
    vram_gib: Annotated[float | None, typer.Option("--vram-gib", min=0)] = None,
    ram_gib: Annotated[float | None, typer.Option("--ram-gib", min=0)] = None,
) -> None:
    """Show every field with its provenance, plus a memory estimate."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        entry = service.load(app_ctx).get(model_id)
        info = license_info(entry)
        fields: dict[str, Any] = {}
        for name in (
            "name",
            "organization",
            "category",
            "curated",
            "modalities",
            "parameters",
            "active_parameters",
            "context_length",
            "license",
            "license_name",
            "license_url",
            "gated",
            "formats",
            "quantizations",
            "runtimes",
            "sha",
            "seed_sha",
            "created_at",
            "last_modified",
            "repo_weights_bytes",
        ):
            value = getattr(entry, name)
            if name == "repo_weights_bytes":
                value = human_bytes(value) if value else None
            label = entry.provenance.get(name)
            fields[name] = f"{_fmt(value)}  [{label}]" if label else _fmt(value)
        fields["source"] = entry.display_source
        fields["license_class"] = f"{info.license_class} ({info.reason})"
        fields["license_flags"] = ", ".join(info.flags) or "-"
        fields["files"] = f"{len(entry.files)} file(s)" if entry.files else "- [unverified]"
        fields["retrieved_at"] = entry.retrieved_at
        fields["notes"] = "; ".join(entry.notes) or "-"
        app_ctx.console.kv(entry.id, fields)
        est = estimate_memory(entry, quantization=quant, context=context, batch=batch)
        app_ctx.console.kv(
            "Memory estimate (estimate, not a guarantee)",
            {
                "quantization": est.quantization or "stored dtype",
                "context x parallel": f"{est.context} x {est.batch}",
                "weights": f"{human_bytes(est.weights[0])} - {human_bytes(est.weights[1])} "
                f"(from {est.weights_source})",
                "KV cache": human_bytes(est.kv_cache),
                "runtime overhead": (
                    f"{human_bytes(est.overhead[0])} - {human_bytes(est.overhead[1])}"
                ),
                "total": f"{human_bytes(est.low)} - {human_bytes(est.high)}",
                "notes": "; ".join(est.notes) or "-",
            },
        )
        fit_json = None
        if vram_gib is not None or ram_gib is not None:
            fit = check_fit(
                entry,
                vram_bytes=int((vram_gib or 0) * GIB),
                ram_bytes=int((ram_gib or 0) * GIB),
                safety_margin=app_ctx.settings.models.vram_safety_margin,
                quantization=quant,
                context=context,
                batch=batch,
            )
            app_ctx.console.info(
                f"fit: {fit.verdict}" + (f" -> {fit.recommendation}" if fit.recommendation else "")
            )
            fit_json = fit.to_json()
        app_ctx.console.result(
            {
                "ok": True,
                "entry": entry.to_json(),
                "license_class": info.license_class,
                "license_flags": list(info.flags),
                "estimate": est.to_json(),
                "fit": fit_json,
            }
        )


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "-"
    return str(value)


@app.command()
def install(
    ctx: typer.Context,
    model_id: Annotated[str, typer.Argument(metavar="ID", help="Catalog id or hf:<org>/<repo>.")],
    *,
    file: Annotated[str | None, typer.Option("--file", help="Glob of the files to fetch.")] = None,
    quant: Annotated[
        str | None, typer.Option("--quant", help="GGUF quantization, e.g. Q4_K_M.")
    ] = None,
    revision: Annotated[str | None, typer.Option("--revision", help="Commit SHA to pin.")] = None,
    source: Annotated[
        str | None, typer.Option("--source", help="hf or ollama (default: hf when available).")
    ] = None,
) -> None:
    """Download a model pinned to a commit SHA, verify it and record it in models.lock."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        if file and quant:
            raise UsageError("--file and --quant are mutually exclusive")
        if source not in (None, "hf", "ollama"):
            raise UsageError("--source must be 'hf' or 'ollama'")
        app_ctx.require_root("installing models")
        result = service.install_model(
            app_ctx,
            model_id,
            file_pattern=file,
            quantization=quant,
            revision=revision,
            source=source,
        )
        app_ctx.console.result({"ok": True, "installed": result.model_dump() if result else None})


@app.command()
def remove(
    ctx: typer.Context,
    model_id: Annotated[str, typer.Argument(metavar="ID")],
    revision: Annotated[str | None, typer.Option("--revision", help="Only this revision.")] = None,
) -> None:
    """Remove an installed model (all revisions unless --revision)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("removing models")
        removed = service.remove_model(app_ctx, model_id, revision=revision)
        app_ctx.console.result({"ok": True, "removed": [f"{r.id}@{r.sha}" for r in removed]})


@app.command()
def verify(
    ctx: typer.Context,
    model_id: Annotated[str | None, typer.Argument(metavar="[ID]")] = None,
) -> None:
    """Re-hash installed files against models.lock (exit 10 on mismatch)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        results = service.verify_models(app_ctx, model_id)
        if not results:
            app_ctx.console.info("no installed model")
        app_ctx.console.result(
            {"ok": True, "verified": [{"id": r.id, "sha": r.sha} for r in results]}
        )


@app.command()
def update(
    ctx: typer.Context,
    model_id: Annotated[str, typer.Argument(metavar="ID")],
) -> None:
    """Install the newest revision next to the current one (switch explicitly afterwards)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("updating models")
        result = service.update_model(app_ctx, model_id)
        app_ctx.console.result({"ok": True, "installed": result.model_dump() if result else None})


@app.command()
def switch(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    model_id: Annotated[str, typer.Argument(metavar="ID")],
    revision: Annotated[
        str | None, typer.Option("--revision", help="Installed commit SHA (prefix).")
    ] = None,
    runtime: Annotated[
        str | None,
        typer.Option("--runtime", help="Runtime serving it (default: selection, then default)."),
    ] = None,
    health_timeout: Annotated[
        float, typer.Option("--health-timeout", min=0, help="Seconds to wait for health.")
    ] = 180.0,
    lock_only: Annotated[
        bool,
        typer.Option("--lock-only", help="Only flip models.lock (no reload; needs --revision)."),
    ] = False,
) -> None:
    """Serve an installed model (revision): reconfigure, restart, health check, rollback.

    Exit 8 when the runtime is not healthy within --health-timeout (everything is rolled
    back and the runtime restarted on the previous model); undo a successful switch with
    'local-ai rollback OP-ID'.
    """
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        app_ctx.require_root("switching the served model")
        if lock_only:
            if revision is None:
                raise UsageError("--lock-only needs --revision")
            target = service.switch_revision(app_ctx, model_id, revision)
            app_ctx.console.result({"ok": True, "active": f"{target.id}@{target.sha}"})
            return
        result = switch_served_model(
            app_ctx, model_id, runtime=runtime, revision=revision, health_timeout=health_timeout
        )
        app_ctx.console.result({"ok": True} | result.to_dict())


# -- local import ---------------------------------------------------------------------------
@app.command("import")
def import_(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    path: Annotated[
        str,
        typer.Argument(
            metavar="PATH", help="GGUF file or safetensors directory in the import directory."
        ),
    ],
    name: Annotated[str, typer.Option("--name", help="Model id (used by 'models switch').")],
    license_id: Annotated[
        str | None, typer.Option("--license", help="SPDX id or license name.")
    ] = None,
    license_file: Annotated[
        str | None, typer.Option("--license-file", help="License text (kept next to the files).")
    ] = None,
    base_model: Annotated[
        str | None, typer.Option("--base-model", help="Model it was fine-tuned from (recorded).")
    ] = None,
    accept_license: Annotated[
        bool, typer.Option("--accept-license", help="Accept a license that needs acceptance.")
    ] = False,
) -> None:
    """Copy a local model (fine-tuned, converted...) into the verified store and models.lock.

    The source must be in /var/lib/local-ai/import (symlinks, code and pickle files are
    refused); serve it afterwards with 'local-ai models switch NAME'.
    """
    from pathlib import Path  # noqa: PLC0415

    from local_ai_infra.models import importer  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        if not app_ctx.dry_run:
            app_ctx.require_root("importing models")
        entry = importer.import_model(
            app_ctx,
            Path(path),
            name=name,
            license_id=license_id,
            license_file=Path(license_file) if license_file else None,
            base_model=base_model,
            accept_license=accept_license,
        )
        app_ctx.console.result({"ok": True, "imported": entry.model_dump() if entry else None})


# -- LoRA adapters --------------------------------------------------------------------------
adapters_app = typer.Typer(
    help="LoRA adapters (fine-tuning): register, attach to a served model, detach, remove.",
    no_args_is_help=True,
)
app.add_typer(adapters_app, name="adapters")

_ActorOpt = Annotated[str | None, typer.Option("--actor", help="Who (history).")]
_ReasonOpt = Annotated[str, typer.Option("--reason", "-m", help="Why (history).")]
_OriginOpt = Annotated[
    str, typer.Option("--change-source", help="History source: cli, ansible, ...")
]


def _apply_adapters(  # noqa: PLR0917
    app_ctx: Any, new: Any, summary: str, actor: str | None, reason: str, origin: str
) -> dict[str, Any]:
    from local_ai_infra import configstore as cs  # noqa: PLC0415
    from local_ai_infra.cli.config import run_change  # noqa: PLC0415
    from local_ai_infra.models import adapters  # noqa: PLC0415

    files = adapters.config_files(cs.read_managed(app_ctx).get(cs.CONFIG), new)
    return run_change(
        app_ctx, "adapters", summary, dict(files), actor=actor, reason=reason, source=origin
    )


@adapters_app.command("list")
def adapters_list(ctx: typer.Context) -> None:
    """Registered adapters, their base model, runtime and public name."""
    from local_ai_infra.models import adapters  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        rows = adapters.to_rows(app_ctx.settings)
        if not app_ctx.console.json_mode:
            app_ctx.console.table(
                "LoRA adapters",
                ("Name", "Base", "Runtime", "Format", "Rank", "Public name", "Attached"),
                [
                    (
                        r["name"],
                        r["base"],
                        r["runtime"] or "-",
                        r["format"],
                        r["rank"] or "-",
                        r["public"],
                        "yes" if r["attached"] else "",
                    )
                    for r in rows
                ],
            )
        app_ctx.console.result({"ok": True, "adapters": rows})


@adapters_app.command("add")
def adapters_add(  # noqa: PLR0917 - Typer options
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(metavar="NAME")],
    base: Annotated[str, typer.Option("--base", help="Selected base model (id or alias).")],
    source: Annotated[
        str,
        typer.Option(
            "--source", help="hf:<org>/<repo>@<40-hex commit>, or a path (store or import dir)."
        ),
    ],
    fmt: Annotated[str, typer.Option("--format", help="peft (vLLM) or gguf (llama.cpp).")],
    scale: Annotated[float, typer.Option("--scale", min=0.0, max=4.0)] = 1.0,
    license_id: Annotated[str | None, typer.Option("--license", help="SPDX id.")] = None,
    expose_as: Annotated[
        str | None, typer.Option("--expose-as", help="Public name (default base+name).")
    ] = None,
    allow_user: Annotated[
        list[str] | None, typer.Option("--allow-user", help="Restrict to this user.")
    ] = None,
    allow_group: Annotated[
        list[str] | None, typer.Option("--allow-group", help="Restrict to this group.")
    ] = None,
    file: Annotated[str | None, typer.Option("--file", help="hf: glob of the file(s).")] = None,
    accept_license: Annotated[bool, typer.Option("--accept-license")] = False,
    attach: Annotated[
        bool | None,
        typer.Option("--attach/--no-attach", help="Serve it (default: unchanged; new: no)."),
    ] = None,
    actor: _ActorOpt = None,
    reason: _ReasonOpt = "",
    origin: _OriginOpt = "cli",
) -> None:
    """Register an adapter (idempotent: an identical registration only updates scale,
    public name, allow-lists and attachment)."""
    from local_ai_infra.models import adapters  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        current = app_ctx.settings.models.adapters
        existing = next((a for a in current if a.name == name), None)
        mutable = {
            "scale": scale,
            "expose_as": expose_as,
            "allowed_users": tuple(allow_user or ()),
            "allowed_groups": tuple(allow_group or ()),
            "attached": attach if attach is not None else bool(existing and existing.attached),
        }
        if existing is not None:
            # hf: the pinned source must match; local: the files were copied into the store
            # at registration (re-hashed by 'adapters verify'), the import path is not kept.
            pinned = adapters.parse_source(source)
            same_source = existing.source == source if pinned else existing.source == "local"
            if existing.base != base or existing.format != fmt or not same_source:
                raise UsageError(
                    f"adapter {name} is registered with another base, format or source",
                    hint=f"local-ai models adapters remove {name} first",
                )
            new = adapters.updated(current, name, **mutable)
        else:
            if not app_ctx.dry_run:
                app_ctx.require_root("registering adapters")
            entry = adapters.register(
                app_ctx,
                name=name,
                base=base,
                source=source,
                fmt=fmt,
                scale=scale,
                license_id=license_id,
                expose_as=expose_as,
                allowed_users=tuple(allow_user or ()),
                allowed_groups=tuple(allow_group or ()),
                file_pattern=file,
                accept_license=accept_license,
            )
            new = (*current, entry.model_copy(update={"attached": bool(attach)}))
        result = _apply_adapters(app_ctx, new, f"adapter {name}: add", actor, reason, origin)
        app_ctx.console.result({"ok": True} | result)


def _simple(  # noqa: PLR0917
    ctx: typer.Context, name: str, action: str, actor: Any, reason: str, origin: str, **changes: Any
) -> None:
    from local_ai_infra.models import adapters  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        current = app_ctx.settings.models.adapters
        if action == "remove":
            if not any(a.name == name for a in current):
                app_ctx.console.result({"ok": True, "changed": False})
                return
            new = adapters.without(current, name)
        else:
            new = adapters.updated(current, name, **changes)
        result = _apply_adapters(app_ctx, new, f"adapter {name}: {action}", actor, reason, origin)
        app_ctx.console.result({"ok": True} | result)


@adapters_app.command("attach")
def adapters_attach(  # noqa: PLR0917
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(metavar="NAME")],
    scale: Annotated[float | None, typer.Option("--scale", min=0.0, max=4.0)] = None,
    actor: _ActorOpt = None,
    reason: _ReasonOpt = "",
    origin: _OriginOpt = "cli",
) -> None:
    """Serve the adapter (restarts the base model's runtime and the API front; rollback
    on failure)."""
    changes: dict[str, Any] = {"attached": True}
    if scale is not None:
        changes["scale"] = scale
    _simple(ctx, name, "attach", actor, reason, origin, **changes)


@adapters_app.command("detach")
def adapters_detach(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(metavar="NAME")],
    actor: _ActorOpt = None,
    reason: _ReasonOpt = "",
    origin: _OriginOpt = "cli",
) -> None:
    """Stop serving the adapter (files and registration are kept)."""
    _simple(ctx, name, "detach", actor, reason, origin, attached=False)


@adapters_app.command("remove")
def adapters_remove(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(metavar="NAME")],
    actor: _ActorOpt = None,
    reason: _ReasonOpt = "",
    origin: _OriginOpt = "cli",
) -> None:
    """Unregister the adapter (its files stay in the store: 'models remove' for hf ones)."""
    _simple(ctx, name, "remove", actor, reason, origin)


@adapters_app.command("verify")
def adapters_verify(
    ctx: typer.Context,
    name: Annotated[str | None, typer.Argument(metavar="[NAME]")] = None,
) -> None:
    """Re-hash adapter files against the recorded SHA-256 (exit 10 on mismatch)."""
    from local_ai_infra.models import adapters  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        problems: dict[str, list[str]] = {}
        for adapter in app_ctx.settings.models.adapters:
            if name and adapter.name != name:
                continue
            problems[adapter.name] = adapters.verify(adapter)
            if problems[adapter.name]:
                app_ctx.console.fail(f"{adapter.name}: " + "; ".join(problems[adapter.name]))
            else:
                app_ctx.console.ok(f"{adapter.name}: {len(adapter.files)} file(s) verified")
        bad = [k for k, v in problems.items() if v]
        app_ctx.console.result({"ok": not bad, "problems": problems})
        if bad:
            exit_with(ExitCode.INTEGRITY)
