"""Jinja2 and HTTP integration of the catalogs (both web UIs).

* :func:`install` adds ``_``/``gettext``/``ngettext`` (and the date and number helpers) to a
  Jinja2 environment. With autoescape (every ``.html`` template), the text of a **catalog
  key** is trusted markup (catalogs are part of the code, like templates) while every
  parameter is escaped; a string that is not a catalog key (a value passed by mistake) is
  escaped as a whole. No ``|safe`` is ever needed for a translated string.
* :func:`resolve` applies the resolution order (user preference, ``lang`` cookie,
  ``Accept-Language``, default setting); the apps call it from a middleware and keep the
  result in a context variable for the whole request (templates, flash messages, errors).
* :func:`js_catalog`: strings of the static scripts (``t("...")`` calls) are handed to the
  page as a JSON data block (``<script type="application/json">``, not executed: CSP-safe).
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import re
import time
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from jinja2 import Environment, pass_eval_context
from jinja2.nodes import EvalContext
from markupsafe import Markup, escape

from local_ai_infra.i18n import catalog
from local_ai_infra.i18n.catalog import (
    format_datetime,
    get_language,
    get_time_display,
    iso_utc,
    ntranslate,
    resolve_language,
    translate,
)
from local_ai_infra.i18n.languages import LANGUAGES

COOKIE = "lang"
"""Language of anonymous pages (login, invitation link, public guide)."""
COOKIE_MAX_AGE = 365 * 86400
JS_CALL_RE = re.compile(r"""\bt\(\s*"((?:[^"\\\n]|\\.)*)"\s*[,)]""")


# -- Jinja2 ----------------------------------------------------------------------------------
def _markup(msgid: str, text: str, params: dict[str, Any]) -> Markup:
    # A key with inline tags is trusted markup (catalog text, like a template); any other
    # text is escaped (``Date & time`` -> ``Date &amp; time``). Parameters are always escaped.
    trusted = "<" in msgid and catalog.is_known(msgid)
    base = Markup(text) if trusted else escape(text)  # noqa: S704 - catalog text only
    return base % params if params else base


@pass_eval_context
def _gettext(eval_ctx: EvalContext, msgid: str, /, **params: Any) -> str:
    text = translate(str(msgid))
    if eval_ctx.autoescape:
        return _markup(str(msgid), text, params)
    return text % params if params else text


@pass_eval_context
def _ngettext(eval_ctx: EvalContext, singular: str, plural: str, n: int, /, **params: Any) -> str:
    params.setdefault("num", n)
    text = ntranslate(singular, plural, n)
    if eval_ctx.autoescape:
        return _markup(singular, text, params)
    return text % params


def time_tag(value: Any, date_only: bool = False) -> Markup:
    """``<time datetime="<UTC ISO>" title="<UTC>">`` with the value in the display time zone
    (``data-local``: the browser rewrites it when ``time.display`` is ``browser``)."""
    iso = iso_utc(value)
    text = format_datetime(value, date_only=date_only)
    if not iso:
        return escape(text)
    local = Markup(" data-local") if get_time_display() == "browser" else Markup("")
    title = iso.replace("T", " ").replace("Z", " UTC")
    return Markup('<time datetime="%s" title="%s"%s>%s</time>') % (iso, title, local, text)


RETURN_PARAMS = ("next", "q", "local", "job", "section", "tab")
"""Query parameters kept in the language selector's ``next`` (never a code or a token)."""


def return_path(request: Any) -> str:
    """Where the language selector returns: the current page (GET only) with its harmless
    query parameters; ``""`` (the home page) after a POST. Validated again on submit."""
    if request is None or getattr(request, "method", "GET") != "GET":
        return ""
    kept = [(k, v) for k, v in request.query_params.multi_items() if k in RETURN_PARAMS]
    return str(request.url.path) + ("?" + urlencode(kept) if kept else "")


def language_choices() -> list[tuple[str, str]]:
    return [(lang.code, lang.name) for lang in LANGUAGES]


def install(env: Environment, js_files: Iterable[Path] = ()) -> None:
    """Add the translation callables and helpers to ``env``."""
    keys = js_keys(tuple(js_files))
    env.globals.update(
        _=_gettext,
        gettext=_gettext,
        ngettext=_ngettext,
        current_language=get_language,
        language_choices=language_choices,
        return_path=return_path,
        time_display=get_time_display,
        js_catalog=lambda: js_catalog(keys),
        time_tag=time_tag,
    )
    env.filters["dt"] = format_datetime
    env.filters["date"] = lambda v: format_datetime(v, date_only=True)
    env.filters["iso"] = iso_utc
    env.filters["time_tag"] = time_tag


# -- scripts -------------------------------------------------------------------------------------
def scan_js(text: str) -> list[str]:
    """Message keys of a script: the first string argument of every ``t("...")`` call."""
    return [json.loads(f'"{raw}"') for raw in JS_CALL_RE.findall(text)]


@lru_cache(maxsize=8)
def js_keys(paths: tuple[Path, ...]) -> tuple[str, ...]:
    keys: list[str] = []
    for path in paths:
        for key in scan_js(path.read_text(encoding="utf-8")):
            if key not in keys:
                keys.append(key)
    return tuple(keys)


def js_catalog(keys: Iterable[str]) -> dict[str, str]:
    """Translations of the script messages in the current language (empty in English)."""
    out: dict[str, str] = {}
    for key in keys:
        text = translate(key)
        if text != key:
            out[key] = text
    return out


# -- HTTP ------------------------------------------------------------------------------------------
def resolve(preference: str | None, cookies: dict[str, str], accept: str | None,
            default: str) -> str:  # fmt: skip
    return resolve_language(preference, cookies.get(COOKIE), accept, default)


def set_cookie(response: Any, code: str, *, secure: bool) -> None:
    """``lang`` cookie: ``Path=/``, ``SameSite=Lax``, ``Secure`` (except plain-HTTP dev mode).
    Not ``HttpOnly`` (nothing sensitive: a language code, validated on every read)."""
    response.set_cookie(COOKIE, code, max_age=COOKIE_MAX_AGE, path="/", secure=secure,
                        httponly=False, samesite="lax")  # fmt: skip


def same_origin(headers: Any) -> bool:
    """``False`` when the browser says the request comes from another site."""
    site = headers.get("sec-fetch-site")
    if site is not None and site not in ("same-origin", "none"):
        return False
    origin = headers.get("origin")
    if origin and origin != "null":
        host = headers.get("host", "")
        return bool(re.match(r"^https?://", origin)) and origin.split("://", 1)[1] == host
    return True


# -- display time zone ---------------------------------------------------------------------------
class TimeDisplay:
    """Display time zone and mode (``server``/``browser``) of the UIs, cached 30 s.

    Source: :func:`local_ai_infra.timesync.display_timezone` and ``time.display``
    (``server`` by default); UTC when the module or the setting is not available."""

    ttl = 30.0

    def __init__(self, ctx: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.ctx = ctx
        self.clock = clock
        self._value: tuple[dt.tzinfo, str] | None = None
        self._at = 0.0

    def get(self) -> tuple[dt.tzinfo, str]:
        now = self.clock()
        if self._value is None or now - self._at > self.ttl:
            self._value = self.load(self.ctx)
            self._at = now
        return self._value

    @staticmethod
    def load(ctx: Any) -> tuple[dt.tzinfo, str]:
        tz: dt.tzinfo = dt.UTC
        mode = "server"
        try:
            module = importlib.import_module("local_ai_infra.timesync")
            display_timezone = getattr(module, "display_timezone", None)
            if display_timezone is not None:
                found = display_timezone(ctx)
                tz = found if isinstance(found, dt.tzinfo) else dt.UTC
            settings = getattr(getattr(ctx, "settings", None), "time", None)
            mode = str(getattr(settings, "display", "server") or "server")
        except Exception:  # noqa: BLE001, S110 - display only: fall back to UTC
            pass
        return tz, mode if mode in ("server", "browser") else "server"
