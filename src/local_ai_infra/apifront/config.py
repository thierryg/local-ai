"""Settings of the API front (``api_front:`` section).

Precedence: packaged defaults < ``api_front:`` in ``config.yaml`` (once the section is
registered in :class:`local_ai_infra.settings.Settings`) < ``/etc/local-ai/api-front.yaml``.
The public TLS port is ``server.api_port`` (Caddy); this process always binds loopback.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.base import StrictModel

RuntimeKind = Literal["llama.cpp", "vllm", "ollama", "openai-compatible"]


class UpstreamSpec(StrictModel):
    """A statically declared upstream (replaces discovery from the runtime registry)."""

    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
    runtime: RuntimeKind = "openai-compatible"
    base_url: str
    """``http://127.0.0.1:<port>``: loopback only (D-02)."""
    key_file: str | None = None
    """File holding the runtime's own API key (or a systemd credential name)."""
    models: tuple[str, ...] = ()
    """Models always routed here, in addition to what ``/v1/models`` reports."""
    capabilities: tuple[str, ...] | None = None
    """Override of the endpoint capabilities (see ``apifront.capabilities``)."""

    @field_validator("base_url")
    @classmethod
    def _loopback(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"not an http(s) URL: {value!r}")
        if parts.hostname != "localhost" and not ip_address(parts.hostname).is_loopback:
            raise ValueError("upstreams must be loopback addresses (decision D-02)")
        return value.rstrip("/")


class ApiFrontSettings(StrictModel):
    enabled: bool = True
    bind: str = "127.0.0.1"
    """Loopback only: Caddy publishes ``server.api_port`` with TLS (D-02)."""
    internal_port: int = Field(default=8081, ge=1024, le=65535)
    allowed_hosts: tuple[str, ...] = ()
    """Extra accepted ``Host`` names (loopback names and the console's names are implicit)."""
    accept_bootstrap_token: bool = True
    """Accept the installer token (``/etc/local-ai/tokens/api.token``) as client ``bootstrap``."""
    token_scopes: tuple[str, ...] = ("inference", "chat-gateway")
    """Console token scopes accepted for inference (admin tokens are for the console API).
    ``chat-gateway`` tokens are only valid with a chat-user identity header (web chat)."""
    model_map: dict[str, str] = Field(default_factory=dict)
    """Explicit aliases, e.g. ``{"claude-*": "qwen3-coder"}`` (fnmatch patterns allowed).
    A model actually served always wins over the map; nothing is mapped implicitly."""
    upstreams: tuple[UpstreamSpec, ...] = ()
    """Static upstreams. Empty = discover the enabled runtimes (``runtimes.*.enabled``)."""
    refresh_seconds: float = Field(default=30.0, ge=2.0, le=3600.0)
    max_body_bytes: int = Field(default=32 * 2**20, ge=2**16, le=2**30)
    connect_timeout: float = Field(default=5.0, gt=0, le=120)
    read_timeout: float = Field(default=900.0, gt=0, le=86400)
    """Between two bytes of the upstream response (long prompts take time to the 1st token)."""
    write_timeout: float = Field(default=60.0, gt=0, le=3600)
    rate_per_minute: float = Field(default=120.0, ge=0)
    """Token bucket refill per client token (0 = no rate limit)."""
    rate_burst: int = Field(default=30, ge=1, le=10000)
    max_concurrent_streams: int = Field(default=8, ge=0, le=1024)
    """Simultaneous streamed requests per client token (0 = unlimited)."""
    access_log: bool = True
    access_log_file: str | None = None
    """Default ``/var/log/local-ai/api-access.log``."""

    @field_validator("bind")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if not ip_address(value).is_loopback:
            raise ValueError("the API front binds loopback only; Caddy publishes it (D-02)")
        return value

    @model_validator(mode="after")
    def _coherent(self) -> ApiFrontSettings:
        for key, target in self.model_map.items():
            if not key or not target or any(c in target for c in "*?["):
                raise ValueError(f"model_map: {key!r} -> {target!r}: target must be a model name")
        names = [u.name for u in self.upstreams]
        if len(names) != len(set(names)):
            raise ValueError("upstreams: names must be unique")
        return self

    def map_model(self, requested: str) -> str | None:
        """Target of an explicit alias (exact key first, then patterns in order)."""
        if requested in self.model_map:
            return self.model_map[requested]
        for pattern, target in self.model_map.items():
            if any(c in pattern for c in "*?[") and fnmatch.fnmatchcase(requested, pattern):
                return target
        return None


def api_front_settings_file(etc: Path) -> Path:
    return etc / "api-front.yaml"


def load_api_front_settings(etc: Path, base: Mapping[str, Any] | None = None) -> ApiFrontSettings:
    """Merge ``base`` (``api_front:`` of config.yaml, if registered) with ``api-front.yaml``."""
    data: dict[str, Any] = dict(base or {})
    path = api_front_settings_file(etc)
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f"{path}: unreadable: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path}: top level must be a mapping")
        section = loaded.get("api_front", loaded)
        if not isinstance(section, dict):
            raise ConfigError(f"{path}: 'api_front' must be a mapping")
        data.update(section)
    try:
        return ApiFrontSettings.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"api_front.{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(
            f"invalid API front configuration: {problems}", hint=f"fix {path}"
        ) from exc
