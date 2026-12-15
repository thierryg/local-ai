"""Firewall backends (Strategy) and their factory."""

from __future__ import annotations

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UnsupportedError
from local_ai_infra.firewall.backends.base import Backend, Check, Rendered
from local_ai_infra.firewall.backends.firewalld import FirewalldBackend
from local_ai_infra.firewall.backends.iptables import IptablesBackend
from local_ai_infra.firewall.backends.nftables import NftablesBackend
from local_ai_infra.firewall.backends.ufw import UfwBackend

BACKENDS: dict[str, type[Backend]] = {
    "nftables": NftablesBackend,
    "firewalld": FirewalldBackend,
    "ufw": UfwBackend,
    "iptables": IptablesBackend,
}


def backend_for(ctx: AppContext, name: str) -> Backend:
    try:
        return BACKENDS[name](ctx)
    except KeyError:
        raise UnsupportedError(
            f"no firewall backend {name!r}", hint=f"available: {', '.join(BACKENDS)}"
        ) from None


__all__ = [
    "BACKENDS",
    "Backend",
    "Check",
    "FirewalldBackend",
    "IptablesBackend",
    "NftablesBackend",
    "Rendered",
    "UfwBackend",
    "backend_for",
]
