"""SMTP settings (``/etc/local-ai/smtp.yaml``), alert policy and the write-only SMTP password.

The settings file holds no secret (mode 0640). It has two sections: ``smtp`` (the relay)
and ``alerts`` (recipients and the CVE alert policy, :class:`AlertSettings`); writing one
section keeps the other. The password lives in
``/etc/local-ai/secrets/smtp.password`` (mode 0600, directory 0700): it is written by the
console or the CLI and never displayed back.
"""

from __future__ import annotations

import re
from ipaddress import ip_address
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.settings.base import StrictModel

if TYPE_CHECKING:
    from local_ai_infra.core.transaction import Transaction

SETTINGS_FILE_MODE = 0o640
PASSWORD_FILE_MODE = 0o600
MAX_PASSWORD_LENGTH = 1024
ADDRESS_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
HOST_RE = re.compile(r"^[A-Za-z0-9.:\[\]-]{1,253}$")


def is_loopback_host(host: str) -> bool:
    name = host.strip().lower().strip("[]")
    if name == "localhost":
        return True
    try:
        return ip_address(name).is_loopback
    except ValueError:
        return False


class SmtpSettings(StrictModel):
    enabled: bool = False
    host: str = ""
    port: int = Field(default=587, ge=1, le=65535)
    security: Literal["starttls", "tls", "none"] = "starttls"
    """``starttls`` (port 587), ``tls`` (implicit TLS, port 465), ``none`` (loopback only)."""
    username: str = ""
    """Empty: no authentication. The password is in ``secrets/smtp.password``."""
    from_address: str = ""
    from_name: str = "local-ai"
    reply_to: str = ""
    timeout: float = Field(default=10.0, ge=1.0, le=120.0)
    verify_tls: bool = True
    """Verify the server certificate. ``False`` is for lab servers only (MITM possible)."""
    ca_file: str | None = None
    """Extra CA bundle (PEM) for a private mail server."""

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        value = value.strip()
        if value and not HOST_RE.match(value):
            raise ValueError("host: a DNS name or an IP address, no spaces")
        return value

    @field_validator("from_address", "reply_to")
    @classmethod
    def _address(cls, value: str) -> str:
        value = value.strip()
        if value and not ADDRESS_RE.match(value):
            raise ValueError(f"not a single e-mail address: {value!r}")
        return value

    @field_validator("from_name", "username")
    @classmethod
    def _one_line(cls, value: str) -> str:
        if any(c in value for c in "\r\n\x00") or len(value) > 128:
            raise ValueError("must be one line of at most 128 characters")
        return value.strip()

    @model_validator(mode="after")
    def _coherent(self) -> SmtpSettings:
        if self.security == "none" and self.host and not is_loopback_host(self.host):
            raise ValueError("security 'none' (no TLS) is allowed only towards a loopback host")
        if self.enabled and (not self.host or not self.from_address):
            raise ValueError("an enabled SMTP configuration needs host and from_address")
        return self


ALERT_SEVERITIES = ("critical", "high", "medium", "low")
MAX_ALERT_RECIPIENTS = 20


class CveAlertSettings(StrictModel):
    """E-mail after a vulnerability scan when new findings appear (``alerts.cve``)."""

    enabled: bool | None = None
    """``None`` (default): on when SMTP is enabled. ``False``: never."""
    min_severity: Literal["critical", "high", "medium", "low"] = "high"
    """Lowest severity that alerts. Known exploited (CISA KEV) findings always alert."""
    digest: bool = True
    """One e-mail per scan listing every new finding; ``False``: one e-mail per finding."""
    max_per_day: int = Field(default=6, ge=1, le=100)
    """Alert e-mails per rolling 24 hours; findings over the limit wait for the next scan."""
    include_model_findings: bool = True
    """Also alert on AI models rated high/critical risk by the model checks."""


class AlertSettings(StrictModel):
    recipients: list[str] = Field(default_factory=list, max_length=MAX_ALERT_RECIPIENTS)
    """Extra addresses (shared mailboxes), added to the console admins that have an e-mail."""
    cve: CveAlertSettings = Field(default_factory=CveAlertSettings)

    @field_validator("recipients")
    @classmethod
    def _recipients(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            value = raw.strip()
            if not value:
                continue
            if not ADDRESS_RE.match(value):
                raise ValueError(f"not a single e-mail address: {value!r}")
            if value.lower() not in (v.lower() for v in out):
                out.append(value)
        return out


def smtp_settings_file(etc: Path) -> Path:
    return etc / "smtp.yaml"


def smtp_password_file(etc: Path) -> Path:
    return etc / "secrets" / "smtp.password"


def parse_smtp_settings(data: dict[str, Any], *, source: str = "smtp") -> SmtpSettings:
    try:
        return SmtpSettings.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"smtp.{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(f"invalid SMTP configuration: {problems}", hint=f"fix {source}") from exc


def _load_file(etc: Path) -> dict[str, Any]:
    path = smtp_settings_file(etc)
    if not path.exists():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: unreadable: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return loaded


def load_smtp_settings(etc: Path) -> SmtpSettings:
    path = smtp_settings_file(etc)
    loaded = _load_file(etc)
    if not loaded:
        return SmtpSettings()
    section = loaded.get("smtp", {k: v for k, v in loaded.items() if k != "alerts"})
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: 'smtp' must be a mapping")
    return parse_smtp_settings(section, source=str(path))


def parse_alert_settings(data: dict[str, Any], *, source: str = "alerts") -> AlertSettings:
    try:
        return AlertSettings.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"alerts.{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(f"invalid alert settings: {problems}", hint=f"fix {source}") from exc


def load_alert_settings(etc: Path) -> AlertSettings:
    section = _load_file(etc).get("alerts") or {}
    if not isinstance(section, dict):
        raise ConfigError(f"{smtp_settings_file(etc)}: 'alerts' must be a mapping")
    return parse_alert_settings(section, source=str(smtp_settings_file(etc)))


def _save(
    tx: Transaction, etc: Path, smtp: SmtpSettings | None, alerts: AlertSettings | None
) -> None:
    """Write ``smtp.yaml``; a section passed as ``None`` keeps its current content."""
    path = smtp_settings_file(etc)
    if smtp is None:
        smtp = load_smtp_settings(etc)
    if alerts is None:
        try:
            alerts = load_alert_settings(etc)
        except ConfigError:
            alerts = AlertSettings()  # an invalid section is replaced by the defaults
    body = "# Managed by local-ai (console /admin/smtp). No secret here.\n" + yaml.safe_dump(
        {"smtp": smtp.model_dump(), "alerts": alerts.model_dump()}, sort_keys=True
    )
    tx.mkdir(path.parent, mode=0o755)
    tx.write_file(path, body.encode("utf-8"), mode=SETTINGS_FILE_MODE)


def save_smtp_settings(tx: Transaction, etc: Path, settings: SmtpSettings) -> None:
    """Write the ``smtp`` section (the ``alerts`` section is kept)."""
    _save(tx, etc, settings, None)


def save_alert_settings(tx: Transaction, etc: Path, alerts: AlertSettings) -> None:
    """Write the ``alerts`` section (the ``smtp`` section is kept)."""
    _save(tx, etc, None, alerts)


def set_smtp_password(tx: Transaction, etc: Path, password: str | None) -> None:
    """Store (or, with ``None``, remove) the SMTP password; never logged nor displayed."""
    path = smtp_password_file(etc)
    if password is None:
        tx.remove_file(path)
        return
    if not password or len(password) > MAX_PASSWORD_LENGTH:
        raise UsageError(f"the SMTP password must have 1 to {MAX_PASSWORD_LENGTH} characters")
    if any(c in password for c in "\r\n\x00"):
        raise UsageError("the SMTP password must not contain line breaks or NUL characters")
    tx.mkdir(path.parent, mode=0o700)
    tx.write_file(path, password.encode("utf-8") + b"\n", mode=PASSWORD_FILE_MODE)


def read_smtp_password(etc: Path) -> str | None:
    from local_ai_infra.apifront.auth import read_secret_file  # noqa: PLC0415 - avoid cycle

    return read_secret_file(smtp_password_file(etc))


def smtp_password_set(etc: Path) -> bool:
    try:
        return smtp_password_file(etc).stat().st_size > 0
    except OSError:
        return False
