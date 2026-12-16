"""Helpers of the model configuration pages (presets editor, profiles, model card values,
payload preview, LoRA adapters). Pure functions: tested without the web app."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from local_ai_infra.apifront import presets as ps
from local_ai_infra.apifront.profiles import BY_ID as PROFILES_BY_ID
from local_ai_infra.apifront.profiles import PROFILES
from local_ai_infra.core.errors import UsageError
from local_ai_infra.i18n import gettext

if TYPE_CHECKING:
    from local_ai_infra.settings import Settings

_BOOL = {"on": True, "true": True, "1": True, "off": False, "false": False, "0": False}


def preset_groups() -> list[tuple[str, str, list[ps.PresetField]]]:
    out = []
    for key, title in ps.GROUPS:
        members = [f for f in ps.FIELDS if f.group == key]
        if members:
            out.append((key, title, members))
    return out


def _field_value(spec: ps.PresetField, raw: str) -> Any:
    if spec.kind == "bool":
        value = _BOOL.get(raw.lower())
        if value is None:
            raise UsageError(gettext("%(key)s: expected on or off", key=spec.key))
        return value
    if spec.kind == "lines":
        return tuple(s.strip() for s in raw.splitlines() if s.strip())
    if spec.kind == "json":
        try:
            data = json.loads(raw)
        except ValueError:
            raise UsageError(gettext("%(key)s: not valid JSON", key=spec.key)) from None
        if not isinstance(data, dict):
            raise UsageError(gettext("%(key)s: a JSON object is expected", key=spec.key))
        return data
    if spec.key == "mirostat":
        return int(raw) if raw.isdigit() else raw
    return raw


def preset_from_form(
    form: Mapping[str, str], enforce: Sequence[str], *, use_profile: bool = True
) -> ps.ModelPreset:
    """Build (and validate) a preset from the editor's fields ``g_<key>``, ``enforce`` and
    ``r_<key>_min`` / ``r_<key>_max``."""
    data: dict[str, Any] = {}
    for spec in ps.FIELDS:
        raw = (form.get(f"g_{spec.key}") or "").strip()
        if raw:
            data[spec.key] = _field_value(spec, raw)
    ranges: dict[str, dict[str, str]] = {}
    for key in ps.RANGE_KEYS:
        low = (form.get(f"r_{key}_min") or "").strip()
        high = (form.get(f"r_{key}_max") or "").strip()
        if low or high:
            ranges[key] = {"min": low or None, "max": high or None}  # type: ignore[dict-item]
    data["ranges"] = ranges
    data["description"] = (form.get("description") or "").strip()
    profile = (form.get("profile_id") or "").strip()
    if use_profile and profile in PROFILES_BY_ID:
        data["profile"] = profile
    data["enforce"] = tuple(k for k in enforce if k in ps.PRESET_KEYS)
    return ps.ModelPreset.model_validate(data)


def catalog_id_for(settings: Settings, model: str) -> str | None:
    """Catalog id of the served model ``model`` (selection alias/id, or a catalog id)."""
    from local_ai_infra.models.adapters import served_name  # noqa: PLC0415

    for sel in settings.models.selected:
        if model in (sel.id, sel.alias, served_name(sel)):
            return sel.id
    return model or None


def card_defaults(catalog_id: str | None) -> list[dict[str, Any]]:
    """Model-card sampling values of the curated catalog (seed), with their source."""
    if not catalog_id:
        return []
    from local_ai_infra.models.catalog import load_seed  # noqa: PLC0415

    for entry in load_seed():
        if entry.id == catalog_id:
            return [g.model_dump(mode="json") for g in entry.generation_defaults]
    return []


def card_preset(catalog_id: str, mode: str, current: ps.ModelPreset | None) -> ps.ModelPreset:
    for item in card_defaults(catalog_id):
        if item["mode"] == mode:
            data = current.model_dump() if current is not None else {}
            data.update(item["values"])
            data["profile"] = None
            if not data.get("description"):
                data["description"] = f"model card ({mode})"[:200]
            return ps.ModelPreset.model_validate(data)
    raise UsageError(gettext("no model card values for %(id)s", id=catalog_id))


def diff_rows(
    preset: ps.ModelPreset | None, card: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Set keys of ``preset`` next to the profile it started from and the model card."""
    if preset is None:
        return []
    profile = PROFILES_BY_ID.get(preset.profile or "")
    card_values: dict[str, Any] = dict(card[0]["values"]) if card else {}
    rows = []
    values = preset.values()
    if preset.logprobs_allowed is not None:
        values["logprobs_allowed"] = preset.logprobs_allowed
    for key, value in values.items():
        rows.append(
            {
                "key": key,
                "value": _show(value),
                "enforced": key in preset.enforce,
                "profile": _show(profile.values.get(key)) if profile else "",
                "card": _show(card_values.get(key)),
            }
        )
    return rows


def _show(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, tuple | list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    return str(value)


def preview_from_form(form: Mapping[str, str], enforce: Sequence[str]) -> dict[str, Any]:
    preset = preset_from_form(form, enforce)
    runtime = form.get("preview_runtime") or "llama.cpp"
    if runtime not in ps.RUNTIMES:
        runtime = "llama.cpp"
    raw = (form.get("preview_sample") or "").strip()
    sample: dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            raise UsageError(gettext("the sample request is not valid JSON")) from None
        if not isinstance(parsed, dict):
            raise UsageError(gettext("the sample request must be a JSON object"))
        sample = parsed
    result = ps.preview(preset, runtime=runtime, sample=sample)
    result["runtime"] = runtime
    result["text"] = json.dumps(result["payload"], indent=2, sort_keys=True, ensure_ascii=False)
    return result


def profiles() -> Sequence[Any]:
    return PROFILES


__all__ = [
    "card_defaults",
    "card_preset",
    "catalog_id_for",
    "diff_rows",
    "preset_from_form",
    "preset_groups",
    "preview_from_form",
    "profiles",
]
