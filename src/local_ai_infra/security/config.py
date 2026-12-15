"""Load the data files under ``config/security`` (sources, component mapping, advisories).

An operator file ``/etc/local-ai/security/sources.yaml`` may override keys of the packaged
``sources.yaml`` (for example a CVE mirror path or an internal proxy URL).
"""

from __future__ import annotations

from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from local_ai_infra.core.errors import ConfigError


def data_dir() -> Path:
    source = Path(__file__).resolve().parents[3] / "config" / "security"
    if source.is_dir():
        return source
    return Path(str(resources.files("local_ai_infra") / "_data" / "config" / "security"))


def read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as exc:
        raise ConfigError(f"missing data file {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_sources(etc: Path | None = None) -> dict[str, Any]:
    data = _packaged("sources.yaml")
    if etc is not None:
        override = etc / "security" / "sources.yaml"
        if override.exists():
            data = _merge(data, read_yaml(override))
    return data


def load_components() -> dict[str, Any]:
    return _packaged("components.yaml")


@cache
def _packaged_cached(name: str) -> dict[str, Any]:
    return read_yaml(data_dir() / name)


def _packaged(name: str) -> dict[str, Any]:
    return dict(_packaged_cached(name))


def schema_path(name: str) -> Path:
    return data_dir() / "schemas" / name
