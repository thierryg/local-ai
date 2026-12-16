"""Host firewall settings (``firewall:`` section), see ``docs/administration/firewall.md``.

Defaults are fail-closed: nothing is exposed until ``allowed_sources`` lists the networks that
may reach the TLS front ports. SSH is always kept reachable (``keep_ssh``) and every change is
applied with a timed automatic rollback (``confirm_timeout``).
"""

from __future__ import annotations

from ipaddress import ip_network
from typing import Literal

from pydantic import Field, field_validator

from local_ai_infra.settings.base import StrictModel

Backend = Literal["auto", "nftables", "firewalld", "ufw", "iptables"]
Exposure = Literal["auto", "yes", "no"]


def _cidrs(values: tuple[str, ...]) -> tuple[str, ...]:
    out: list[str] = []
    for value in values:
        try:
            network = ip_network(value.strip(), strict=False)
        except ValueError as exc:
            raise ValueError(f"not an IP address or CIDR: {value!r}") from exc
        text = str(network)
        if text not in out:
            out.append(text)
    return tuple(out)


class SshGuardSettings(StrictModel):
    """SSH brute-force protection (fail2ban ``sshd`` jail), docs/administration/firewall.md.

    Bans are incremental: ``ban_time`` for a first offence, doubled for each new ban of the
    same address up to ``ban_time_max``. Loopback and the addresses of the SSH sessions open
    when the installer runs are never banned (anti-lockout), nor ``ignore_sources``."""

    enabled: bool = True
    max_retry: int = Field(default=5, ge=1, le=100)
    """Failures within ``find_time`` that trigger a ban."""
    find_time: str = Field(default="10m", pattern=r"^\d+[smhdw]$")
    ban_time: str = Field(default="1h", pattern=r"^\d+[smhdw]$")
    ban_time_max: str = Field(default="1w", pattern=r"^\d+[smhdw]$")
    ignore_sources: tuple[str, ...] = ()
    """Networks never banned (an administration bastion...). Keep it narrow: a whole LAN
    here means attackers on that LAN are never banned."""

    @field_validator("ignore_sources")
    @classmethod
    def _valid_cidrs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _cidrs(value)


class FirewallSettings(StrictModel):
    enabled: bool = True
    """Manage firewall rules for local-ai (``local-ai firewall apply`` and the installer)."""
    backend: Backend = "auto"
    """``auto`` = the manager that is active on the host. Never a second, competing manager."""
    allowed_sources: tuple[str, ...] = ()
    """CIDRs allowed to reach the exposed TLS ports. Empty = nothing exposed (fail-closed)."""
    expose_web: Exposure = "auto"
    """Web console port (``web.public_port``). ``auto`` = when the console is installed."""
    expose_api: Exposure = "auto"
    """API front port (``server.api_port``). ``auto`` = when ``server.allow_lan`` is true."""
    expose_chat: Exposure = "auto"
    """Web chat port (``chat.public_port``). ``auto`` = when the chat is enabled and Caddy
    (installed with the console) publishes it."""
    acme_http: bool = True
    """Open ``web.http_port`` to any source when ``web.tls_mode`` is ``letsencrypt`` (HTTP-01)."""
    keep_ssh: bool = True
    """Always allow the SSH port(s). ``false`` needs a critical confirmation."""
    ssh_ports: tuple[int, ...] = ()
    """Empty = detected from ``sshd -T`` / ``sshd_config`` (fallback 22)."""
    ssh_sources: tuple[str, ...] = ()
    """Restrict SSH to these CIDRs (empty = any). Current SSH sessions are always kept."""
    ssh_rate_limit: bool = True
    """Limit new SSH connections per source (nftables/iptables meters, ufw ``limit``)."""
    rate_limit_exposed: bool = False
    """Limit new connections per source to the exposed TLS ports as well."""
    rate_per_minute: int = Field(default=30, ge=1, le=10000)
    """New connections per minute and per source above which packets are dropped."""
    allow_ping: bool = True
    """ICMP/ICMPv6 echo. ICMPv6 neighbor discovery and PMTU are always allowed (RFC 4890)."""
    log_drops: bool = True
    log_rate_per_minute: int = Field(default=10, ge=1, le=1000)
    """Rate limit of the ``local-ai-drop`` log lines."""
    egress: Literal["off", "restricted"] = "off"
    """``restricted`` (advanced, risky): outbound DNS, NTP, HTTP(S) only. nftables/iptables."""
    egress_destinations: tuple[str, ...] = ()
    """``restricted``: CIDRs allowed for HTTP(S) (a mirror or proxy). Empty = any address."""
    extra_blocked_ports: tuple[int, ...] = (50052,)
    """Ports dropped from non-loopback sources in addition to the local-ai services.
    50052 is the default port of llama.cpp ``rpc-server`` (unauthenticated; ai-security §7.4)."""
    confirm_timeout: int = Field(default=300, ge=30, le=3600)
    """Seconds before an unconfirmed change is rolled back automatically."""
    ssh_guard: SshGuardSettings = Field(default_factory=SshGuardSettings)
    """SSH brute-force protection (fail2ban)."""

    @field_validator("allowed_sources", "ssh_sources", "egress_destinations")
    @classmethod
    def _valid_cidrs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _cidrs(value)

    @field_validator("ssh_ports", "extra_blocked_ports")
    @classmethod
    def _valid_ports(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        for port in value:
            if not 1 <= port <= 65535:
                raise ValueError(f"not a TCP port: {port}")
        return tuple(dict.fromkeys(value))


__all__ = ["FirewallSettings"]
