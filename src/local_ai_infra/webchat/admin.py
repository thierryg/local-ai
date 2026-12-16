"""Chat-user administration shared by the console (``/admin/chat-users``) and the CLI
(``local-ai chat users``): password generation, model-list parsing, deletion with token
revocation, and the best-effort push of a change to the active front end (decision C-8).
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.webadmin import security
from local_ai_infra.webchat.personal_tokens import revoke_all_for_user
from local_ai_infra.webchat.users import ChatUser, ChatUserStore

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.paths import Paths
    from local_ai_infra.core.transaction import Transaction

_SPLIT = re.compile(r"[\s,]+")


def generate_password(username: str = "") -> str:
    """A random temporary password that satisfies the policy (shown once, never stored)."""
    while True:
        candidate = secrets.token_urlsafe(15)  # 20 characters, ~120 bits
        if not security.check_password_policy(username, candidate):
            return candidate


def parse_models(text: str | None, *, all_models: bool = False) -> list[str] | None:
    """``"a, b*  c"`` -> ``["a", "b*", "c"]``; ``all_models`` or an empty text -> ``None``
    (every served model). Patterns are validated by :class:`ChatUserStore`."""
    if all_models:
        return None
    items = [item for item in _SPLIT.split(text or "") if item]
    return items or None


def default_models(ctx: AppContext) -> list[str] | None:
    """``chat.default_models`` as the allowed models of a new user (empty = all)."""
    models = list(ctx.settings.chat.default_models)
    return models or None


def delete_user(tx: Transaction, paths: Paths, username: str, actor: str) -> tuple[ChatUser, int]:
    """Delete the account and revoke its personal tokens in the same transaction."""
    user = ChatUserStore(paths).delete(tx, username)
    revoked = revoke_all_for_user(tx, paths, username, actor)
    return user, revoked


@dataclass(frozen=True)
class SyncResult:
    status: str
    """``skipped`` (chat not enabled), ``ok`` or ``error``."""
    frontend: str
    detail: str = ""


def sync_user(ctx: AppContext, username: str, user: ChatUser | None) -> SyncResult:
    """Push an account change to the active front end, best effort.

    Never raises: the account store is the source of truth and both forward-auth and the
    API front re-read it, so a failed push never leaves access open (C-8). Callers audit
    ``error`` results."""
    try:
        chat = ctx.settings.chat
    except LocalAIError as exc:
        return SyncResult("error", "?", f"settings unreadable: {exc.message}")
    if not chat.enabled:
        return SyncResult("skipped", chat.frontend, "the web chat is not installed")
    try:
        from local_ai_infra.webchat.frontends import get_frontend  # noqa: PLC0415

        get_frontend(chat.frontend).sync_user(ctx, username, user)
    except ImportError as exc:
        return SyncResult("error", chat.frontend, f"front end not available: {exc}")
    except LocalAIError as exc:
        return SyncResult("error", chat.frontend, exc.message)
    except (OSError, AttributeError) as exc:
        return SyncResult("error", chat.frontend, f"{type(exc).__name__}: {exc}")
    return SyncResult("ok", chat.frontend)


__all__ = [
    "SyncResult",
    "default_models",
    "delete_user",
    "generate_password",
    "parse_models",
    "sync_user",
]
