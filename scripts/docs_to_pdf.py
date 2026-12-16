#!/usr/bin/env python3
"""Convert the Markdown documentation (and the built-in guides) to PDF.

Thin wrapper: the logic is in :mod:`local_ai_infra.docs_pdf` (linted, type-checked and
tested with the package). Run it with the project's virtualenv after installing the ``docs``
extra (see ``docs/development/documentation-pdf.md``)::

    .venv/bin/python scripts/docs_to_pdf.py --check
    .venv/bin/python scripts/docs_to_pdf.py all
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:  # a checkout without `pip install -e .`
    sys.path.insert(0, str(_SRC))

from local_ai_infra.docs_pdf.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
