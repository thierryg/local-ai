"""Color theme of both web UIs (admin console and chat): ``system``, ``light`` or ``dark``.

Resolution order: the account preference (signed in), the ``theme`` cookie (anonymous pages:
login, invitation link, public guide), then ``system``. The result is rendered server-side as
``<html data-theme="light|dark">`` (no attribute for ``system``: Pico.css and the theme
stylesheet follow ``prefers-color-scheme``), so the first paint already has the right colors
and no script is needed. See ``docs/administration/web-console.md``.
"""

from __future__ import annotations

import contextvars
from typing import Any

from jinja2 import Environment

from local_ai_infra.i18n import N_

SYSTEM = "system"
THEMES = (SYSTEM, "light", "dark")
CHOICES = ((SYSTEM, N_("System")), ("light", N_("Light")), ("dark", N_("Dark")))
"""Value and (translated where shown) label of each choice, in the switcher order."""
COOKIE = "theme"
COOKIE_MAX_AGE = 365 * 86400

_current: contextvars.ContextVar[str] = contextvars.ContextVar("lai_theme", default=SYSTEM)


def check(value: Any) -> str | None:
    """``value`` when it is a known theme (``system`` included), else ``None``."""
    return value if isinstance(value, str) and value in THEMES else None


def stored(value: Any) -> str | None:
    """A theme as stored in an account: ``None`` for ``system``, unset or unknown."""
    theme = check(value)
    return None if theme in (None, SYSTEM) else theme


def resolve(preference: str | None, cookies: dict[str, str]) -> str:
    """Account preference, then the ``theme`` cookie, then ``system``."""
    return stored(preference) or stored(cookies.get(COOKIE)) or SYSTEM


def get() -> str:
    return _current.get()


def set_theme(theme: str) -> contextvars.Token[str]:
    return _current.set(check(theme) or SYSTEM)


def reset(token: contextvars.Token[str]) -> None:
    _current.reset(token)


def html_attribute() -> str:
    """``data-theme`` value of ``<html>``, ``""`` (no attribute) for ``system``."""
    theme = get()
    return "" if theme == SYSTEM else theme


def set_cookie(response: Any, theme: str, *, secure: bool) -> None:
    """``theme`` cookie: ``Path=/``, ``SameSite=Lax``, ``Secure`` (except plain-HTTP dev mode),
    one year; removed for ``system`` (the default). Not ``HttpOnly``: nothing sensitive, a
    word validated on every read."""
    if stored(theme) is None:
        response.delete_cookie(COOKIE, path="/", secure=secure, samesite="lax")
        return
    response.set_cookie(COOKIE, theme, max_age=COOKIE_MAX_AGE, path="/", secure=secure,
                        httponly=False, samesite="lax")  # fmt: skip


def install(env: Environment) -> None:
    """Template globals: ``current_theme()``, ``theme_attribute()``, ``theme_choices()``."""
    env.globals.update(
        current_theme=get, theme_attribute=html_attribute, theme_choices=lambda: CHOICES
    )
