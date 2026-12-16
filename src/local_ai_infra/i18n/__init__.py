"""Per-user language of the web UIs and e-mails (docs/administration/i18n.md).

Importable without FastAPI or Jinja2 (the installer and the settings models use the
registry): :mod:`~local_ai_infra.i18n.languages` and :mod:`~local_ai_infra.i18n.catalog`
import only the standard library; the Jinja2 integration is :mod:`local_ai_infra.i18n.web`.
The CLI stays English (operator tool).
"""

from __future__ import annotations

from local_ai_infra.i18n.catalog import (
    N_,
    format_datetime,
    format_decimal,
    get_language,
    gettext,
    iso_utc,
    negotiate,
    ngettext,
    resolve_language,
    translate_known,
    use_language,
)
from local_ai_infra.i18n.languages import (
    AVAILABLE_LANGUAGES,
    DEFAULT_LANGUAGE,
    LANGUAGE_NAMES,
    LANGUAGES,
    SOURCE_LANGUAGE,
    Language,
    check_language,
)

_ = gettext

__all__ = [
    "AVAILABLE_LANGUAGES",
    "DEFAULT_LANGUAGE",
    "LANGUAGES",
    "LANGUAGE_NAMES",
    "N_",
    "SOURCE_LANGUAGE",
    "Language",
    "_",
    "check_language",
    "format_datetime",
    "format_decimal",
    "get_language",
    "gettext",
    "iso_utc",
    "negotiate",
    "ngettext",
    "resolve_language",
    "translate_known",
    "use_language",
]
