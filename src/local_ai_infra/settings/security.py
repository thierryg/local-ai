"""Security policy (decision D-09). Insecure values require explicit opt-in."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator

from local_ai_infra.settings.base import StrictModel


class SecuritySettings(StrictModel):
    require_token: bool = True
    allow_pickle: tuple[str, ...] = ()
    """Explicit ``repo@sha`` exceptions to the pickle ban (empty = none)."""
    allow_remote_code: tuple[str, ...] = ()
    """Explicit ``repo@sha`` exceptions to the ``trust_remote_code`` ban."""
    enforce_min_versions: bool = True
    token_bytes: int = Field(32, ge=24, le=128)
    scan_schedule: Literal["daily", "weekly", "off"] = "daily"
    """``local-ai-security-scan.timer`` (vulnerability scan + CVE alert e-mails); ``off`` = no
    timer (scans only on demand). Applied by ``local-ai install``."""

    @field_validator("scan_schedule", mode="before")
    @classmethod
    def _yaml_off(cls, value: Any) -> Any:
        # YAML 1.1 reads an unquoted ``off`` as false.
        return "off" if value is False else value
