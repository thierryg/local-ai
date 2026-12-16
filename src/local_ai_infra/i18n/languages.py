"""Registry of the UI languages (no third-party import: the installer imports it).

Adding a language is one line in :data:`LANGUAGES` plus its catalog directory
``i18n/locales/<code>/`` (see ``docs/administration/i18n.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


def _plural_one_other(n: int) -> int:
    """English, Spanish, European Portuguese, Italian, Dutch, German: one (1) / other."""
    return 0 if n == 1 else 1


def _plural_fr(n: int) -> int:
    """French: 0 and 1 take the singular (CLDR ``one`` = i in {0, 1})."""
    return 0 if n in (0, 1) else 1


def _plural_ru(n: int) -> int:
    """Russian, CLDR integer categories: one (1, 21, 101...), few (2-4, 22-24...), many.

    CLDR ``other`` only covers fractions; message counts are integers, so three forms."""
    if n % 10 == 1 and n % 100 != 11:
        return 0
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return 1
    return 2


def _plural_none(_n: int) -> int:
    """Chinese, Japanese, Korean, Indonesian: a single form (CLDR ``other``)."""
    return 0


@dataclass(frozen=True)
class Language:
    code: str
    """BCP 47 primary subtag (``<html lang>``, ``Accept-Language``, catalog directory)."""
    name: str
    """Native name, shown in the language selector."""
    plural: Callable[[int], int]
    """Index of the plural form for ``n`` (catalog lists hold ``nplurals`` forms)."""
    nplurals: int
    date_format: str
    """``strftime`` format of a date."""
    datetime_format: str
    """``strftime`` format of a date and time (the time zone abbreviation is appended)."""
    decimal: str
    """Decimal separator."""


_ONE = _plural_one_other
# fmt: off
LANGUAGES: tuple[Language, ...] = (
    Language("en", "English", _ONE, 2, "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "."),
    Language("fr", "Français", _plural_fr, 2, "%d/%m/%Y", "%d/%m/%Y %H:%M:%S", ","),
    Language("es", "Español", _ONE, 2, "%d/%m/%Y", "%d/%m/%Y %H:%M:%S", ","),
    Language("pt", "Português", _ONE, 2, "%d/%m/%Y", "%d/%m/%Y %H:%M:%S", ","),
    Language("it", "Italiano", _ONE, 2, "%d/%m/%Y", "%d/%m/%Y %H:%M:%S", ","),
    Language("nl", "Nederlands", _ONE, 2, "%d-%m-%Y", "%d-%m-%Y %H:%M:%S", ","),
    Language("de", "Deutsch", _ONE, 2, "%d.%m.%Y", "%d.%m.%Y %H:%M:%S", ","),
    Language("zh-Hant", "繁體中文", _plural_none, 1, "%Y/%m/%d", "%Y/%m/%d %H:%M:%S", "."),
    Language("ru", "Русский", _plural_ru, 3, "%d.%m.%Y", "%d.%m.%Y %H:%M:%S", ","),
    Language("ja", "日本語", _plural_none, 1, "%Y/%m/%d", "%Y/%m/%d %H:%M:%S", "."),
    Language("ko", "한국어", _plural_none, 1, "%Y. %m. %d.", "%Y. %m. %d. %H:%M:%S", "."),
    Language("id", "Bahasa Indonesia", _plural_none, 1, "%d/%m/%Y", "%d/%m/%Y %H:%M:%S", ","),
)
# fmt: on
"""One line per language (code, native name, plural rule, number of plural forms, date and
date-time formats, decimal separator). ``pt`` is European Portuguese; ``zh-Hant`` is
Traditional Chinese (Taiwan, Hong Kong); see :func:`match_tag` for ``Accept-Language``."""

SOURCE_LANGUAGE = "en"
"""Language of the message keys (gettext style: the key is the English text)."""
DEFAULT_LANGUAGE = "en"
"""Fallback of ``web.default_language`` / ``chat.default_language``."""
AVAILABLE_LANGUAGES: tuple[str, ...] = tuple(lang.code for lang in LANGUAGES)
LANGUAGE_NAMES: dict[str, str] = {lang.code: lang.name for lang in LANGUAGES}
BY_CODE: dict[str, Language] = {lang.code: lang for lang in LANGUAGES}
_BY_LOWER: dict[str, str] = {code.lower(): code for code in BY_CODE}
_HANT_REGIONS = ("tw", "hk", "mo")
_ALIASES = {"in": "id"}
"""Deprecated ISO 639 codes still sent by some systems (``in`` = Indonesian)."""


def match_tag(tag: str) -> str | None:
    """Available language for a BCP 47 tag of ``Accept-Language``, or ``None``.

    Exact match first (case-insensitive), then the primary subtag (``de-AT`` -> ``de``,
    ``pt-BR`` -> ``pt``, legacy ``in`` -> ``id``). Chinese: ``zh-Hant*``, ``zh-TW``, ``zh-HK``
    and ``zh-MO`` -> ``zh-Hant``; ``zh``, ``zh-CN``, ``zh-SG`` and ``zh-Hans*`` match nothing
    (Simplified Chinese readers would get Traditional script: the next choice applies)."""
    lower = tag.strip().lower()
    if lower in _BY_LOWER:
        return _BY_LOWER[lower]
    parts = lower.split("-")
    primary = _ALIASES.get(parts[0], parts[0])
    if primary == "zh":
        rest = parts[1:]
        if "hant" in rest or any(region in rest for region in _HANT_REGIONS):
            return "zh-Hant" if "zh-hant" in _BY_LOWER else None
        return None
    return _BY_LOWER.get(primary)


def language(code: str) -> Language:
    """The registered language ``code`` (the default language when unknown)."""
    return BY_CODE.get(code, BY_CODE[DEFAULT_LANGUAGE])


def check_language(value: str | None) -> str | None:
    """Validator of a stored preference: ``None``/``""`` (automatic) or a known code."""
    if value is None or value == "":
        return None
    code = _BY_LOWER.get(str(value).strip().lower(), "")
    if code not in BY_CODE:
        raise ValueError(
            f"unknown language {value!r} (available: {', '.join(AVAILABLE_LANGUAGES)})"
        )
    return code
