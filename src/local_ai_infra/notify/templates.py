"""E-mail templates (plain text + HTML) in every UI language (catalogs of
:mod:`local_ai_infra.i18n`: the recipient's language, else the default setting).

Rules: a mail never contains a password or a token; links are one-time and expire; every
value is HTML-escaped in the HTML part (names are user-controlled).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from typing import Any

from local_ai_infra.core.errors import UsageError
from local_ai_infra.i18n import AVAILABLE_LANGUAGES, N_, get_language, gettext, use_language

KINDS = ("invitation", "password-reset", "account-disabled", "mfa-reset", "test")
LANGS = AVAILABLE_LANGUAGES


@dataclass(frozen=True)
class RenderedMail:
    subject: str
    text: str
    html: str


# (subject, paragraphs) of each kind, English keys of the catalogs (``i18n/locales``); a
# paragraph equal to LINK is the one-time link (an anchor in HTML).
LINK = "%(link)s"
_TEXTS: dict[str, tuple[str, list[str]]] = {
    "invitation": (N_("Your local-ai chat account"), [
        N_("Hello %(name)s,"),
        N_("An account was created for you on the local-ai chat (%(url)s). "
           "Your user name is: %(username)s"),
        N_("Choose your password with this link (valid %(hours)s hours, usable once):"),
        LINK,
        N_("If you did not expect this message, ignore it: nothing happens without the link."),
    ]),
    "password-reset": (N_("Reset your local-ai chat password"), [
        N_("Hello %(name)s,"),
        N_("An administrator started a password reset for the account %(username)s."),
        N_("Choose a new password with this link (valid %(hours)s hours, usable once):"),
        LINK,
        N_("If you did not ask for it, contact your administrator."),
    ]),
    "account-disabled": (N_("Your local-ai chat account was disabled"), [
        N_("Hello %(name)s,"),
        N_("The account %(username)s was disabled by an administrator. Its sessions and "
           "personal API tokens no longer work."),
        N_("Contact your administrator if you think this is a mistake."),
    ]),
    "mfa-reset": (N_("Your two-factor authentication was reset"), [
        N_("Hello %(name)s,"),
        N_("An administrator reset the two-factor authentication of the account %(username)s "
           "(for example after a lost device)."),
        N_("At your next sign-in on %(url)s you may have to enroll an authenticator again."),
        N_("If you did not ask for it, contact your administrator at once."),
    ]),
    "test": (N_("local-ai test e-mail"), [
        N_("This is a test message sent by the local-ai console of %(host)s."),
        N_("If you read it, the SMTP settings work."),
    ]),
}  # fmt: skip

_REQUIRED = {
    "invitation": ("name", "username", "url", "link_url", "hours"),
    "password-reset": ("name", "username", "link_url", "hours"),
    "account-disabled": ("name", "username"),
    "mfa-reset": ("name", "username", "url"),
    "test": ("host",),
}


def _clean(value: Any) -> str:
    """One line, no control characters (values also end up in headers' neighborhood)."""
    return "".join(c for c in str(value) if c >= " " and c != "\x7f")[:512]


def render(kind: str, *, lang: str | None = None, **values: Any) -> RenderedMail:
    """The e-mail ``kind`` in ``lang`` (a registered language; English when unknown)."""
    if kind not in KINDS:
        raise UsageError(f"unknown e-mail template: {kind!r}")
    missing = [k for k in _REQUIRED[kind] if k not in values]
    if missing:
        raise UsageError(f"e-mail template {kind!r} needs: {', '.join(missing)}")
    plain = {k: _clean(v) for k, v in values.items()}
    link = plain.get("link_url", "")
    subject_key, paragraphs = _TEXTS[kind]
    escaped = {k: escape(v, quote=True) for k, v in plain.items()}
    anchor = f'<a href="{escape(link, quote=True)}">{escape(link)}</a>' if link else ""
    with use_language(lang):
        texts = [LINK if p == LINK else gettext(p) for p in paragraphs]
        subject = gettext(subject_key, **plain)
        html_lang = get_language()
    text_lines = [link if p == LINK else _fill(p, plain) for p in texts]
    html_lines = [
        f"<p>{anchor if p == LINK else _fill(escape(p, quote=False), escaped)}</p>" for p in texts
    ]
    html = (
        f'<!DOCTYPE html><html lang="{html_lang}"><head><meta charset="utf-8"></head>'
        '<body style="font-family: sans-serif">' + "".join(html_lines) + "</body></html>"
    )
    return RenderedMail(subject=subject, text="\n\n".join(text_lines) + "\n", html=html)


def _fill(template: str, values: dict[str, str]) -> str:
    """``%(name)s`` substitution that leaves unknown placeholders as they are."""
    return re.sub(r"%\((\w+)\)s", lambda m: values.get(m.group(1), m.group(0)), template)
