"""``builtin``: the chat UI served by ``local-ai-chat.service`` itself.

Nothing to install besides what :mod:`local_ai_infra.webchat.deploy` does for every front end
(unit, session key, gateway token, Caddy site, data directory): no container, no image, no
second process. Accounts are read from ``users.json`` on every request, so
:meth:`BuiltinFrontend.sync_user` has nothing to mirror: a disabled or deleted user is
refused at the next request and the password stamp ends sessions after a reset.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from local_ai_infra.webchat.frontends.base import ChatCheck, ChatPlan, PlannedChatStep

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webchat.users import ChatUser


class BuiltinFrontend:
    name = "builtin"
    title = "Built-in chat (local-ai-chat.service)"

    def plan(self, ctx: AppContext) -> ChatPlan:
        data = ctx.paths.state / "chat"
        return ChatPlan(
            frontend=self.name,
            steps=[
                PlannedChatStep(
                    "built-in chat UI",
                    "served by local-ai-chat.service; history in "
                    f"{data / 'history.db'} (chat.history, chat.history_retention_days)",
                )
            ],
            data_dirs=[str(data)],
        )

    def install(self, ctx: AppContext, tx: Transaction, plan: ChatPlan) -> None:
        ctx.console.verbose("built-in chat: nothing to install besides local-ai-chat.service")

    def verify(self, ctx: AppContext, plan: ChatPlan) -> list[ChatCheck]:
        from local_ai_infra.webchat.deploy import probe_local  # noqa: PLC0415 - no cycle

        chat = ctx.settings.chat
        status, location = probe_local(chat, "/", accept_html=True)
        ok = status in (302, 303) and "/_auth/login" in location
        return [
            ChatCheck(
                "built-in UI requires a login",
                ok,
                f"GET / -> {status} {location}".strip() if status else "no answer on loopback",
            )
        ]

    def uninstall(self, ctx: AppContext, tx: Transaction, *, keep_data: bool) -> None:
        ctx.console.verbose("built-in chat: nothing to uninstall besides local-ai-chat.service")

    def sync_user(self, ctx: AppContext, username: str, user: ChatUser | None) -> None:
        """Nothing to mirror: the chat service re-reads the account on every request."""


FRONTEND = BuiltinFrontend()
