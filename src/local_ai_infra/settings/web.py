"""Web administration console settings (``web:`` section).

The console application binds loopback only (decision D-02) and is published by Caddy, the
TLS front, on ``public_port``. These values are chosen in the installer's web step
(``local-ai web setup``) and written to ``/etc/local-ai/web.yaml``; see
``docs/administration/web-console.md``.

Precedence: packaged defaults < ``web:`` in ``config.yaml`` (once the section is registered)
< ``/etc/local-ai/web.yaml`` < ``LOCAL_AI__WEB__<KEY>`` environment variables.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.i18n.languages import AVAILABLE_LANGUAGES, DEFAULT_LANGUAGE, check_language
from local_ai_infra.settings.base import StrictModel

TlsMode = Literal["letsencrypt", "internal", "provided"]
TLS_MODES: tuple[str, ...] = ("letsencrypt", "internal", "provided")

# Let's Encrypt ACME directories (verified 2026-12-15, letsencrypt.org/docs/acme-protocol-updates).
LETSENCRYPT_PRODUCTION = "https://acme-v02.api.letsencrypt.org/directory"
LETSENCRYPT_STAGING = "https://acme-staging-v02.api.letsencrypt.org/directory"

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
DOMAIN_RE = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*\.?$")
USERNAME_PATTERN = r"^[a-z_][a-z0-9_.-]{0,31}$"


class WebSettings(StrictModel):
    enabled: bool = True
    bind: str = "127.0.0.1"
    """Address of the console application (uvicorn). Loopback only: Caddy is the front."""
    internal_port: int = Field(default=8090, ge=1024, le=65535)
    public_port: int = Field(default=9443, ge=1, le=65535)
    """HTTPS port served by Caddy for the console (operator-chosen in the installer)."""
    http_port: int = Field(default=80, ge=1, le=65535)
    """Plain HTTP port: ACME HTTP-01 challenge and HTTP to HTTPS redirect."""
    domain: str | None = None
    """Public DNS name (required for ``letsencrypt``; optional otherwise)."""
    extra_names: tuple[str, ...] = ()
    """Additional host names or IP addresses the certificate covers (``internal`` mode)."""
    tls_mode: TlsMode = "internal"
    acme_email: str | None = Field(default=None, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    acme_staging: bool = False
    """Use the Let's Encrypt staging CA (tests: untrusted certificates, high rate limits)."""
    cert_file: str | None = None
    key_file: str | None = None
    """``provided`` mode: installed copies under ``/etc/local-ai/caddy/tls/``."""
    grafana_url: str | None = "http://127.0.0.1:3000"
    """Internal Grafana address; ``None`` disables the /grafana proxy and dashboard links."""
    grafana_proxy: bool = True
    """Publish Grafana under ``/grafana`` through Caddy (Grafana needs ``serve_from_sub_path``)."""
    api_upstream: str | None = None
    """Optional ``host:port`` of the authenticated API front proxied under ``/v1``."""
    session_idle_minutes: int = Field(default=30, ge=5, le=240)
    session_absolute_hours: int = Field(default=12, ge=1, le=72)
    login_max_failures: int = Field(default=5, ge=3, le=20)
    lockout_base_seconds: int = Field(default=30, ge=5, le=3600)
    lockout_max_seconds: int = Field(default=900, ge=60, le=86400)
    admin_mfa: Literal["off", "optional", "required"] = "optional"
    """Second factor (TOTP) for console admins: ``required`` forces enrollment at next login."""
    job_workers: int = Field(default=2, ge=1, le=8)
    inventory_refresh_minutes: int = Field(default=60, ge=0, le=10080)
    """Periodic hardware inventory refresh (0 = only at service start and on demand)."""
    live_refresh_seconds: int = Field(default=5, ge=0, le=300)
    """Default auto-refresh of live values in the browser (0 = off; selectable per page)."""
    caddy_source: Literal["release-binary", "system"] = "release-binary"
    cert_warn_days: int = Field(default=14, ge=1, le=365)
    """WARNING below this many days of validity (capped at 1/4 of the certificate lifetime
    so short-lived certificates do not warn permanently)."""
    cert_critical_days: int = Field(default=7, ge=0, le=365)
    """CRITICAL below this many days (capped at 1/8 of the lifetime)."""
    cert_provided_warn_days: int = Field(default=30, ge=1, le=365)
    """WARNING threshold for ``provided`` certificates: nothing renews them automatically."""
    cert_check_cache_seconds: int = Field(default=300, ge=0, le=86400)
    """How long the console reuses a certificate check ("Check now" bypasses it)."""
    cert_auto_renew: bool = True
    """``local-ai-cert-check.timer``: when Caddy's renewal is overdue, restart Caddy so it
    retries at once (rate-limited to one attempt per day). Caddy stays the only ACME client."""
    default_language: str = DEFAULT_LANGUAGE
    """UI and e-mail language of administrators without a preference of their own, when the browser
    asks for no available language (one of ``i18n.AVAILABLE_LANGUAGES``; installer choice)."""

    @field_validator("domain")
    @classmethod
    def _valid_domain(cls, value: str | None) -> str | None:
        if value is not None and (len(value) > 253 or not DOMAIN_RE.match(value)):
            raise ValueError(f"not a valid DNS name: {value!r}")
        return value.lower().rstrip(".") if value else value

    @field_validator("extra_names")
    @classmethod
    def _valid_names(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            try:
                ip_address(name)
            except ValueError:
                if len(name) > 253 or not DOMAIN_RE.match(name):
                    raise ValueError(f"not a DNS name or IP address: {name!r}") from None
        return value

    @field_validator("default_language")
    @classmethod
    def _known_language(cls, value: str) -> str:
        code = check_language(value)
        if code is None:
            raise ValueError(f"a language is required (one of {', '.join(AVAILABLE_LANGUAGES)})")
        return code

    @field_validator("bind")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if not ip_address(value).is_loopback:
            raise ValueError("the console binds loopback only; Caddy publishes it (D-02)")
        return value

    @model_validator(mode="after")
    def _coherent(self) -> WebSettings:
        if self.tls_mode == "letsencrypt" and not self.domain:
            raise ValueError("tls_mode=letsencrypt requires a public domain")
        if self.tls_mode == "provided" and not (self.cert_file and self.key_file):
            raise ValueError("tls_mode=provided requires cert_file and key_file")
        if self.public_port == self.http_port:
            raise ValueError("public_port and http_port must differ")
        if self.internal_port in (self.public_port, self.http_port):
            raise ValueError("internal_port must differ from the public ports")
        if self.cert_critical_days >= self.cert_warn_days:
            raise ValueError("cert_critical_days must be lower than cert_warn_days")
        return self

    def server_names(self) -> tuple[str, ...]:
        names = [self.domain] if self.domain else []
        names += [n for n in self.extra_names if n not in names]
        if not names:
            names = ["localhost"]
        return tuple(names)

    def public_url(self) -> str:
        host = self.server_names()[0]
        port = "" if self.public_port == 443 else f":{self.public_port}"
        return f"https://{host}{port}/admin/"


def web_settings_file(etc: Path) -> Path:
    return etc / "web.yaml"


def load_web_settings(
    etc: Path,
    base: Mapping[str, Any] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> WebSettings:
    """Merge ``base`` (the ``web:`` section of config.yaml, if any), ``web.yaml`` and env."""
    data: dict[str, Any] = dict(base or {})
    path = web_settings_file(etc)
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path}: top level must be a mapping")
        section = loaded.get("web", loaded)
        if not isinstance(section, dict):
            raise ConfigError(f"{path}: 'web' must be a mapping")
        data.update(section)
    prefix = "LOCAL_AI__WEB__"
    for name, value in (environ if environ is not None else os.environ).items():
        if name.startswith(prefix) and len(name) > len(prefix):
            data[name[len(prefix) :].lower()] = yaml.safe_load(value) if value else value
    try:
        return WebSettings.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"web.{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(
            f"invalid web console configuration: {problems}",
            hint=f"fix {path} or re-run 'local-ai web setup'",
        ) from exc
