"""Message catalogs, the language of the current request and locale-aware formatting.

Keys are the English source strings (gettext style). A catalog is the directory
``locales/<code>/`` of JSON files (one per UI area, merged): ``{"<English>": "<text>"}``, or
``{"<English singular>": ["<form 0>", "<form 1>", ...]}`` for a plural message (as many forms
as :attr:`~local_ai_infra.i18n.languages.Language.nplurals`). Keys starting with ``@`` are
metadata (``"@meta": {"language": ..., "review_status": ...}``). English needs no catalog.

Parameters use ``%(name)s`` placeholders, filled only when parameters are given (a message
without parameters may contain a literal ``%``). The current language and display time zone
are context variables set per request by the web middleware (and by :func:`use_language`
for e-mails), so view code calls :func:`gettext` without passing the request around.

Only the standard library is imported here (the CLI and the installer import the package).
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import json
import re
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from local_ai_infra.i18n.languages import (
    AVAILABLE_LANGUAGES,
    BY_CODE,
    DEFAULT_LANGUAGE,
    SOURCE_LANGUAGE,
    language,
    match_tag,
)

LOCALES_DIR = Path(__file__).resolve().parent / "locales"
PLACEHOLDER_RE = re.compile(r"%\((\w+)\)[sdif]|%%")

Entry = str | list[str]

_language: contextvars.ContextVar[str] = contextvars.ContextVar(
    "lai_language", default=DEFAULT_LANGUAGE
)
_timezone: contextvars.ContextVar[dt.tzinfo] = contextvars.ContextVar(
    "lai_timezone", default=dt.UTC
)
_time_display: contextvars.ContextVar[str] = contextvars.ContextVar(
    "lai_time_display", default="server"
)

MISSES: set[str] | None = None
"""Test hook: when a set, every message looked up but absent from the current language's
catalog (or, in English, from every catalog) is added to it."""


# -- catalogs ----------------------------------------------------------------------------
def catalog_files(code: str) -> list[Path]:
    directory = LOCALES_DIR / code
    return sorted(directory.glob("*.json")) if directory.is_dir() else []


@lru_cache(maxsize=len(AVAILABLE_LANGUAGES) + 1)
def catalog(code: str) -> dict[str, Entry]:
    """Merged catalog of ``code`` (first file wins on a duplicate; a test forbids conflicts)."""
    merged: dict[str, Entry] = {}
    for path in catalog_files(code):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):  # pragma: no cover - guarded by the catalog tests
            raise TypeError(f"{path}: a catalog is a JSON object")
        for key, value in data.items():
            if not key.startswith("@"):
                merged.setdefault(key, value)
    return merged


@lru_cache(maxsize=1)
def known_keys() -> frozenset[str]:
    """Every message key of every catalog (the trusted source strings)."""
    keys: set[str] = set()
    for code in AVAILABLE_LANGUAGES:
        if code != SOURCE_LANGUAGE:
            keys.update(catalog(code))
    return frozenset(keys)


def is_known(msgid: str) -> bool:
    return msgid in known_keys()


# -- current language ----------------------------------------------------------------------
def get_language() -> str:
    return _language.get()


def set_language(code: str) -> contextvars.Token[str]:
    return _language.set(code if code in BY_CODE else DEFAULT_LANGUAGE)


def reset_language(token: contextvars.Token[str]) -> None:
    _language.reset(token)


@contextlib.contextmanager
def use_language(code: str | None) -> Iterator[str]:
    """Render something (an e-mail) in ``code`` (the default language when unknown)."""
    token = set_language(code or DEFAULT_LANGUAGE)
    try:
        yield get_language()
    finally:
        _language.reset(token)


def get_timezone() -> dt.tzinfo:
    return _timezone.get()


def get_time_display() -> str:
    """``server`` (render in the display time zone) or ``browser`` (the browser converts)."""
    return _time_display.get()


@contextlib.contextmanager
def use_time(tz: dt.tzinfo, display: str = "server") -> Iterator[None]:
    t1, t2 = _timezone.set(tz), _time_display.set(display)
    try:
        yield
    finally:
        _timezone.reset(t1)
        _time_display.reset(t2)


def set_time(tz: dt.tzinfo, display: str) -> tuple[contextvars.Token[Any], contextvars.Token[Any]]:
    return _timezone.set(tz), _time_display.set(display)


def reset_time(tokens: tuple[contextvars.Token[Any], contextvars.Token[Any]]) -> None:
    _timezone.reset(tokens[0])
    _time_display.reset(tokens[1])


# -- lookup ----------------------------------------------------------------------------------
def _record_miss(msgid: str) -> None:
    if MISSES is not None:
        MISSES.add(msgid)


def lookup(msgid: str, *, record: bool = True) -> Entry | None:
    """Catalog entry of ``msgid`` in the current language (``None`` in English)."""
    code = get_language()
    if code == SOURCE_LANGUAGE:
        if record and msgid not in known_keys():
            _record_miss(msgid)
        return None
    entry = catalog(code).get(msgid)
    if entry is None and record:
        _record_miss(msgid)
    return entry


def translate(msgid: str, *, record: bool = True) -> str:
    """The text of ``msgid`` in the current language, without parameter substitution."""
    entry = lookup(msgid, record=record)
    if isinstance(entry, str) and entry:
        return entry
    if isinstance(entry, list) and entry:
        return entry[0]
    return msgid


def ntranslate(singular: str, plural: str, n: int) -> str:
    entry = lookup(singular)
    lang = language(get_language())
    if isinstance(entry, list) and len(entry) == lang.nplurals:
        return entry[lang.plural(int(n))]
    return singular if int(n) == 1 else plural


def gettext(msgid: str, /, **params: Any) -> str:
    """Translated ``msgid``; ``%(name)s`` placeholders filled when ``params`` are given."""
    text = translate(msgid)
    return text % params if params else text


def ngettext(singular: str, plural: str, n: int, /, **params: Any) -> str:
    """Plural-aware :func:`gettext`; ``%(num)d`` is ``n`` unless given."""
    params.setdefault("num", n)
    return ntranslate(singular, plural, n) % params


def N_(msgid: str) -> str:
    """Mark a message for extraction; it is translated later, where it is shown."""
    return msgid


def translate_known(text: str) -> str:
    """Translate ``text`` when it is a catalog key, else return it unchanged.

    For messages of shared modules (``LocalAIError.message``) shown in the web UIs: a raise
    site marks a constant user-facing message with :func:`N_`; any other message is an
    operator diagnostic and stays in English (docs/administration/i18n.md, rules)."""
    return translate(text, record=False)


def placeholders(text: str) -> list[str]:
    """Sorted placeholder names of ``text`` (``%%`` counted as ``%``)."""
    return sorted(m.group(1) or "%" for m in PLACEHOLDER_RE.finditer(text))


# -- language negotiation -----------------------------------------------------------------------
_ACCEPT_RE = re.compile(
    r"^\s*([A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*|\*)\s*(?:;\s*q\s*=\s*([^,;\s]*))?"
)


def parse_accept_language(header: str | None) -> list[str]:
    """Language tags of an ``Accept-Language`` header, by decreasing q-value (stable for
    equal values; ``q=0``, ``*`` and malformed entries dropped)."""
    if not header:
        return []
    ranked: list[tuple[float, int, str]] = []
    for index, part in enumerate(header[:1024].split(",")[:32]):
        match = _ACCEPT_RE.match(part)
        if match is None or match.group(1) == "*":
            continue
        try:
            q = float(match.group(2)) if match.group(2) is not None else 1.0
        except ValueError:
            continue
        if not 0.0 < q <= 1.0:
            continue
        ranked.append((-q, index, match.group(1)))
    return [tag for _, _, tag in sorted(ranked)]


def negotiate(header: str | None) -> str | None:
    """Best available language of an ``Accept-Language`` header, or ``None``."""
    for tag in parse_accept_language(header):
        code = match_tag(tag)
        if code is not None:
            return code
    return None


def resolve_language(
    preference: str | None, cookie: str | None, accept: str | None, default: str
) -> str:
    """Resolution order: user preference, ``lang`` cookie, ``Accept-Language``, default."""
    for candidate in (preference, cookie):
        if candidate and candidate in BY_CODE:
            return candidate
    return negotiate(accept) or (default if default in BY_CODE else DEFAULT_LANGUAGE)


# -- formatting ----------------------------------------------------------------------------------
def format_decimal(value: float, digits: int = 0) -> str:
    """``value`` with ``digits`` decimals and the current language's decimal separator."""
    text = f"{value:.{digits}f}"
    sep = language(get_language()).decimal
    return text.replace(".", sep) if sep != "." else text


def to_datetime(value: Any) -> dt.datetime | None:
    """Aware UTC datetime of an epoch number, an ISO 8601 string or a datetime."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.UTC)
    if isinstance(value, (int, float)):
        try:
            return dt.datetime.fromtimestamp(float(value), tz=dt.UTC)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def iso_utc(value: Any) -> str:
    """ISO 8601 UTC (``2026-12-15T09:30:00Z``) or ``""``."""
    when = to_datetime(value)
    return when.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if when else ""


def format_datetime(value: Any, *, date_only: bool = False, tz: dt.tzinfo | None = None) -> str:
    """``value`` in the display time zone and the current language's format (``-`` when
    empty; an unparsable value is returned as text)."""
    when = to_datetime(value)
    if when is None:
        return "-" if value is None or value == "" else str(value)
    zone = tz or get_timezone()
    local = when.astimezone(zone)
    lang = language(get_language())
    if date_only:
        return local.strftime(lang.date_format)
    return f"{local.strftime(lang.datetime_format)} {local.tzname() or timezone_name(zone)}"


def timezone_name(zone: dt.tzinfo) -> str:
    return str(getattr(zone, "key", None) or zone.tzname(None) or "UTC")


def zone(name: str | None) -> dt.tzinfo:
    """``ZoneInfo(name)``, UTC when empty or unknown."""
    if not name:
        return dt.UTC
    try:
        return ZoneInfo(name)
    except (ValueError, OSError, KeyError):
        return dt.UTC
