"""AI console: model configuration beyond the preset form -- use-case profiles, model card
values, effective payload preview, and LoRA adapters (fine-tuning) management.

Every change is a configuration change (diff preview -> safe apply job -> history, audit,
IaC markers) prepared with the helpers of :mod:`.views_config`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response

from local_ai_infra.apifront import presets as ps
from local_ai_infra.apifront import profiles as pf
from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.i18n import gettext
from local_ai_infra.models import adapters as ad
from local_ai_infra.webadmin.ai import changes as ch
from local_ai_infra.webadmin.ai import model_config as mc

# Imported at load time: FastAPI resolves the dependency annotations.
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import SimpleNamespace

    from local_ai_infra.settings.models import AdapterSettings
    from local_ai_infra.webadmin.ai.context import AiConsole

ADAPTER_ACTIONS = ("register", "attach", "detach", "remove", "update")


def register(  # noqa: PLR0915 - route table
    app: FastAPI, ai: AiConsole, h: SimpleNamespace, *, render: Callable[..., Response]
) -> None:
    def back(url: str) -> Response:
        return cast("Response", h.back(url))

    def change_page(request: Request, p: Principal, change: Any, *, back_to: str) -> Response:
        return cast("Response", h.change_page(request, p, change, back_to=back_to))

    def preset_change(model: str, preset: ps.ModelPreset, p: Principal, reason: str) -> Any:
        presets = dict(h.policy().presets)
        presets[model] = preset
        return h.presets_change(presets, f"preset {model} ({preset.profile or 'card'})", p, reason)

    # -- profiles and model card ----------------------------------------------------------
    @app.post("/admin/ai/presets/profile", response_class=HTMLResponse)
    async def preset_profile(request: Request, p: CsrfDep) -> Response:
        form, _ = await h.form_of(request)
        model = (form.get("model") or "").strip()[:200]
        try:
            if not model:
                raise UsageError(gettext("choose a model first"))
            profile = pf.get_profile(form.get("profile", ""))
            preset = profile.apply(h.policy().presets.get(model))
            change = await run_in_threadpool(
                preset_change, model, preset, p, form.get("reason") or f"profile {profile.id}"
            )
        except (LocalAIError, ValueError) as exc:
            message = exc.message if isinstance(exc, LocalAIError) else str(exc)
            h.flash(p, "error", gettext("Preset not saved: %(error)s", error=message))
            return back(f"/admin/ai/presets?model={model}" if model else "/admin/ai/presets")
        h.audit(request, p, "ai.presets.profile", target=model, profile=profile.id)
        if not change.changed:
            h.flash(p, "info", gettext("No change."))
            return back(f"/admin/ai/presets?model={model}")
        return change_page(request, p, change, back_to="/admin/ai/presets")

    @app.post("/admin/ai/presets/card", response_class=HTMLResponse)
    async def preset_card(request: Request, p: CsrfDep) -> Response:
        form, _ = await h.form_of(request)
        model = (form.get("model") or "").strip()[:200]
        try:
            preset = mc.card_preset(
                form.get("catalog_id", ""), form.get("mode", ""), h.policy().presets.get(model)
            )
            change = await run_in_threadpool(
                preset_change, model, preset, p, form.get("reason") or "model card values"
            )
        except (LocalAIError, ValueError) as exc:
            message = exc.message if isinstance(exc, LocalAIError) else str(exc)
            h.flash(p, "error", gettext("Preset not saved: %(error)s", error=message))
            return back(f"/admin/ai/presets?model={model}")
        h.audit(request, p, "ai.presets.card", target=model, mode=form.get("mode", ""))
        if not change.changed:
            h.flash(p, "info", gettext("No change."))
            return back(f"/admin/ai/presets?model={model}")
        return change_page(request, p, change, back_to="/admin/ai/presets")

    @app.post("/admin/ai/partials/preset-preview", response_class=HTMLResponse)
    async def preset_preview(request: Request, p: CsrfDep) -> Response:
        form, multi = await h.form_of(request)
        error, result = None, None
        try:
            result = mc.preview_from_form(form, multi.get("enforce", []))
        except LocalAIError as exc:
            error = exc.message
        except ValueError as exc:
            error = str(exc)
        return render(request, "ai/_preset_preview.html", p, result=result, error=error)

    @app.get("/admin/api/ai/presets/catalog")
    def api_preset_catalog(_p: AdminDep) -> Any:
        return {
            "groups": [{"key": k, "title": t} for k, t in ps.GROUPS],
            "fields": [
                {
                    "key": f.key,
                    "label": f.label,
                    "group": f.group,
                    "kind": f.kind,
                    "runtimes": {rt: f.fields.get(rt) for rt in ps.RUNTIMES},
                    "anthropic": f.anthropic,
                    "help": f.help,
                    "effect": f.low_high,
                    "recommended": f.recommended,
                    "choices": list(f.choices),
                    "applies": "per request",
                }
                for f in ps.FIELDS
            ],
            "range_keys": list(ps.RANGE_KEYS),
            "profiles": pf.to_json(),
        }

    @app.post("/admin/api/ai/presets/preview")
    async def api_preset_preview(request: Request, _p: CsrfDep) -> Any:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        runtime = str(body.get("runtime") or "llama.cpp")
        if runtime not in ps.RUNTIMES:
            raise HTTPException(400, f"runtime: one of {', '.join(ps.RUNTIMES)}")
        sample = body.get("sample") or {}
        if not isinstance(sample, dict):
            raise HTTPException(400, "sample: object expected")
        try:
            preset = ps.ModelPreset.model_validate(body.get("preset") or {})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return ps.preview(preset, runtime=runtime, sample=sample)

    # -- adapters -----------------------------------------------------------------------------
    def adapters_view() -> dict[str, Any]:
        settings = h.settings_now()
        from local_ai_infra.models.importer import import_dir  # noqa: PLC0415

        imports: list[str] = []
        directory = import_dir(ai.ctx)
        try:
            if directory.is_dir():
                imports = sorted(p.name for p in directory.iterdir())[:50]
        except OSError:
            imports = []
        return {
            "rows": ad.to_rows(settings),
            "bases": [s.alias or s.id for s in settings.models.selected],
            "store": str(ai.ctx.paths.models),
            "import_dir": str(directory),
            "imports": imports,
        }

    @app.get("/admin/ai/adapters", response_class=HTMLResponse)
    def adapters_page(request: Request, p: AdminDep) -> Response:
        try:
            view, err = adapters_view(), None
        except LocalAIError as exc:
            view, err = {"rows": [], "bases": [], "imports": []}, exc.message
        return render(request, "ai/adapters.html", p, page="ai-adapters", error=err, **view)

    def adapters_change(action: str, data: dict[str, Any], p: Principal, reason: str) -> Any:
        """Validate one adapter action; returns the ChangeSet (``models.adapters``)."""
        if action not in ADAPTER_ACTIONS:
            raise UsageError(f"unknown action {action!r}")
        settings = h.settings_now()
        current = settings.models.adapters
        name = str(data.get("name") or "").strip()
        if action == "register":
            source = str(data.get("path") or "").strip()
            if source.startswith("hf:"):
                raise UsageError(
                    gettext("Hugging Face adapters are downloaded by the CLI or Ansible"),
                    hint="local-ai models adapters add NAME --base BASE --source hf:...@SHA",
                )
            entry = _register_local(ai.ctx, settings, name, data, source)
            new = (*current, entry)
        elif action == "remove":
            new = ad.without(current, name)
        elif action == "attach":
            new = ad.updated(current, name, attached=True)
        elif action == "detach":
            new = ad.updated(current, name, attached=False)
        else:
            changes: dict[str, Any] = {}
            if data.get("scale") not in (None, ""):
                changes["scale"] = float(data["scale"])
            for key in ("allowed_users", "allowed_groups"):
                if key in data:
                    raw = data[key]
                    items = raw if isinstance(raw, list) else str(raw).replace(",", " ").split()
                    changes[key] = tuple(str(i) for i in items if str(i))
            new = ad.updated(current, name, **changes)
        files = ad.config_files(h.current().get(ch.CONFIG), new)
        return h.propose("adapters", f"adapter {name}: {action}", files, p, reason)

    @app.post("/admin/ai/adapters", response_class=HTMLResponse)
    async def adapters_save(request: Request, p: CsrfDep) -> Response:
        form, _ = await h.form_of(request)
        action = form.get("action", "")
        try:
            change = await run_in_threadpool(
                adapters_change, action, dict(form), p, form.get("reason", "")
            )
        except (LocalAIError, ValueError) as exc:
            message = exc.message if isinstance(exc, LocalAIError) else str(exc)
            h.audit(request, p, "ai.adapters.invalid", "rejected", operation=action, error=message)
            h.flash(p, "error", gettext("Not saved: %(error)s", error=message))
            return back("/admin/ai/adapters")
        h.audit(request, p, f"ai.adapters.{action}", target=form.get("name", ""))
        if not change.changed:
            h.flash(p, "info", gettext("No change."))
            return back("/admin/ai/adapters")
        return change_page(request, p, change, back_to="/admin/ai/adapters")

    @app.get("/admin/api/ai/adapters")
    def api_adapters(_p: AdminDep) -> Any:
        try:
            view = adapters_view()
        except LocalAIError as exc:
            raise h.invalid(exc) from None
        return {"adapters": view["rows"], "import_dir": view["import_dir"]}

    @app.post("/admin/api/ai/adapters")
    async def api_adapters_set(request: Request, p: CsrfDep) -> Any:
        body = await h.api_json(request)
        action = str(body.get("action") or "")
        try:
            with h.english():
                change = await run_in_threadpool(
                    adapters_change, action, body, p, str(body.get("reason", ""))
                )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except LocalAIError as exc:
            raise h.invalid(exc) from None
        h.audit(request, p, f"ai.adapters.{action}", target=str(body.get("name", "")))
        return h.api_change(request, p, body, change)


def _register_local(
    ctx: Any, settings: Any, name: str, data: dict[str, Any], source: str
) -> AdapterSettings:
    """Console registration: the files must already be in the model store (no copy, no
    download: those need root and run from the CLI or Ansible)."""
    from pathlib import Path  # noqa: PLC0415

    path = Path(source)
    if not ad._inside(path, ctx.paths.models) or path.is_symlink():
        raise UsageError(
            gettext(
                "The adapter must already be in the model store (%(path)s).",
                path=str(ctx.paths.models),
            ),
            hint="local-ai models adapters add (copies from the import directory)",
        )
    users = str(data.get("allowed_users") or "").replace(",", " ").split()
    groups = str(data.get("allowed_groups") or "").replace(",", " ").split()
    return ad.register(
        _with(ctx, settings),
        name=name,
        base=str(data.get("base") or ""),
        source=str(path),
        fmt=str(data.get("format") or ""),
        scale=float(data.get("scale") or 1.0),
        license_id=str(data.get("license") or "") or None,
        expose_as=str(data.get("expose_as") or "") or None,
        allowed_users=users,
        allowed_groups=groups,
        accept_license=str(data.get("accept_license") or "") in ("on", "true", "1", "True"),
    )


def _with(ctx: Any, settings: Any) -> Any:
    """The console context with ``settings`` (the configuration being edited)."""
    from local_ai_infra.configstore import _with_settings  # noqa: PLC0415

    return _with_settings(ctx, settings)


__all__ = ["ADAPTER_ACTIONS", "register"]
