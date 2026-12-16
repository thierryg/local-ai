"""E-mails about chat accounts: invitation, password reset, account disabled, 2FA reset.

The console and the CLI call these after the account change succeeded; a
:class:`~local_ai_infra.notify.mailer.MailError` is reported to the admin and audited by the
caller (never swallowed here). No mail ever contains a password or a token: invitations and
resets carry a one-time link (``/_auth/link/<secret>``) that expires after
``chat.link_ttl_hours``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.notify.mailer import Mailer
from local_ai_infra.notify.templates import render

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.web import WebSettings
    from local_ai_infra.webchat.users import ChatUser


def web_settings(ctx: AppContext) -> WebSettings:
    from local_ai_infra.settings.web import load_web_settings  # noqa: PLC0415

    try:
        return load_web_settings(ctx.paths.etc, ctx.settings.web.model_dump())
    except (ConfigError, OSError):
        return ctx.settings.web


def _host(ctx: AppContext) -> str:
    return web_settings(ctx).server_names()[0]


def chat_url(ctx: AppContext) -> str:
    return ctx.settings.chat.public_url(_host(ctx))


def chat_link_url(ctx: AppContext, secret: str) -> str:
    return chat_url(ctx) + "_auth/link/" + secret


def _send(ctx: AppContext, to: str, kind: str, **values: Any) -> None:
    Mailer.from_paths(ctx.paths.etc).send(to, render(kind, **values))


def user_language(ctx: AppContext, user: ChatUser) -> str:
    """Language of the e-mails to a chat user: theirs, else ``chat.default_language``."""
    return user.language or ctx.settings.chat.default_language


def admin_language(ctx: AppContext) -> str:
    """Language of console e-mails without a known recipient: ``web.default_language``."""
    return web_settings(ctx).default_language


def send_invitation(ctx: AppContext, user: ChatUser, secret: str) -> None:
    _send(ctx, user.email, "invitation", lang=user_language(ctx, user),
          name=user.display_name, username=user.username,
          url=chat_url(ctx), link_url=chat_link_url(ctx, secret),
          hours=ctx.settings.chat.link_ttl_hours)  # fmt: skip


def send_password_reset(ctx: AppContext, user: ChatUser, secret: str) -> None:
    _send(ctx, user.email, "password-reset", lang=user_language(ctx, user),
          name=user.display_name, username=user.username,
          link_url=chat_link_url(ctx, secret), hours=ctx.settings.chat.link_ttl_hours)  # fmt: skip


def send_account_disabled(ctx: AppContext, user: ChatUser) -> None:
    _send(ctx, user.email, "account-disabled", lang=user_language(ctx, user),
          name=user.display_name, username=user.username)  # fmt: skip


def send_mfa_reset(ctx: AppContext, user: ChatUser) -> None:
    _send(ctx, user.email, "mfa-reset", lang=user_language(ctx, user),
          name=user.display_name, username=user.username,
          url=chat_url(ctx))  # fmt: skip


def send_test(ctx: AppContext, to: str, *, lang: str | None = None) -> None:
    """Test e-mail in ``lang`` (the acting admin's language), else ``web.default_language``."""
    _send(ctx, to, "test", lang=lang or admin_language(ctx), host=_host(ctx))
