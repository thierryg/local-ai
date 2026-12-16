"""SMTP notifications: settings, templates, delivery against a local fake SMTP server."""

from __future__ import annotations

import base64
import logging
import socket
import socketserver
import stat
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from email import message_from_bytes
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.notify import (
    Mailer,
    MailError,
    SmtpSettings,
    chat_link_url,
    load_smtp_settings,
    read_smtp_password,
    render,
    save_smtp_settings,
    send_test,
    set_smtp_password,
    smtp_password_file,
    smtp_password_set,
)
from local_ai_infra.notify.mailer import build_message

SMTP_PASSWORD = "smtp-Secret-Value-42"  # noqa: S105 - test value


# -- fake SMTP server -----------------------------------------------------------------------
@dataclass
class Received:
    messages: list[Message] = field(default_factory=list)
    auth: list[tuple[str, str]] = field(default_factory=list)
    transcript: list[str] = field(default_factory=list)


class _Handler(socketserver.StreamRequestHandler):
    server: _Server

    def _send(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def _read(self) -> str:
        line = self.rfile.readline().decode().rstrip("\r\n")
        self.server.received.transcript.append(line)
        return line

    def handle(self) -> None:
        self._send("220 fake ESMTP")
        mail_from = ""
        while True:
            line = self._read()
            verb = line.split(" ", 1)[0].upper()
            if not line:
                return
            if verb in ("EHLO", "HELO"):
                extensions = ["250-fake", "250-AUTH PLAIN LOGIN"]
                if self.server.starttls:
                    extensions.append("250-STARTTLS")
                extensions.append("250 8BITMIME")
                for ext in extensions:
                    self._send(ext)
            elif verb == "AUTH":
                self._auth(line)
            elif verb == "MAIL":
                mail_from = line
                self._send("250 ok")
            elif verb == "RCPT":
                self._send("250 ok")
            elif verb == "DATA":
                self._send("354 go")
                data = bytearray()
                while True:
                    chunk = self.rfile.readline()
                    if chunk in (b".\r\n", b".\n", b""):
                        break
                    data.extend(chunk[1:] if chunk.startswith(b"..") else chunk)
                self.server.received.messages.append(message_from_bytes(bytes(data)))
                self._send("250 queued")
            elif verb in {"RSET", "NOOP"}:
                self._send("250 ok")
            elif verb == "QUIT":
                self._send("221 bye")
                return
            else:
                self._send("502 unsupported")
        del mail_from

    def _auth(self, line: str) -> None:
        parts = line.split()
        if parts[1].upper() == "PLAIN":
            raw = parts[2] if len(parts) > 2 else ""
            if not raw:
                self._send("334 ")
                raw = self._read()
            _, user, password = base64.b64decode(raw).decode().split("\x00")
        else:
            self._send("334 VXNlcm5hbWU6")
            user = base64.b64decode(self._read()).decode()
            self._send("334 UGFzc3dvcmQ6")
            password = base64.b64decode(self._read()).decode()
        self.server.received.auth.append((user, password))
        if password == self.server.password:
            self._send("235 ok")
        else:
            self._send("535 authentication failed")


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, starttls: bool, password: str) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.starttls = starttls
        self.password = password
        self.received = Received()


@pytest.fixture
def smtp_server() -> Iterator[_Server]:
    server = _Server(starttls=False, password=SMTP_PASSWORD)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def settings_for(server: _Server, **overrides: Any) -> SmtpSettings:
    values: dict[str, Any] = {
        "enabled": True, "host": "127.0.0.1", "port": server.server_address[1],
        "security": "none", "from_address": "ai@example.org", "from_name": "local-ai",
        "timeout": 5.0,
    }  # fmt: skip
    values.update(overrides)
    return SmtpSettings(**values)


TEST_MAIL = render("test", host="ai.example.org")


# -- delivery ---------------------------------------------------------------------------------
def test_send_plain_to_loopback(smtp_server: _Server) -> None:
    Mailer(settings_for(smtp_server, reply_to="ops@example.org"), None).send(
        "bob@example.org", TEST_MAIL
    )
    (msg,) = smtp_server.received.messages
    assert msg["To"] == "bob@example.org"
    assert msg["From"] == "local-ai <ai@example.org>"
    assert msg["Reply-To"] == "ops@example.org"
    assert msg["Message-ID"]
    assert msg["Date"]
    assert msg.get_content_type() == "multipart/alternative"
    assert smtp_server.received.auth == []


def test_auth_used_and_password_never_leaks(
    smtp_server: _Server, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    mailer = Mailer(settings_for(smtp_server, username="relay"), SMTP_PASSWORD)
    mailer.send("bob@example.org", TEST_MAIL)
    assert smtp_server.received.auth == [("relay", SMTP_PASSWORD)]
    assert SMTP_PASSWORD not in repr(mailer)
    bad = Mailer(settings_for(smtp_server, username="relay"), "wrong-" + SMTP_PASSWORD)
    with pytest.raises(MailError) as err:
        bad.send("bob@example.org", TEST_MAIL)
    assert "authentication failed" in err.value.message
    assert SMTP_PASSWORD not in str(err.value) + (err.value.hint or "") + caplog.text


def test_username_without_password_is_reported(smtp_server: _Server) -> None:
    with pytest.raises(MailError, match="no password"):
        Mailer(settings_for(smtp_server, username="relay"), None).send("b@example.org", TEST_MAIL)


def test_starttls_required_but_not_offered(smtp_server: _Server) -> None:
    mailer = Mailer(settings_for(smtp_server, security="starttls"), None)
    with pytest.raises(MailError, match="does not offer STARTTLS"):
        mailer.send("bob@example.org", TEST_MAIL)
    assert smtp_server.received.messages == []
    assert not any(line.upper().startswith("MAIL") for line in smtp_server.received.transcript)


def test_starttls_handshake_failure_is_a_mail_error(smtp_server: _Server) -> None:
    smtp_server.starttls = True  # advertised, but the fake answers 502 to STARTTLS
    mailer = Mailer(settings_for(smtp_server, security="starttls"), None)
    with pytest.raises(MailError):
        mailer.send("bob@example.org", TEST_MAIL)
    assert smtp_server.received.messages == []


def test_connection_refused() -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    settings = SmtpSettings(enabled=True, host="127.0.0.1", port=port, security="none",
                            from_address="ai@example.org", timeout=2.0)  # fmt: skip
    with pytest.raises(MailError, match="cannot send"):
        Mailer(settings, SMTP_PASSWORD).send("bob@example.org", TEST_MAIL)


def test_invalid_recipient_is_refused() -> None:
    settings = SmtpSettings(from_address="ai@example.org")
    for bad in ("bob@example.org\r\nBcc: x@y.z", "a@b.c, d@e.f", "nobody"):
        with pytest.raises(MailError):
            build_message(settings, bad, TEST_MAIL)


def test_from_paths_requires_enabled_settings(app_ctx: AppContext) -> None:
    with pytest.raises(MailError, match="not configured"):
        Mailer.from_paths(app_ctx.paths.etc)


def test_send_test_through_the_context(app_ctx: AppContext, smtp_server: _Server) -> None:
    with app_ctx.transaction("t") as tx:
        save_smtp_settings(tx, app_ctx.paths.etc, settings_for(smtp_server))
    send_test(app_ctx, "ops@example.org")
    (msg,) = smtp_server.received.messages
    assert msg["Subject"] == "local-ai test e-mail"


# -- settings -------------------------------------------------------------------------------
def test_settings_validation() -> None:
    with pytest.raises(ValueError, match="loopback"):
        SmtpSettings(host="smtp.example.org", security="none")
    SmtpSettings(host="localhost", security="none")
    SmtpSettings(host="::1", security="none")
    with pytest.raises(ValueError, match="host and from_address"):
        SmtpSettings(enabled=True, from_address="ai@example.org")
    with pytest.raises(ValueError, match="single e-mail address"):
        SmtpSettings(from_address="a@b.org, c@d.org")
    with pytest.raises(ValueError, match="single e-mail address"):
        SmtpSettings(from_address="a@b.org\r\nBcc: e@f.org")
    with pytest.raises(ValueError, match="no spaces"):
        SmtpSettings(host="smtp example.org")
    with pytest.raises(ValueError, match="greater than or equal"):
        SmtpSettings(port=0)


def test_yaml_round_trip_and_password_file(app_ctx: AppContext) -> None:
    etc = app_ctx.paths.etc
    assert load_smtp_settings(etc) == SmtpSettings()
    wanted = SmtpSettings(enabled=True, host="smtp.example.org", port=465, security="tls",
                          username="relay", from_address="ai@example.org",
                          ca_file="/etc/ssl/private-ca.pem")  # fmt: skip
    with app_ctx.transaction("t") as tx:
        save_smtp_settings(tx, etc, wanted)
        set_smtp_password(tx, etc, SMTP_PASSWORD)
    assert load_smtp_settings(etc) == wanted
    assert SMTP_PASSWORD not in (etc / "smtp.yaml").read_text()
    path = smtp_password_file(etc)
    assert path == etc / "secrets" / "smtp.password"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert smtp_password_set(etc)
    assert read_smtp_password(etc) == SMTP_PASSWORD
    with app_ctx.transaction("t") as tx:
        set_smtp_password(tx, etc, None)
    assert not smtp_password_set(etc)
    assert read_smtp_password(etc) is None


def test_password_rules(app_ctx: AppContext) -> None:
    for bad in ("", "a\nb", "x" * 2000, "nul\x00"):
        with pytest.raises(UsageError), app_ctx.transaction("t") as tx:
            set_smtp_password(tx, app_ctx.paths.etc, bad)


def test_invalid_yaml_is_a_config_error(app_ctx: AppContext) -> None:
    path: Path = app_ctx.paths.etc / "smtp.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("smtp:\n  security: none\n  host: smtp.example.org\n")
    with pytest.raises(ConfigError, match="loopback"):
        load_smtp_settings(app_ctx.paths.etc)
    path.write_text("smtp: [1, 2]\n")
    with pytest.raises(ConfigError):
        load_smtp_settings(app_ctx.paths.etc)


# -- templates ------------------------------------------------------------------------------
def test_templates_escape_html_and_carry_no_password() -> None:
    mail = render("invitation", name="<script>alert(1)</script>", username="alice",
                  url="https://ai.example.org/", hours=48,
                  link_url="https://ai.example.org/_auth/link/abc\"><b>")  # fmt: skip
    assert "<script>" not in mail.html
    assert "&lt;script&gt;" in mail.html
    assert '"><b>' not in mail.html
    assert "<script>alert(1)</script>" in mail.text  # plain text is not HTML
    assert "password:" not in mail.text.lower()
    assert "48 hours" in mail.text


@pytest.mark.parametrize("kind", ["invitation", "password-reset", "account-disabled",
                                  "mfa-reset", "test"])  # fmt: skip
@pytest.mark.parametrize("lang", ["en", "fr"])
def test_every_template_renders(kind: str, lang: str) -> None:
    values = {"name": "Alice", "username": "alice", "url": "https://h/", "hours": 2,
              "link_url": "https://h/_auth/link/s", "host": "h"}  # fmt: skip
    mail = render(kind, lang=lang, **values)
    assert mail.subject
    assert mail.text
    assert mail.html.startswith("<!DOCTYPE html>")
    assert "$" not in mail.text


def test_template_errors() -> None:
    with pytest.raises(UsageError):
        render("nope")
    with pytest.raises(UsageError, match="needs"):
        render("invitation", name="x")


def test_chat_link_url(app_ctx: AppContext) -> None:
    url = chat_link_url(app_ctx, "SeCrEt")
    assert url == "https://localhost/_auth/link/SeCrEt"
