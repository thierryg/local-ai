"""Outgoing e-mail (SMTP): settings, templates, delivery and chat-account notifications."""

from __future__ import annotations

from local_ai_infra.notify.chat import (
    chat_link_url,
    chat_url,
    send_account_disabled,
    send_invitation,
    send_mfa_reset,
    send_password_reset,
    send_test,
)
from local_ai_infra.notify.mailer import Mailer, MailError, build_message
from local_ai_infra.notify.settings import (
    SmtpSettings,
    load_smtp_settings,
    read_smtp_password,
    save_smtp_settings,
    set_smtp_password,
    smtp_password_file,
    smtp_password_set,
    smtp_settings_file,
)
from local_ai_infra.notify.templates import RenderedMail, render

__all__ = [
    "MailError",
    "Mailer",
    "RenderedMail",
    "SmtpSettings",
    "build_message",
    "chat_link_url",
    "chat_url",
    "load_smtp_settings",
    "read_smtp_password",
    "render",
    "save_smtp_settings",
    "send_account_disabled",
    "send_invitation",
    "send_mfa_reset",
    "send_password_reset",
    "send_test",
    "set_smtp_password",
    "smtp_password_file",
    "smtp_password_set",
    "smtp_settings_file",
]
