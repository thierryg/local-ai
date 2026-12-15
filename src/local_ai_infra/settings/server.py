"""Server-wide settings: service account, exposure of the API front."""

from __future__ import annotations

from ipaddress import ip_address

from pydantic import Field, field_validator

from local_ai_infra.settings.base import StrictModel


class ServerSettings(StrictModel):
    service_user: str = Field("local-ai", pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    service_group: str = Field("local-ai", pattern=r"^[a-z_][a-z0-9_-]{0,31}$")
    bind_address: str = "127.0.0.1"
    """Address of the authenticated API front. Loopback by default (decision D-02)."""
    api_port: int = Field(8443, ge=1, le=65535)
    tls: bool = True
    allow_lan: bool = False
    """Must be true to bind a non-loopback address (explicit opt-in)."""

    @field_validator("bind_address")
    @classmethod
    def _valid_ip(cls, value: str) -> str:
        ip_address(value)
        return value

    def is_loopback(self) -> bool:
        return ip_address(self.bind_address).is_loopback
