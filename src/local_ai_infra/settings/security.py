"""Security policy (decision D-09). Insecure values require explicit opt-in."""

from __future__ import annotations

from pydantic import Field

from local_ai_infra.settings.base import StrictModel


class SecuritySettings(StrictModel):
    require_token: bool = True
    allow_pickle: tuple[str, ...] = ()
    """Explicit ``repo@sha`` exceptions to the pickle ban (empty = none)."""
    allow_remote_code: tuple[str, ...] = ()
    """Explicit ``repo@sha`` exceptions to the ``trust_remote_code`` ban."""
    enforce_min_versions: bool = True
    token_bytes: int = Field(32, ge=24, le=128)
