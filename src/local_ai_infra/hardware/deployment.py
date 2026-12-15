"""local-ai configuration and deployment state (the "config" inventory section).

Read-only and tolerant: every missing file means "not installed", never an error. Secret
values never appear: settings keys that look like credentials keep only path values.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.model import ConfigInfo

_SECRET_KEY = re.compile(r"(?i)(token|secret|password|passwd|api[_-]?key|credential)")
REDACTED = "***REDACTED***"
UNIT_GLOB = re.compile(r"^local-ai([-@.][\w@.-]*)?\.service$")


def redact_settings(value: Any, key: str = "") -> Any:
    """Recursively hide credential-like string values; filesystem paths stay visible."""
    if isinstance(value, Mapping):
        return {k: redact_settings(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_settings(v, key) for v in value]
    if isinstance(value, str) and _SECRET_KEY.search(key) and not value.startswith("/"):
        return REDACTED if value else value
    return value


def _iso(mtime: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _config_file(ctx: AppContext, info: dict[str, Any], unknown: dict[str, str]) -> None:
    path = ctx.config_file or ctx.paths.config_file
    info["config_file"] = str(path)
    try:
        data = path.read_bytes()
        info["config_sha256"] = hashlib.sha256(data).hexdigest()
        info["config_mtime"] = _iso(path.stat().st_mtime)
    except FileNotFoundError:
        unknown["config_sha256"] = "not installed (packaged defaults in effect)"
    except OSError as exc:
        unknown["config_sha256"] = f"unreadable: {exc.strerror}"
    try:
        info["settings"] = redact_settings(ctx.settings.model_dump(mode="json"))
    except ConfigError as exc:
        unknown["settings"] = exc.message


def _state(ctx: AppContext, info: dict[str, Any], unknown: dict[str, str]) -> None:
    paths = ctx.paths
    lock = _json(paths.models_lock)
    if isinstance(lock, dict) and isinstance(lock.get("models"), list):
        info["models_installed"] = len(lock["models"])
    else:
        unknown["models_installed"] = (
            "not installed" if not paths.models_lock.exists() else f"{paths.models_lock} unreadable"
        )
    catalog = paths.state / "catalog" / "catalog.json"
    try:
        info["catalog_age_days"] = round((time.time() - catalog.stat().st_mtime) / 86400, 1)
    except OSError:
        unknown["catalog_age_days"] = "no local catalog (seed catalog in use)"
    try:
        entries = sorted(p for p in paths.journal.iterdir() if p.suffix == ".json")
    except OSError:
        entries = []
    info["journal_entries"] = len(entries)
    if entries:
        last = _json(entries[-1])
        status = last.get("status", "?") if isinstance(last, dict) else "unreadable"
        name = last.get("name", "?") if isinstance(last, dict) else "?"
        info["last_operation"] = f"{entries[-1].stem} ({name}, {status})"
    managed = _json(paths.state / "managed-files.json")
    if isinstance(managed, dict):
        info["managed_files"] = len(managed)
    else:
        unknown["managed_files"] = "not installed"


def _runtimes(env: ProbeEnv, ctx: AppContext) -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        names = sorted(p.name for p in ctx.paths.opt.iterdir() if p.is_dir())
    except OSError:
        return found
    for name in names:
        target = env.link_target(ctx.paths.opt / name / "current")
        if target:
            found[name] = Path(target).name
    return found


def _units(env: ProbeEnv, ctx: AppContext, systemd: bool) -> dict[str, str]:
    units: dict[str, str] = {}
    try:
        names = sorted(p.name for p in ctx.paths.systemd_units.iterdir() if UNIT_GLOB.match(p.name))
    except OSError:
        return units
    for unit in names:
        state = "present"
        if systemd:
            res = env.run(["systemctl", "is-enabled", unit])
            if res is not None and res.stdout.strip():
                state = res.stdout.strip()
        units[unit] = state
    return units


def probe_config(env: ProbeEnv, ctx: AppContext, *, systemd: bool) -> ConfigInfo:
    unknown: dict[str, str] = {}
    info: dict[str, Any] = {}
    _config_file(ctx, info, unknown)
    _state(ctx, info, unknown)
    info["runtimes"] = _runtimes(env, ctx)
    if not info["runtimes"]:
        unknown["runtimes"] = f"not installed (no {ctx.paths.opt}/*/current)"
    info["units"] = _units(env, ctx, systemd)
    if not info["units"]:
        unknown["units"] = "not installed (no local-ai*.service unit)"
    return ConfigInfo(**info, unknown=unknown)
