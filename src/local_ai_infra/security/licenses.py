"""License normalization to SPDX identifiers.

The list of valid identifiers is the enum of the vendored ``spdx.schema.json`` shipped with
the CycloneDX specification, so what we emit as ``license.id`` always validates. Anything
else is emitted as an SPDX expression (when it parses as one) or a free-text name.
"""

from __future__ import annotations

import json
import re
from functools import cache

from local_ai_infra.security.config import schema_path

# Python trove classifiers -> SPDX (most common ones; others become names).
CLASSIFIERS = {
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: BSD License": "BSD-3-Clause",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "License :: OSI Approved :: GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    "License :: OSI Approved :: GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "License :: OSI Approved :: The Unlicense (Unlicense)": "Unlicense",
}
_EXPR_TOKEN = re.compile(r"\(|\)|\bAND\b|\bOR\b|\bWITH\b|[A-Za-z0-9.+-]+")


@cache
def spdx_ids() -> dict[str, str]:
    """lowercase id -> canonical id."""
    try:
        data = json.loads(schema_path("spdx.schema.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(v).lower(): str(v) for v in data.get("enum", [])}


def spdx_id(value: str | None) -> str | None:
    if not value:
        return None
    return spdx_ids().get(value.strip().lower())


def is_expression(value: str) -> bool:
    """True when every token is an operator, a parenthesis or a known SPDX id."""
    tokens = _EXPR_TOKEN.findall(value)
    if not tokens or "".join(tokens).replace(" ", "") != value.replace(" ", ""):
        return False
    ops = {"(", ")", "AND", "OR", "WITH"}
    words = [t for t in tokens if t not in ops]
    return (
        bool(words)
        and len(tokens) > 1
        and all(
            spdx_id(t) or t.endswith("-exception") or t.startswith("LicenseRef-") for t in words
        )
    )


def normalize(value: str | None) -> str | None:
    """Return ``<SPDX id>``, ``expr:<expression>`` or ``name:<text>`` (None when empty)."""
    if not value or not value.strip():
        return None
    text = value.strip()
    if len(text) > 200 or "\n" in text:
        return "name:" + text.splitlines()[0][:120]
    found = spdx_id(text)
    if found:
        return found
    if is_expression(text):
        return "expr:" + text
    return "name:" + text
