"""Typed configuration (pydantic v2), loaded from YAML.

Precedence (lowest → highest):

1. Packaged defaults: ``config/defaults.yaml``.
2. Operator file: ``/etc/local-ai/config.yaml`` (or ``--config FILE``).
3. Environment: ``LOCAL_AI__<SECTION>__<KEY>=value`` (double underscore = nesting).

Configuration is data, never code: YAML is parsed with ``yaml.safe_load`` and every value
is validated; unknown keys are rejected so typos fail loudly instead of being ignored.
Each section lives in its own module so subsystems evolve independently.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError, model_validator

from local_ai_infra.apifront.config import ApiFrontSettings
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.base import StrictModel
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.clients import ClientsSettings
from local_ai_infra.settings.components import ComponentsSettings
from local_ai_infra.settings.firewall import FirewallSettings
from local_ai_infra.settings.models import ModelsSettings
from local_ai_infra.settings.monitoring import MonitoringSettings
from local_ai_infra.settings.runtimes import RuntimesSettings
from local_ai_infra.settings.security import SecuritySettings
from local_ai_infra.settings.server import ServerSettings
from local_ai_infra.settings.time import TimeSettings
from local_ai_infra.settings.updates import UpdatesSettings
from local_ai_infra.settings.web import WebSettings

ENV_PREFIX = "LOCAL_AI__"


class Settings(StrictModel):
    server: ServerSettings = ServerSettings()
    runtimes: RuntimesSettings = RuntimesSettings()
    models: ModelsSettings = ModelsSettings()
    monitoring: MonitoringSettings = MonitoringSettings()
    security: SecuritySettings = SecuritySettings()
    clients: ClientsSettings = ClientsSettings()
    web: WebSettings = WebSettings()
    api_front: ApiFrontSettings = ApiFrontSettings()
    firewall: FirewallSettings = FirewallSettings()
    chat: ChatSettings = ChatSettings()
    updates: UpdatesSettings = UpdatesSettings()
    time: TimeSettings = TimeSettings()
    components: ComponentsSettings = ComponentsSettings()

    @model_validator(mode="after")
    def _distinct_public_ports(self) -> Settings:
        if self.chat.enabled:
            taken = {
                self.server.api_port: "server.api_port",
                self.web.public_port: "web.public_port",
                self.web.http_port: "web.http_port",
            }
            if self.chat.public_port in taken:
                raise ValueError(
                    f"chat.public_port {self.chat.public_port} is already "
                    f"{taken[self.chat.public_port]}"
                )
        return self


def default_config_path() -> Path:
    """Location of the packaged ``defaults.yaml`` (source tree or installed wheel)."""
    source = Path(__file__).resolve().parents[3] / "config" / "defaults.yaml"
    if source.exists():
        return source
    return Path(str(resources.files("local_ai_infra") / "_data" / "config" / "defaults.yaml"))


def _deep_merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _env_overrides(environ: Mapping[str, str]) -> dict[str, Any]:
    tree: dict[str, Any] = {}
    for name, value in environ.items():
        if not name.startswith(ENV_PREFIX):
            continue
        keys = [k.lower() for k in name[len(ENV_PREFIX) :].split("__") if k]
        if not keys:
            continue
        node = tree
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        node[keys[-1]] = yaml.safe_load(value) if value else value
    return tree


def load_settings(
    config_file: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    defaults: Path | None = None,
) -> Settings:
    """Load and validate settings; raise :class:`ConfigError` with every problem found."""
    data = _read_yaml(defaults or default_config_path())
    if config_file is not None and config_file.exists():
        data = _deep_merge(data, _read_yaml(config_file))
    data = _deep_merge(data, _env_overrides(environ if environ is not None else os.environ))
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        raise ConfigError(f"invalid configuration: {problems}") from exc


__all__ = ["Settings", "default_config_path", "load_settings"]
