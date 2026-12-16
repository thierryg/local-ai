"""Contract between the installer, the console and the three chat front ends.

A front end is selected by ``chat.frontend`` and looked up with :func:`get_frontend`.
Every implementation follows the same rules (``docs/architecture/web-chat.md``):

* It listens on loopback only (``chat.bind``); Caddy publishes ``chat.public_port``.
* It never owns accounts: users come from :class:`~local_ai_infra.webchat.users.ChatUserStore`
  and the login is done by ``local-ai-chat.service`` (forward-auth for third-party UIs).
* It reaches models only through the API front (``api_front.internal_port``) with the
  chat-gateway token, never a runtime directly (D-02).
* Every host change goes through the transaction it receives (rollback on failure).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webchat.users import ChatUser

CHAT_UNIT = "local-ai-chat.service"
"""Login, sessions, forward-auth check and (``builtin``) the chat UI."""
GATEWAY_CLIENT = "chat-gateway"
"""Client name of the API token the chat front ends use (scope ``chat-gateway``)."""
GATEWAY_SCOPE = "chat-gateway"
USER_HEADER = "X-Local-AI-User"
"""Identity header: set by Caddy from the forward-auth answer (client copies stripped) and
sent by the chat service to the API front together with the gateway token."""
EMAIL_HEADER = "X-Local-AI-Email"
NAME_HEADER = "X-Local-AI-Name"


@dataclass(frozen=True)
class PlannedChatStep:
    """One line of the installer plan (shown before anything changes)."""

    description: str
    detail: str = ""


@dataclass(frozen=True)
class ChatCheck:
    """Result of a post-install check (``verify``) or a ``doctor`` probe."""

    name: str
    ok: bool
    detail: str = ""
    warning: bool = False
    """``True``: reported as WARN, does not fail the installation."""


@dataclass
class ChatPlan:
    frontend: str
    steps: list[PlannedChatStep] = field(default_factory=list)
    units: list[str] = field(default_factory=list)
    """systemd units this front end installs (besides :data:`CHAT_UNIT`)."""
    images: list[str] = field(default_factory=list)
    """Container images, ``name@sha256:...`` (empty for ``builtin``)."""
    data_dirs: list[str] = field(default_factory=list)
    """Persistent data (backed up by ``local-ai backup``, kept by ``uninstall --keep-data``)."""


class ChatFrontend(Protocol):
    name: str
    title: str

    def plan(self, ctx: AppContext) -> ChatPlan:
        """Read-only: what :meth:`install` will do. Raises ``LocalAIError`` when impossible
        (for example no container engine for a third-party front end)."""

    def install(self, ctx: AppContext, tx: Transaction, plan: ChatPlan) -> None:
        """Install or update the front end (idempotent), units enabled and started."""

    def verify(self, ctx: AppContext, plan: ChatPlan) -> list[ChatCheck]:
        """Post-install checks: health on loopback, login gate, model list via the gateway."""

    def uninstall(self, ctx: AppContext, tx: Transaction, *, keep_data: bool) -> None:
        """Stop and remove units and images; keep data dirs when ``keep_data``."""

    def sync_user(self, ctx: AppContext, username: str, user: ChatUser | None) -> None:
        """Best-effort mirror of an account change (``user is None``: deleted). Front ends
        that key users by the trusted header only may do nothing, or disable sessions."""
