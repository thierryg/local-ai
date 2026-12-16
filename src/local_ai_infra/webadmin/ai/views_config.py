"""AI console pages that change configuration: runtime parameters, model presets, routing &
limits, configuration history (diff, rollback, export/import) and the apply step."""

# ruff: noqa: PLR0915 - route tables
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from local_ai_infra.apifront.ai_policy import AiPolicyFile, dump_policy, parse_policy
from local_ai_infra.apifront.config import load_api_front_settings
from local_ai_infra.apifront.limits import LimitRule, ModelQueue
from local_ai_infra.apifront.presets import PRESET_KEYS, RANGE_KEYS, RUNTIMES, ModelPreset
from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.i18n import SOURCE_LANGUAGE, gettext, use_language
from local_ai_infra.runtimes import params as rp
from local_ai_infra.webadmin.ai import changes as ch
from local_ai_infra.webadmin.ai import model_config as mc
from local_ai_infra.webadmin.ai import planner

# Imported at load time: FastAPI resolves the dependency annotations (this module is
# imported lazily by webadmin.ai.register, after webadmin.app).
from local_ai_infra.webadmin.app import AdminDep, CsrfDep, Principal, client_ip

if TYPE_CHECKING:
    from local_ai_infra.webadmin.ai.context import AiConsole

RUNTIME_SLUGS = {"llama.cpp": "llama.cpp", "vllm": "vllm", "ollama": "ollama"}
_LINE_RULE = re.compile(r"^\s*([A-Za-z0-9*?\[\]][A-Za-z0-9._:/@+*?\[\]-]{0,199})\s*(.*)$")
_ALIAS_LINE = re.compile(r"^\s*([^=\s]{1,200})\s*=\s*([^=\s]{1,200})\s*$")


# -- helpers (pure, tested) ----------------------------------------------------------------------
def parse_rule_lines(text: str, keys: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """``name key=value key=value`` per line -> ``{name: {field: value}}``.

    ``keys`` maps the short keys typed by the admin to model field names."""
    out: dict[str, dict[str, Any]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        match = _LINE_RULE.match(line)
        if match is None:
            raise UsageError(
                gettext("line %(number)d: expected 'name key=value ...'", number=number)
            )
        name, rest = match.groups()
        fields: dict[str, Any] = {}
        for item in rest.split():
            key, eq, value = item.partition("=")
            if not eq or key not in keys:
                raise UsageError(
                    gettext(
                        "line %(number)d: unknown setting '%(key)s' (use %(keys)s)",
                        number=number,
                        key=key,
                        keys=", ".join(sorted(keys)),
                    )
                )
            fields[keys[key]] = value
        out[name] = fields
    return out


def format_rule_lines(rules: Mapping[str, Any], keys: Mapping[str, str]) -> str:
    reverse = {v: k for k, v in keys.items()}
    lines = []
    for name, rule in rules.items():
        data = rule.model_dump() if hasattr(rule, "model_dump") else dict(rule)
        parts = [f"{reverse[k]}={_num(v)}" for k, v in data.items() if k in reverse and v]
        lines.append(" ".join([name, *parts]))
    return "\n".join(lines)


def _num(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def parse_aliases(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        match = _ALIAS_LINE.match(line)
        if match is None:
            raise UsageError(
                gettext(
                    "aliases line %(number)d: expected 'public-name = served-model'",
                    number=number,
                )
            )
        out[match.group(1)] = match.group(2)
    return out


RULE_KEYS = {
    "rpm": "requests_per_minute",
    "tpm": "tokens_per_minute",
    "concurrent": "max_concurrent",
}
QUEUE_KEYS = {
    "concurrent": "max_concurrent",
    "queue": "queue_length",
    "timeout": "queue_timeout_seconds",
}


def preset_from_form(form: Mapping[str, str], enforce: list[str]) -> ModelPreset:
    return mc.preset_from_form(form, enforce)


# -- registration ---------------------------------------------------------------------------------
def register(
    app: FastAPI,
    ai: AiConsole,
    *,
    render: Callable[..., Response],
    confirm_page: Callable[..., Response | None],
    submit_job: Callable[..., str],
) -> SimpleNamespace:
    """Register the pages; returns the shared helpers (used by :mod:`.views_models`)."""
    state = ai.state
    del confirm_page  # the change page is the confirmation step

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

    async def api_json(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "JSON body required") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        if body.get("dry_run") is not True and body.get("confirm") is not True:
            raise HTTPException(
                400, 'mutating API calls require "confirm": true (or "dry_run": true)'
            )
        return body

    def current() -> dict[str, str | None]:
        return ch.read_managed(ai.ctx)

    def config_data() -> dict[str, Any]:
        return ch.load_yaml_mapping(current().get(ch.CONFIG), "config.yaml")

    def policy() -> AiPolicyFile:
        text = current().get(ch.POLICY)
        return parse_policy(text) if text else AiPolicyFile()

    def settings_now() -> Any:
        return ch.settings_from_text(current().get(ch.CONFIG))

    def submit_change(request: Request, p: Principal, change: ch.ChangeSet) -> str:
        workflow = ai.workflow()
        ai.pending.put(change)

        def work(job: Any) -> None:
            try:
                workflow.run(change, job)
            finally:
                ai.pending.discard(change.id)

        return submit_job(
            request,
            p,
            "ai-change",
            f"Apply: {change.summary}",
            work,
            change=change.id,
            change_kind=change.kind,
            files=sorted(change.files),
            restart=change.restart,
            reason=change.reason or None,
        )

    def change_page(
        request: Request,
        p: Principal,
        change: ch.ChangeSet,
        *,
        back_to: str,
        impact: dict[str, Any] | None = None,
    ) -> Response:
        ai.pending.put(change)
        audit(
            request,
            p,
            "ai.change.preview",
            target=change.id,
            kind=change.kind,
            files=sorted(change.files),
        )
        return render(
            request,
            "ai/change.html",
            p,
            page=_page_of(change.kind),
            change=change,
            diff=change.diff(),
            back_to=back_to,
            impact=impact,
            iac=ai.iac(),
        )

    def propose(
        kind: str, summary: str, files: dict[str, str | None], p: Principal, reason: str
    ) -> ch.ChangeSet:
        return ch.propose(ai.ctx, kind, summary, files, reason=reason, actor=p.user)

    def api_change(
        request: Request, p: Principal, body: Mapping[str, Any], change: ch.ChangeSet
    ) -> dict[str, Any]:
        if not change.changed:
            return {"changed": False, "change": change.to_dict()}
        if body.get("dry_run") is True:
            ai.pending.put(change)
            audit(request, p, "ai.change.preview", target=change.id, kind=change.kind)
            return {"changed": True, "dry_run": True, "change": change.to_dict()}
        if change.iac and body.get("override_iac") is not True:
            ai.pending.put(change)
            raise HTTPException(
                409,
                {
                    "error": "keys managed by IaC",
                    "keys": change.iac,
                    "change": change.id,
                    "hint": 'repeat with "override_iac": true',
                },
            )
        return {
            "changed": True,
            "job": submit_change(request, p, change),
            "change": change.to_dict(),
        }

    def invalid(exc: LocalAIError) -> HTTPException:
        return HTTPException(400, exc.message + (f" ({exc.hint})" if exc.hint else ""))

    # -- apply / discard -------------------------------------------------------------------------
    @app.post("/admin/ai/changes/{change_id}/apply")
    async def change_apply(request: Request, change_id: str, p: CsrfDep) -> Response:
        form, _ = await form_of(request)
        try:
            change = ai.pending.get(change_id)
        except UsageError as exc:
            flash(p, "error", gettext("Change not applied: %(error)s", error=exc.message))
            return back("/admin/ai/history")
        reason = (form.get("reason") or "").strip()[:500]
        if reason:
            change.reason = reason
        if change.iac and form.get("override_iac") != "on":
            flash(
                p,
                "error",
                gettext(
                    "These keys are managed by IaC: confirm the override (the next "
                    "IaC run reverts the edit) or change the IaC variables instead."
                ),
            )
            return back("/admin/ai/history")
        jid = submit_change(request, p, change)
        return back(f"/admin/jobs/{jid}")

    @app.post("/admin/ai/changes/{change_id}/discard")
    async def change_discard(request: Request, change_id: str, p: CsrfDep) -> Response:
        form, _ = await form_of(request)
        ai.pending.discard(change_id)
        audit(request, p, "ai.change.discard", target=change_id)
        flash(p, "info", gettext("Change discarded; nothing was written."))
        return back(_safe_back(form.get("back_to")))

    @app.post("/admin/api/ai/changes/{change_id}/apply", status_code=202)
    async def api_change_apply(request: Request, change_id: str, p: CsrfDep) -> Any:
        body = await api_json(request)
        try:
            change = ai.pending.get(change_id)
        except UsageError as exc:
            raise invalid(exc) from None
        if body.get("reason"):
            change.reason = str(body["reason"])[:500]
        if change.iac and body.get("override_iac") is not True:
            raise HTTPException(
                409,
                {
                    "error": "keys managed by IaC",
                    "keys": change.iac,
                    "hint": 'repeat with "override_iac": true',
                },
            )
        return {"job": submit_change(request, p, change), "change": change.to_dict()}

    # -- runtime parameters ----------------------------------------------------------------------
    def runtime_context(
        rt: str,
        values: dict[str, Any] | None = None,
        raw: list[str] | None = None,
        errors: dict[str, str] | None = None,
        form: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        settings = settings_now()
        section = getattr(settings.runtimes, rp.SETTINGS_KEY[rt])
        cur_values, cur_raw = rp.current_values(rt, section)
        status = {}
        try:
            status = next((r for r in state.services.runtimes.list() if r["name"] == rt), {})
        except LocalAIError:
            status = {}
        models = [s.id for s in settings.models.selected] + [
            c["id"] for c in planner.catalog_choices(ai.ctx)
        ]
        return {
            "rt": rt,
            "catalog": rp.runtime_params(rt),
            "values": cur_values if values is None else values,
            "current": cur_values,
            "raw_args": " ".join(cur_raw if raw is None else raw),
            "errors": errors or {},
            "enabled": section.enabled,
            "status": status,
            "impact_models": list(dict.fromkeys(models)),
            "impact_model": (form or {}).get("impact_model") or (models[0] if models else ""),
            "form": form or {},
        }

    def _rt(name: str) -> str:
        if name not in RUNTIME_SLUGS:
            raise HTTPException(404, gettext("unknown runtime"))
        return name

    @app.get("/admin/ai/runtimes", response_class=HTMLResponse)
    def params_index(request: Request, p: AdminDep) -> Response:
        settings = settings_now()
        try:
            statuses = {r["name"]: r for r in state.services.runtimes.list()}
        except LocalAIError:
            statuses = {}
        rows = []
        for rt in rp.RUNTIMES:
            section = getattr(settings.runtimes, rp.SETTINGS_KEY[rt])
            values, raw = rp.current_values(rt, section)
            catalog = rp.runtime_params(rt)
            set_count = sum(
                1 for s in catalog.specs if values.get(s.key) is not None and s.store != "setting"
            )
            rows.append(
                {
                    "name": rt,
                    "enabled": section.enabled,
                    "status": statuses.get(rt, {}),
                    "params": len(catalog.specs),
                    "set": set_count,
                    "raw": raw,
                    "doc": catalog.doc,
                }
            )
        return render(
            request,
            "ai/params_index.html",
            p,
            page="ai-params",
            rows=rows,
            default_runtime=settings.runtimes.default,
        )

    @app.get("/admin/ai/runtimes/{name}", response_class=HTMLResponse)
    def params_page(request: Request, name: str, p: AdminDep) -> Response:
        rt = _rt(name)
        prefill = {k[2:]: v for k, v in request.query_params.items() if k.startswith("p_")}
        ctx = runtime_context(rt)
        if prefill:  # from the memory planner ("apply as runtime parameters")
            spec_keys = rp.runtime_params(rt).by_key
            ctx["values"] = {
                **ctx["values"],
                **{k: v for k, v in prefill.items() if k in spec_keys},
            }
            ctx["prefilled"] = True
        return render(request, "ai/params.html", p, page="ai-params", **ctx)

    def values_from_form(rt: str, form: Mapping[str, str]) -> dict[str, Any]:
        return {s.key: form.get(f"p_{s.key}", "") for s in rp.runtime_params(rt).specs}

    def build_runtime_change(
        rt: str, values: Mapping[str, Any], raw_text: str, p: Principal, reason: str
    ) -> tuple[ch.ChangeSet, dict[str, Any]]:
        cleaned = rp.validate_params(rt, values)
        raw = rp.split_raw_args(raw_text)
        data = config_data()
        runtimes = data.setdefault("runtimes", {})
        key = rp.SETTINGS_KEY[rt]
        runtimes[key] = rp.build_section(rt, cleaned, raw, dict(runtimes.get(key) or {}))
        if not runtimes[key]:
            runtimes.pop(key)
        change = propose(
            "runtime-params",
            f"{rt} runtime parameters",
            {ch.CONFIG: ch.dump_config(data)},
            p,
            reason,
        )
        return change, cleaned

    def impact_of(
        rt: str, cleaned: Mapping[str, Any], model_id: str | None, display: bool = False
    ) -> dict[str, Any]:
        settings = settings_now()
        inp = planner.input_from(cleaned, rt, settings.models.vram_safety_margin)
        entry = planner.load_entry(ai.ctx, model_id)
        inp.model_id = model_id
        gpus = planner.gpus_from(ai.snapshot(), state.inventory.load())
        return planner.plan(inp, entry, gpus).to_dict(display=display)

    @app.post("/admin/ai/runtimes/{name}", response_class=HTMLResponse)
    async def params_preview(request: Request, name: str, p: CsrfDep) -> Response:
        rt = _rt(name)
        form, _ = await form_of(request)
        values = values_from_form(rt, form)
        try:
            change, cleaned = await run_in_threadpool(
                build_runtime_change,
                rt,
                values,
                form.get("raw_args", ""),
                p,
                form.get("reason", ""),
            )
        except rp.ParamErrors as exc:
            audit(request, p, "ai.params.invalid", "rejected", target=rt, errors=exc.errors)
            return render(
                request,
                "ai/params.html",
                p,
                status_code=400,
                page="ai-params",
                **runtime_context(
                    rt, values, rp.split_raw_args_safe(form.get("raw_args", "")), exc.errors, form
                ),
            )
        except LocalAIError as exc:
            flash(p, "error", gettext("Invalid configuration: %(error)s", error=exc.message))
            return back(f"/admin/ai/runtimes/{rt}")
        if not change.changed:
            flash(p, "info", gettext("No change: the parameters are already in effect."))
            return back(f"/admin/ai/runtimes/{rt}")
        impact = await run_in_threadpool(impact_of, rt, cleaned, form.get("impact_model"), True)
        return change_page(request, p, change, back_to=f"/admin/ai/runtimes/{rt}", impact=impact)

    @app.post("/admin/ai/partials/impact/{name}", response_class=HTMLResponse)
    async def params_impact(request: Request, name: str, p: CsrfDep) -> Response:
        rt = _rt(name)
        form, _ = await form_of(request)
        error = None
        impact = None
        try:
            cleaned = rp.validate_params(rt, values_from_form(rt, form))
            impact = await run_in_threadpool(impact_of, rt, cleaned, form.get("impact_model"), True)
        except rp.ParamErrors as exc:
            error = "; ".join(f"{k}: {v}" for k, v in exc.errors.items())
        return render(request, "ai/_impact.html", p, impact=impact, error=error)

    @app.get("/admin/api/ai/runtimes/{name}/params")
    def api_params(name: str, _p: AdminDep) -> Any:
        with english():
            rt = _rt(name)
        section = getattr(settings_now().runtimes, rp.SETTINGS_KEY[rt])
        values, raw = rp.current_values(rt, section)
        return {"catalog": rp.to_json(rt), "values": values, "raw_args": raw}

    @app.post("/admin/api/ai/runtimes/{name}/params")
    async def api_params_set(request: Request, name: str, p: CsrfDep) -> Any:
        with english():
            rt = _rt(name)
        body = await api_json(request)
        values = body.get("values") or {}
        if not isinstance(values, dict):
            raise HTTPException(400, "values: object expected")
        raw = body.get("raw_args") or []
        raw_text = " ".join(raw) if isinstance(raw, list) else str(raw)
        try:
            change, cleaned = await run_in_threadpool(
                build_runtime_change, rt, values, raw_text, p, str(body.get("reason", ""))
            )
        except rp.ParamErrors as exc:
            raise HTTPException(422, {"errors": exc.errors}) from None
        except LocalAIError as exc:
            raise invalid(exc) from None
        result = api_change(request, p, body, change)
        if change.changed:
            result["impact"] = await run_in_threadpool(
                impact_of, rt, cleaned, body.get("impact_model")
            )
        return result

    # -- presets ------------------------------------------------------------------------------
    @app.get("/admin/ai/presets", response_class=HTMLResponse)
    def presets_page(request: Request, p: AdminDep, model: str = "") -> Response:
        pol, err = None, None
        try:
            pol = policy()
        except LocalAIError as exc:
            err = exc.message
        presets = pol.presets if pol else {}
        editing = presets.get(model) if model else None
        card_id = mc.catalog_id_for(settings_now(), model) if model else None
        card = mc.card_defaults(card_id)
        return render(
            request,
            "ai/presets.html",
            p,
            page="ai-presets",
            presets=presets,
            error=err,
            model=model[:200],
            editing=editing,
            keys=PRESET_KEYS,
            groups=mc.preset_groups(),
            range_keys=RANGE_KEYS,
            runtimes=RUNTIMES,
            profiles=mc.profiles(),
            card=card,
            card_id=card_id,
            diff=mc.diff_rows(editing, card),
            served=ai.served_models(),
        )

    def presets_change(
        new: dict[str, ModelPreset], summary: str, p: Principal, reason: str
    ) -> ch.ChangeSet:
        pol = policy()
        updated = pol.model_copy(update={"presets": new})
        return propose("presets", summary, {ch.POLICY: dump_policy(updated)}, p, reason)

    @app.post("/admin/ai/presets", response_class=HTMLResponse)
    async def presets_save(request: Request, p: CsrfDep) -> Response:
        form, multi = await form_of(request)
        model = (form.get("model") or "").strip()
        action = form.get("action", "save")
        try:
            presets = dict(policy().presets)
            if action == "delete":
                presets.pop(model, None)
                summary = f"delete preset {model}"
            else:
                presets[model] = preset_from_form(form, multi.get("enforce", []))
                summary = f"preset {model}"
            change = await run_in_threadpool(
                presets_change, presets, summary, p, form.get("reason", "")
            )
        except (LocalAIError, ValueError) as exc:
            message = exc.message if isinstance(exc, LocalAIError) else _pydantic_text(exc)
            audit(request, p, "ai.presets.invalid", "rejected", target=model[:200], error=message)
            flash(p, "error", gettext("Preset not saved: %(error)s", error=message))
            return back(f"/admin/ai/presets?model={model}" if model else "/admin/ai/presets")
        if not change.changed:
            flash(p, "info", gettext("No change."))
            return back("/admin/ai/presets")
        return change_page(request, p, change, back_to="/admin/ai/presets")

    @app.get("/admin/api/ai/presets")
    def api_presets(_p: AdminDep) -> Any:
        try:
            pol = policy()
        except LocalAIError as exc:
            raise invalid(exc) from None
        return {
            "presets": {
                k: v.model_dump(mode="json", exclude_none=True) for k, v in pol.presets.items()
            },
            "keys": list(PRESET_KEYS),
        }

    @app.post("/admin/api/ai/presets")
    async def api_presets_set(request: Request, p: CsrfDep) -> Any:
        body = await api_json(request)
        raw = body.get("presets")
        if not isinstance(raw, dict):
            raise HTTPException(400, "presets: object expected (the whole map)")
        try:
            presets = {str(k): ModelPreset.model_validate(v) for k, v in raw.items()}
            change = await run_in_threadpool(
                presets_change, presets, "presets (API)", p, str(body.get("reason", ""))
            )
        except ValueError as exc:
            raise HTTPException(422, _pydantic_text(exc)) from None
        except LocalAIError as exc:
            raise invalid(exc) from None
        return api_change(request, p, body, change)

    # -- routing & limits ------------------------------------------------------------------
    def routing_view() -> dict[str, Any]:
        settings = settings_now()
        pol = policy()
        file_front = ch.load_yaml_mapping(current().get(ch.API_FRONT), "api-front.yaml")
        front = load_api_front_settings(
            ai.ctx.paths.etc, settings.api_front.model_dump(exclude_defaults=True)
        )
        return {
            "aliases": front.model_map,
            "default_model": settings.clients.default_model,
            "disabled": list(pol.routing.disabled_models),
            "limits": pol.limits,
            "front": front,
            "front_file_keys": sorted((file_front.get("api_front", file_front) or {}).keys()),
            "served": ai.served_models(),
            "groups_text": format_rule_lines(pol.limits.groups, RULE_KEYS),
            "users_text": format_rule_lines(pol.limits.users, RULE_KEYS),
            "tokens_text": format_rule_lines(pol.limits.tokens, RULE_KEYS),
            "models_text": format_rule_lines(pol.limits.models, QUEUE_KEYS),
            "aliases_text": "\n".join(f"{k} = {v}" for k, v in front.model_map.items()),
        }

    def routing_change(update: Mapping[str, Any], p: Principal, reason: str) -> ch.ChangeSet:
        """``update``: model_map, default_model, disabled_models, limits (dict),
        api_front (dict of ApiFrontSettings fields). Missing keys are kept."""
        data = config_data()
        pol = policy()
        files: dict[str, str | None] = {}
        if "model_map" in update or "api_front" in update:
            # api-front.yaml overrides config.yaml (apifront.config): a key already set
            # there is changed there, any other key in config.yaml (api_front:).
            front_doc = ch.load_yaml_mapping(current().get(ch.API_FRONT), "api-front.yaml")
            nested = isinstance(front_doc.get("api_front"), dict)
            file_front = dict(front_doc["api_front"] if nested else front_doc)
            front = dict(data.get("api_front") or {})
            values = dict(update.get("api_front") or {})
            if "model_map" in update:
                values["model_map"] = dict(update["model_map"])
            for key, value in values.items():
                target = file_front if key in file_front else front
                if key == "model_map" and not value:
                    target.pop(key, None)
                else:
                    target[key] = value
            data["api_front"] = front
            if not front:
                data.pop("api_front")
            if file_front != (front_doc["api_front"] if nested else front_doc):
                doc = {**front_doc, "api_front": file_front} if nested else file_front
                files[ch.API_FRONT] = yaml.safe_dump(doc, sort_keys=True)
        if "default_model" in update:
            clients = dict(data.get("clients") or {})
            if update["default_model"]:
                clients["default_model"] = str(update["default_model"])
            else:
                clients.pop("default_model", None)
            data["clients"] = clients
            if not clients:
                data.pop("clients")
        files[ch.CONFIG] = ch.dump_config(data)
        new_pol = pol
        if "disabled_models" in update:
            routing = pol.routing.model_copy(
                update={"disabled_models": tuple(update["disabled_models"])}
            )
            new_pol = new_pol.model_copy(update={"routing": routing})
        if "limits" in update:
            from local_ai_infra.apifront.limits import LimitsSettings  # noqa: PLC0415

            new_pol = new_pol.model_copy(
                update={"limits": LimitsSettings.model_validate(update["limits"])}
            )
        files[ch.POLICY] = dump_policy(AiPolicyFile.model_validate(new_pol.model_dump()))
        return propose("routing", "routing and limits", files, p, reason)

    @app.get("/admin/ai/routing", response_class=HTMLResponse)
    def routing_page(request: Request, p: AdminDep) -> Response:
        try:
            view = routing_view()
            err = None
        except LocalAIError as exc:
            view, err = {}, exc.message
        return render(request, "ai/routing.html", p, page="ai-routing", error=err, **view)

    def routing_update_from_form(
        form: Mapping[str, str], multi: Mapping[str, list[str]], served: list[str]
    ) -> dict[str, Any]:
        enabled = set(multi.get("enabled", []))
        known_disabled = set(policy().routing.disabled_models) - set(served)
        disabled = sorted({m for m in served if m not in enabled} | known_disabled)

        def rule(prefix: str) -> dict[str, Any]:
            return {f: form.get(f"{prefix}_{k}") or 0 for k, f in RULE_KEYS.items()}

        scoped = {
            group: parse_rule_lines(form.get(group, ""), RULE_KEYS)
            for group in ("groups", "users", "tokens")
        }
        models = parse_rule_lines(form.get("models", ""), QUEUE_KEYS)
        for rules in scoped.values():
            for values in rules.values():
                LimitRule.model_validate(values)  # early, precise error
        for values in models.values():
            ModelQueue.model_validate(values)
        limits: dict[str, Any] = {
            "per_token": rule("tok"),
            "per_user": rule("usr"),
            **scoped,
            "models": models,
            "max_input_tokens": form.get("max_input_tokens") or 0,
            "max_output_tokens": form.get("max_output_tokens") or 0,
        }
        front: dict[str, Any] = {}
        for key, cast in (
            ("rate_per_minute", float),
            ("rate_burst", int),
            ("max_concurrent_streams", int),
            ("connect_timeout", float),
            ("read_timeout", float),
            ("write_timeout", float),
        ):
            raw = (form.get(f"front_{key}") or "").strip()
            if raw:
                try:
                    front[key] = cast(raw)
                except ValueError:
                    raise UsageError(gettext("%(key)s: not a number", key=key)) from None
        raw_mib = (form.get("front_max_body_mib") or "").strip()
        if raw_mib:
            try:
                front["max_body_bytes"] = int(float(raw_mib) * 2**20)
            except ValueError:
                raise UsageError(gettext("max body size: not a number")) from None
        return {
            "model_map": parse_aliases(form.get("aliases", "")),
            "default_model": (form.get("default_model") or "").strip() or None,
            "disabled_models": disabled,
            "limits": limits,
            "api_front": front,
        }

    @app.post("/admin/ai/routing", response_class=HTMLResponse)
    async def routing_save(request: Request, p: CsrfDep) -> Response:
        form, multi = await form_of(request)
        served = [s for s in multi.get("served", []) if s]
        try:
            update = routing_update_from_form(form, multi, served)
            change = await run_in_threadpool(routing_change, update, p, form.get("reason", ""))
        except (LocalAIError, ValueError) as exc:
            message = exc.message if isinstance(exc, LocalAIError) else _pydantic_text(exc)
            flash(p, "error", gettext("Not saved: %(error)s", error=message))
            return back("/admin/ai/routing")
        if not change.changed:
            flash(p, "info", gettext("No change."))
            return back("/admin/ai/routing")
        return change_page(request, p, change, back_to="/admin/ai/routing")

    @app.get("/admin/api/ai/routing")
    def api_routing(_p: AdminDep) -> Any:
        try:
            view = routing_view()
        except LocalAIError as exc:
            raise invalid(exc) from None
        return {
            "model_map": view["aliases"],
            "default_model": view["default_model"],
            "disabled_models": view["disabled"],
            "served": view["served"],
            "limits": view["limits"].model_dump(mode="json"),
            "api_front": view["front"].model_dump(
                mode="json",
                include={
                    "rate_per_minute",
                    "rate_burst",
                    "max_concurrent_streams",
                    "max_body_bytes",
                    "connect_timeout",
                    "read_timeout",
                    "write_timeout",
                },
            ),
        }

    @app.post("/admin/api/ai/routing")
    async def api_routing_set(request: Request, p: CsrfDep) -> Any:
        body = await api_json(request)
        allowed = {"model_map", "default_model", "disabled_models", "limits", "api_front"}
        update = {k: v for k, v in body.items() if k in allowed}
        if not update:
            raise HTTPException(400, f"nothing to change (keys: {', '.join(sorted(allowed))})")
        try:
            change = await run_in_threadpool(routing_change, update, p, str(body.get("reason", "")))
        except ValueError as exc:
            raise HTTPException(422, _pydantic_text(exc)) from None
        except LocalAIError as exc:
            raise invalid(exc) from None
        return api_change(request, p, body, change)

    # -- history, rollback, export / import ------------------------------------------------------
    @app.get("/admin/ai/history", response_class=HTMLResponse)
    def history_page(request: Request, p: AdminDep) -> Response:
        items = ai.history.list()
        latest = ai.history.latest_applied()
        return render(
            request,
            "ai/history.html",
            p,
            page="ai-history",
            items=items,
            latest=latest["version"] if latest else None,
            iac=ai.iac(),
            drifted=ai.drift(),
        )

    def version_view(version: int) -> dict[str, Any]:
        entry = ai.history.get(version)
        now = current()
        files = entry.get("files") or {}
        vs_current = "".join(
            ch.unified_diff(n, now.get(n), files.get(n))
            for n in ch.MANAGED
            if n in files and now.get(n) != files.get(n)
        )
        return {
            "entry": {k: v for k, v in entry.items() if k != "files"},
            "vs_current": vs_current,
            "files": sorted(files),
        }

    def _version(raw: str) -> int:
        if not raw.isdigit() or len(raw) > 6:
            raise HTTPException(404, gettext("unknown version"))
        return int(raw)

    @app.get("/admin/ai/history/{version}", response_class=HTMLResponse)
    def history_entry(request: Request, version: str, p: AdminDep) -> Response:
        try:
            view = version_view(_version(version))
        except UsageError as exc:
            raise HTTPException(404, exc.message) from None
        return render(request, "ai/history_entry.html", p, page="ai-history", **view)

    @app.post("/admin/ai/history/{version}/rollback", response_class=HTMLResponse)
    async def history_rollback(request: Request, version: str, p: CsrfDep) -> Response:
        form, _ = await form_of(request)
        number = _version(version)
        try:
            change = await run_in_threadpool(
                ch.rollback_change, ai.ctx, ai.history, number, p.user, form.get("reason", "")
            )
        except LocalAIError as exc:
            flash(p, "error", gettext("Rollback impossible: %(error)s", error=exc.message))
            return back(f"/admin/ai/history/{number}")
        if not change.changed:
            flash(
                p,
                "info",
                gettext("The configuration already equals version %(version)s.", version=number),
            )
            return back("/admin/ai/history")
        return change_page(request, p, change, back_to="/admin/ai/history")

    @app.get("/admin/ai/config/export")
    def config_export(request: Request, p: AdminDep) -> Response:
        text = ch.export_bundle(ai.ctx)
        audit(request, p, "ai.config.export")
        return Response(
            text,
            media_type="application/yaml; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="local-ai-config.yaml"'},
        )

    @app.post("/admin/ai/config/import", response_class=HTMLResponse)
    async def config_import(request: Request, p: CsrfDep) -> Response:
        form = await request.form()
        text = str(form.get("bundle") or "")
        upload = form.get("file")
        if upload is not None and not isinstance(upload, str):
            data = await upload.read(1_000_001)
            if len(data) > 1_000_000:
                flash(p, "error", gettext("Import refused: larger than 1 MB."))
                return back("/admin/ai/history")
            text = data.decode("utf-8", "replace") or text
        reason = str(form.get("reason") or "import")
        try:
            files = await run_in_threadpool(ch.import_files, ai.ctx, text)
            change = await run_in_threadpool(
                lambda: propose("import", "import of an exported configuration", files, p, reason)
            )
        except (LocalAIError, ValueError) as exc:
            message = exc.message if isinstance(exc, LocalAIError) else _pydantic_text(exc)
            audit(request, p, "ai.config.import", "rejected", error=message)
            flash(
                p, "error", gettext("Import rejected (nothing written): %(error)s", error=message)
            )
            return back("/admin/ai/history")
        if not change.changed:
            flash(p, "info", gettext("The imported configuration equals the current one."))
            return back("/admin/ai/history")
        return change_page(request, p, change, back_to="/admin/ai/history")

    @app.get("/admin/api/ai/history")
    def api_history(_p: AdminDep) -> Any:
        return {"versions": ai.history.list(), "drifted": ai.drift(), "iac": ai.iac().to_dict()}

    @app.post("/admin/ai/history/record")
    async def history_record(request: Request, p: CsrfDep) -> Response:
        form, _ = await form_of(request)
        try:
            entry = await run_in_threadpool(
                lambda: ch.record_external(
                    ai.ctx,
                    ai.history,
                    actor=p.user,
                    source="console",
                    reason=form.get("reason") or "recorded drift (external edit)",
                )
            )
        except LocalAIError as exc:
            flash(p, "error", gettext("Not recorded: %(error)s", error=exc.message))
            return back("/admin/ai/history")
        audit(request, p, "ai.config.record", version=entry["version"] if entry else None)
        flash(
            p,
            "ok" if entry else "info",
            gettext("Recorded as version %(version)s.", version=entry["version"])
            if entry
            else gettext("Nothing to record."),
        )
        return back("/admin/ai/history")

    @app.get("/admin/api/ai/history/{version}")
    def api_history_entry(version: str, _p: AdminDep) -> Any:
        try:
            with english():
                return version_view(_version(version))
        except UsageError as exc:
            raise HTTPException(404, exc.message) from None

    @app.post("/admin/api/ai/history/{version}/rollback")
    async def api_history_rollback(request: Request, version: str, p: CsrfDep) -> Any:
        body = await api_json(request)
        with english():
            number = _version(version)
        try:
            change = await run_in_threadpool(
                ch.rollback_change,
                ai.ctx,
                ai.history,
                number,
                p.user,
                str(body.get("reason", "")),
            )
        except LocalAIError as exc:
            raise invalid(exc) from None
        return api_change(request, p, body, change)

    @app.get("/admin/api/ai/config/export")
    def api_export(request: Request, p: AdminDep) -> Any:
        audit(request, p, "ai.config.export")
        return yaml.safe_load(ch.export_bundle(ai.ctx))

    @app.post("/admin/api/ai/config/import")
    async def api_import(request: Request, p: CsrfDep) -> Any:
        body = await api_json(request)
        bundle = body.get("bundle")
        text = yaml.safe_dump(bundle) if isinstance(bundle, dict) else str(bundle or "")
        try:
            files = await run_in_threadpool(ch.import_files, ai.ctx, text)
            change = await run_in_threadpool(
                lambda: propose(
                    "import", "import (API)", files, p, str(body.get("reason", "import"))
                )
            )
        except ValueError as exc:
            raise HTTPException(422, _pydantic_text(exc)) from None
        except LocalAIError as exc:
            audit(request, p, "ai.config.import", "rejected", error=exc.message)
            raise invalid(exc) from None
        return api_change(request, p, body, change)

    return SimpleNamespace(
        audit=audit,
        flash=flash,
        back=back,
        form_of=form_of,
        api_json=api_json,
        api_change=api_change,
        change_page=change_page,
        propose=propose,
        policy=policy,
        presets_change=presets_change,
        current=current,
        settings_now=settings_now,
        invalid=invalid,
        english=english,
    )


def _pydantic_text(exc: Exception) -> str:
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            return "; ".join(
                f"{'.'.join(str(x) for x in e.get('loc', ())) or '-'}: {e.get('msg')}"
                for e in errors()
            )
        except TypeError:
            pass
    return str(exc)


def _safe_back(target: str | None) -> str:
    if target and target.startswith("/admin/") and "//" not in target:
        return target
    return "/admin/ai/history"


def _page_of(kind: str) -> str:
    pages = {
        "runtime-params": "ai-params",
        "presets": "ai-presets",
        "routing": "ai-routing",
        "adapters": "ai-adapters",
    }
    return pages.get(kind, "ai-history")


__all__ = ["format_rule_lines", "parse_aliases", "parse_rule_lines", "preset_from_form", "register"]
