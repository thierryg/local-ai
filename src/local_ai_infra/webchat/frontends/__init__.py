"""Chat front ends: ``builtin``, ``openwebui``, ``librechat`` (see :mod:`.base`)."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from local_ai_infra.core.errors import UsageError
from local_ai_infra.settings.chat import CHAT_FRONTENDS

if TYPE_CHECKING:
    from local_ai_infra.webchat.frontends.base import ChatFrontend

_MODULES = {
    "builtin": "local_ai_infra.webchat.frontends.builtin",
    "openwebui": "local_ai_infra.webchat.frontends.openwebui",
    "librechat": "local_ai_infra.webchat.frontends.librechat",
}


def get_frontend(name: str) -> ChatFrontend:
    """The front end named ``name``; each module exposes ``FRONTEND``."""
    if name not in CHAT_FRONTENDS:
        raise UsageError(
            f"unknown chat front end: {name!r}", hint=f"one of {', '.join(CHAT_FRONTENDS)}"
        )
    frontend: ChatFrontend = import_module(_MODULES[name]).FRONTEND
    return frontend


__all__ = ["get_frontend"]
