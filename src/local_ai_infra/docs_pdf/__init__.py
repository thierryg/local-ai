"""Documentation to PDF (``scripts/docs_to_pdf.py``, ``make docs-pdf``).

A development tool, not used by the server: it lives in the package so it is linted and
type-checked like the rest of the code and reuses the guides' ordering, the escaping
Markdown rules and the i18n catalogs. Its third-party dependencies (WeasyPrint, pypdf) come
from the optional ``docs`` extra and are imported lazily; see
``docs/development/documentation-pdf.md``.
"""

from __future__ import annotations
