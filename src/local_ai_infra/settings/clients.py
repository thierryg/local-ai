"""Client integration settings (Claude Code, OpenCode, Aider, ...)."""

from __future__ import annotations

from pydantic import Field

from local_ai_infra.settings.base import StrictModel


class ClientsSettings(StrictModel):
    base_url: str | None = None
    """Public URL clients use; ``None`` = derived from server.bind_address/api_port."""
    default_model: str | None = None
    max_context_tokens: int = Field(32768, ge=1024)
