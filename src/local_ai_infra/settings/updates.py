"""Automatic OS updates policy (``updates:`` section), see ``docs/administration/updates.md``.

Precedence (lowest -> highest): packaged defaults, ``updates:`` of ``config.yaml`` (IaC),
``/etc/local-ai/updates.yaml`` (written by the console through the root bridge or by
``local-ai updates configure``), environment ``LOCAL_AI__UPDATES__<KEY>``.

Defaults (and why):

* ``mode: security``: security fixes daily, feature updates left to the operator.
* ``hold_gpu_stack: true``: an NVIDIA driver/CUDA/container-toolkit or ROCm upgrade replaces
  user-space libraries under a loaded kernel module ("driver/library version mismatch") and
  breaks inference until a reboot or a driver rebuild.
* ``hold_kernel: false``: a kernel package only takes effect at the next boot (never forced:
  ``reboot: never``), and holding it would block the most important security fixes for good.
  The post-check verifies that DKMS modules were built for the new kernel.
* ``reboot: never``: a reboot unloads the models; the operator chooses when.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, ValidationError, field_validator

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.base import StrictModel

Mode = Literal["security", "all", "notify", "off"]
RebootPolicy = Literal["never", "when-required"]
NotifyPolicy = Literal["on-change", "always", "errors"]

MODES: tuple[str, ...] = ("security", "all", "notify", "off")
REBOOT_POLICIES: tuple[str, ...] = ("never", "when-required")
NOTIFY_POLICIES: tuple[str, ...] = ("on-change", "always", "errors")
SETTINGS_FILE = "updates.yaml"
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
WINDOW_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")
HOLD_RE = re.compile(r"^[A-Za-z0-9*?][A-Za-z0-9.+*?_-]{0,99}$")
"""Package glob: letters, digits, ``. + _ -`` and the ``* ?`` wildcards (safe in every native
configuration format and command line we render it into)."""


class UpdatesSettings(StrictModel):
    mode: Mode = "security"
    """``security`` (security fixes only), ``all`` (every update from the distribution's
    maintenance channels), ``notify`` (check and e-mail, install nothing), ``off``."""
    schedule: str = "03:00"
    """Daily start time (server local time, ``HH:MM``) of ``local-ai-update.timer``."""
    random_delay_minutes: int = Field(default=60, ge=0, le=360)
    """``RandomizedDelaySec`` of the timer (spreads mirror load)."""
    hold_gpu_stack: bool = True
    hold_kernel: bool = False
    hold: tuple[str, ...] = ()
    """Extra package globs never updated automatically (e.g. ``postgresql*``)."""
    reboot: RebootPolicy = "never"
    reboot_window: str = "03:00-05:00"
    """``HH:MM-HH:MM`` (local time, may wrap midnight): ``reboot: when-required`` only reboots
    inside it, and only when no inference request is in flight."""
    notify: NotifyPolicy = "on-change"
    """E-mail the report: ``on-change`` (packages changed, failure or reboot needed),
    ``always``, ``errors``. Needs SMTP (``/admin/smtp``)."""
    max_runtime_minutes: int = Field(default=120, ge=10, le=720)
    min_free_mb: int = Field(default=1024, ge=100, le=1_000_000)
    """Pre-check: free space needed on ``/`` and ``/var`` (``/boot``: 100 MiB)."""
    restart_services: bool = True
    """Restart local-ai auxiliary units that still map replaced libraries (never runtimes)."""
    reboot_warning_days: int = Field(default=7, ge=1, le=365)
    hold_warning_days: int = Field(default=30, ge=1, le=365)

    @field_validator("mode", mode="before")
    @classmethod
    def _yaml_off(cls, value: Any) -> Any:
        return "off" if value is False else value  # YAML 1.1 reads ``off`` as false

    @field_validator("schedule")
    @classmethod
    def _schedule(cls, value: str) -> str:
        value = value.strip()
        if value == "daily":
            return "03:00"
        if not TIME_RE.match(value):
            raise ValueError("schedule must be HH:MM (24 h, server local time)")
        return value

    @field_validator("reboot_window")
    @classmethod
    def _window(cls, value: str) -> str:
        value = value.replace(" ", "")
        if not WINDOW_RE.match(value):
            raise ValueError("reboot_window must be HH:MM-HH:MM")
        start, end = value.split("-")
        if start == end:
            raise ValueError("reboot_window must not be empty")
        return value

    @field_validator("hold", mode="before")
    @classmethod
    def _hold(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = [v for v in re.split(r"[\s,]+", value) if v]
        if not isinstance(value, list | tuple):
            raise ValueError("hold must be a list of package globs")  # noqa: TRY004 - pydantic
        out: list[str] = []
        for item in value:
            text = str(item).strip()
            if not HOLD_RE.match(text):
                raise ValueError(f"invalid package glob {text!r} (letters, digits, . + _ - * ?)")
            if text not in out:
                out.append(text)
        if len(out) > 100:
            raise ValueError("at most 100 hold patterns")
        return tuple(out)

    @property
    def installs(self) -> bool:
        """The mode installs packages (``security`` or ``all``)."""
        return self.mode in ("security", "all")


def settings_file(etc: Path) -> Path:
    return etc / SETTINGS_FILE


def _read_overlay(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    section = loaded.get("updates", loaded)
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: 'updates' must be a mapping")
    return section


def load_updates_settings(
    etc: Path,
    base: Mapping[str, Any] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> UpdatesSettings:
    """Merge ``base`` (``updates:`` of config.yaml), ``updates.yaml`` and the environment."""
    data: dict[str, Any] = dict(base or {})
    path = settings_file(etc)
    data.update(_read_overlay(path))
    prefix = "LOCAL_AI__UPDATES__"
    for name, value in (environ if environ is not None else os.environ).items():
        if name.startswith(prefix) and len(name) > len(prefix):
            data[name[len(prefix) :].lower()] = yaml.safe_load(value) if value else value
    try:
        return UpdatesSettings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(
            f"invalid updates configuration: {validation_text(exc)}",
            hint=f"fix the updates: section of config.yaml or {path}",
        ) from exc


def validation_text(exc: ValidationError) -> str:
    return "; ".join(
        f"updates.{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}"
        for err in exc.errors()
    )


def dump_overlay(settings: UpdatesSettings) -> str:
    data = settings.model_dump()
    data["hold"] = list(settings.hold)
    header = (
        "# Managed by local-ai-infra (console /admin/updates or 'local-ai updates configure').\n"
        "# Overrides the updates: section of config.yaml. See docs/administration/updates.md.\n"
    )
    return header + yaml.safe_dump({"updates": data}, sort_keys=True)


__all__ = [
    "MODES",
    "NOTIFY_POLICIES",
    "REBOOT_POLICIES",
    "UpdatesSettings",
    "dump_overlay",
    "load_updates_settings",
    "settings_file",
    "validation_text",
]
