"""Merging generated configuration into existing user files.

Policy: an existing user configuration is never replaced silently. JSON/YAML documents get
our keys deep-merged (other keys preserved; lists of objects are matched by ``id`` or
``name``); a Codex ``config.toml`` gets our provider table and top-level selection keys
replaced textually, then re-parsed to prove nothing else changed. Anything that cannot be
merged safely raises :class:`MergeError`, which the service turns into a conflict.
"""

from __future__ import annotations

import difflib
import json
import re
import tomllib
from typing import Any

import yaml

from local_ai_infra.clients.base import GeneratedFile, MergeMode

_LIST_KEYS = ("id", "name")


class MergeError(ValueError):
    """The existing file cannot be merged automatically."""


def _item_key(item: Any) -> tuple[str, Any] | None:
    if isinstance(item, dict):
        for key in _LIST_KEYS:
            if key in item:
                return key, item[key]
    return None


def deep_merge(
    existing: Any, ours: Any, preserve: tuple[str, ...] = (), *, top: bool = True
) -> Any:
    """Merge ``ours`` into ``existing``; ``preserve`` lists top-level keys kept if present."""
    if isinstance(existing, dict) and isinstance(ours, dict):
        merged = dict(existing)
        for key, value in ours.items():
            if top and key in preserve and key in existing:
                continue
            merged[key] = deep_merge(existing[key], value, top=False) if key in existing else value
        return merged
    if isinstance(existing, list) and isinstance(ours, list):
        result = list(existing)
        for item in ours:
            ident = _item_key(item)
            index = next(
                (
                    i
                    for i, old in enumerate(result)
                    if ident is not None and _item_key(old) == ident
                ),
                None,
            )
            if index is None:
                result.append(item)
            else:
                result[index] = item
        return result
    return ours


def _load(text: str, mode: MergeMode) -> Any:
    if not text.strip():
        return {}
    try:
        if mode is MergeMode.JSON:
            return json.loads(text)
        return yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise MergeError(f"cannot parse existing file ({exc.__class__.__name__}): {exc}") from exc


def merge_text(generated: GeneratedFile, existing: str) -> str:
    """Return the new content of a file that already exists with ``existing`` content."""
    if generated.merge is MergeMode.CODEX_TOML:
        return merge_codex_toml(existing, generated.content)
    if generated.merge not in (MergeMode.JSON, MergeMode.YAML):
        raise MergeError("file is not mergeable")
    current = _load(existing, generated.merge)
    if not isinstance(current, dict):
        raise MergeError("top level of the existing file is not an object/mapping")
    ours = _load(generated.content, generated.merge)
    merged = deep_merge(current, ours, generated.preserve_keys)
    if generated.merge is MergeMode.JSON:
        return json.dumps(merged, indent=2) + "\n"
    return yaml.safe_dump(merged, sort_keys=False, default_flow_style=False)


# -- Codex config.toml -----------------------------------------------------------------
_HEADER = re.compile(r"^\s*\[")


def _toml(text: str) -> dict[str, Any]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise MergeError(f"cannot parse existing TOML: {exc}") from exc


def _split(lines: list[str]) -> tuple[list[str], list[str]]:
    first = next((i for i, line in enumerate(lines) if _HEADER.match(line)), len(lines))
    return lines[:first], lines[first:]


def merge_codex_toml(existing: str, ours: str) -> str:
    """Put our top-level keys and ``[model_providers.<id>]`` table into ``existing``."""
    before = _toml(existing)
    mine = _toml(ours)
    top_keys = [k for k, v in mine.items() if not isinstance(v, dict)]
    providers = mine.get("model_providers", {})
    our_ids = list(providers)

    our_pre, our_tables = _split(ours.splitlines())
    pre, rest = _split(existing.splitlines())
    key_re = re.compile(r"^\s*(" + "|".join(re.escape(k) for k in top_keys) + r")\s*=")
    pre = [line for line in pre if not key_re.match(line) and line not in our_pre]
    kept: list[str] = []
    skipping = False
    for line in rest:
        if _HEADER.match(line):
            header = line.strip().strip("[]").strip()
            skipping = any(
                header == f"model_providers.{pid}" or header.startswith(f"model_providers.{pid}.")
                for pid in our_ids
            )
        if not skipping:
            kept.append(line)
    body = [*our_pre, *pre]
    while kept and not kept[-1].strip():
        kept.pop()
    result = "\n".join([*body, "", *kept, "", *our_tables]).strip("\n") + "\n"

    after = _toml(result)
    # Prove that every key we do not own is unchanged.
    for key, value in before.items():
        if key in top_keys:
            continue
        if key == "model_providers" and isinstance(value, dict):
            others = {k: v for k, v in value.items() if k not in our_ids}
            if {k: v for k, v in after.get(key, {}).items() if k not in our_ids} != others:
                raise MergeError("merge would alter other model providers")
            continue
        if after.get(key) != value:
            raise MergeError(f"merge would alter key {key!r}")
    for key, value in mine.items():
        if key != "model_providers" and after.get(key) != value:
            raise MergeError(f"merged file does not set {key!r}")
    for pid in our_ids:
        if after.get("model_providers", {}).get(pid) != providers[pid]:
            raise MergeError(f"merged file does not define model_providers.{pid}")
    return result


def unified_diff(old: str | None, new: str, label: str) -> str:
    diff = difflib.unified_diff(
        (old or "").splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"{label} (current)" if old is not None else "/dev/null",
        tofile=f"{label} (new)",
    )
    return "".join(diff)
