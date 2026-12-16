"""SMTP delivery with the standard library (``smtplib``, ``ssl``, ``email.message``).

Transport security follows :class:`~local_ai_infra.notify.settings.SmtpSettings.security`:

* ``tls``: implicit TLS (``SMTP_SSL``, port 465).
* ``starttls``: plain connection upgraded with STARTTLS; a server that does not advertise
  STARTTLS is refused (no silent downgrade to clear text).
* ``none``: clear text, accepted only towards a loopback relay (validated by the settings).

Certificates are verified with the system CAs (plus ``ca_file``). Every failure becomes a
:class:`MailError` whose message never contains the password.
"""

from __future__ import annotations

import smtplib
import ssl
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any

from local_ai_infra.core.errors import ExitCode, LocalAIError
from local_ai_infra.notify.settings import (
    SmtpSettings,
    is_loopback_host,
    load_smtp_settings,
    read_smtp_password,
)
from local_ai_infra.notify.templates import RenderedMail

SmtpFactory = Callable[..., smtplib.SMTP]


class MailError(LocalAIError):
    """An e-mail could not be sent (configuration, network, TLS or server refusal)."""

    exit_code = ExitCode.NETWORK


def build_message(settings: SmtpSettings, to: str, mail: RenderedMail) -> EmailMessage:
    if any(c in to for c in "\r\n,;") or "@" not in to:
        raise MailError(f"invalid recipient address: {to[:80]!r}")
    msg = EmailMessage()
    msg["Subject"] = mail.subject
    msg["From"] = formataddr((settings.from_name, settings.from_address))
    msg["To"] = to
    if settings.reply_to:
        msg["Reply-To"] = settings.reply_to
    msg["Date"] = formatdate(localtime=False, usegmt=True)
    domain = settings.from_address.rpartition("@")[2] or "localhost"
    msg["Message-ID"] = make_msgid(domain=domain)
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(mail.text)
    msg.add_alternative(mail.html, subtype="html")
    return msg


def tls_context(settings: SmtpSettings) -> ssl.SSLContext:
    """Verifying context. ``verify_tls=False`` disables verification entirely: anyone on the
    path can then read the mail and the SMTP credentials. Lab servers only."""
    context = ssl.create_default_context(cafile=settings.ca_file or None)
    if not settings.verify_tls:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


class Mailer:
    def __init__(
        self,
        settings: SmtpSettings,
        password: str | None,
        *,
        smtp_factory: SmtpFactory | None = None,
        ssl_factory: SmtpFactory | None = None,
    ) -> None:
        self.settings = settings
        self._password = password
        self._smtp = smtp_factory or smtplib.SMTP
        self._smtp_ssl = ssl_factory or smtplib.SMTP_SSL

    def __repr__(self) -> str:  # never show the password
        return f"Mailer(host={self.settings.host!r}, security={self.settings.security!r})"

    @classmethod
    def from_paths(cls, etc: Path) -> Mailer:
        try:
            settings = load_smtp_settings(etc)
        except LocalAIError as exc:
            raise MailError(
                exc.message, hint="fix the SMTP settings (console /admin/smtp)"
            ) from exc
        if not settings.enabled:
            raise MailError(
                "SMTP is not configured/enabled",
                hint="configure it in the console (/admin/smtp)",
            )
        return cls(settings, read_smtp_password(etc) if settings.username else None)

    def _scrub(self, text: str) -> str:
        if self._password:
            text = text.replace(self._password, "***")
        return text[:300]

    def _connect(self) -> smtplib.SMTP:
        s = self.settings
        if s.security == "tls":
            return self._smtp_ssl(s.host, s.port, timeout=s.timeout, context=tls_context(s))
        if s.security == "none" and not is_loopback_host(s.host):  # defense in depth
            raise MailError("clear-text SMTP is allowed only towards a loopback relay")
        client = self._smtp(s.host, s.port, timeout=s.timeout)
        if s.security == "starttls":
            client.ehlo()
            if not client.has_extn("starttls"):
                client.close()
                raise MailError(
                    f"{s.host}:{s.port} does not offer STARTTLS; refusing to send in clear text",
                    hint="use security 'tls' (port 465) or fix the server",
                )
            client.starttls(context=tls_context(s))
            client.ehlo()
        return client

    def send(self, to: str, mail: RenderedMail) -> None:
        s = self.settings
        message = build_message(s, to, mail)
        try:
            client = self._connect()
            try:
                if s.username:
                    if not self._password:
                        raise MailError(
                            "SMTP user name set but no password stored",
                            hint="set the SMTP password in the console (/admin/smtp)",
                        )
                    client.login(s.username, self._password)
                refused: Any = client.send_message(message)
                if refused:
                    raise MailError(f"recipient refused by the server: {to}")
            finally:
                try:
                    client.quit()
                except (smtplib.SMTPException, OSError):
                    client.close()
        except MailError:
            raise
        except smtplib.SMTPAuthenticationError as exc:
            raise MailError(
                f"SMTP authentication failed for user {s.username!r} (code {exc.smtp_code})",
                hint="check the SMTP user name and password",
            ) from None
        except ssl.SSLError as exc:
            raise MailError(
                f"TLS error with {s.host}:{s.port}: {self._scrub(exc.reason or str(exc))}",
                hint="check the server certificate or ca_file",
            ) from None
        except (TimeoutError, smtplib.SMTPException, OSError) as exc:
            raise MailError(
                f"cannot send through {s.host}:{s.port}: {type(exc).__name__}: "
                f"{self._scrub(str(exc))}"
            ) from None
