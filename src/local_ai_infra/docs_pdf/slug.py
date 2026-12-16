"""Heading anchors: GitHub-compatible slugs (``docs/``) and guide slugs (packaged guides).

GitHub (github-slugger): lowercase, drop every character that is not a letter, a mark, a
number, ``_``, ``-`` or a space, then turn each space into ``-``; a repeated slug gets
``-1``, ``-2``... Unicode letters are kept (``## Русский`` -> ``русский``).

The packaged guides use :func:`local_ai_infra.core.markdown.slugify` (ASCII words) and an
optional trailing ``{#id}`` that keeps the English anchor in a translation.
"""

from __future__ import annotations

import re
import unicodedata

from local_ai_infra.core.markdown import slugify as guide_slugify

_EXPLICIT_ID = re.compile(r"\s*\{#([a-z0-9][a-z0-9-]{0,63})\}\s*$")


def github_slug(text: str) -> str:
    """Slug of a heading's plain text, as GitHub renders it (without de-duplication)."""
    kept = []
    for char in text.lower():
        category = unicodedata.category(char)
        if char in "-_ " or category[0] in "LMN":
            kept.append(char)
    return "".join(kept).replace(" ", "-")


def split_explicit_id(title: str) -> tuple[str, str | None]:
    """``(title without the suffix, explicit id)`` of ``Title {#id}`` (``None`` without)."""
    match = _EXPLICIT_ID.search(title)
    if match is None:
        return title, None
    return title[: match.start()].rstrip(), match.group(1)


class Slugger:
    """De-duplicating slug factory for one page (GitHub rules or guide rules)."""

    def __init__(self, *, style: str = "github") -> None:
        if style not in ("github", "guide"):
            raise ValueError(f"unknown slug style {style!r}")
        self.style = style
        self._seen: dict[str, int] = {}

    def make(self, text: str, explicit: str | None = None) -> str:
        base = explicit or (github_slug(text) if self.style == "github" else guide_slugify(text))
        if self.style == "github":  # github-slugger's algorithm, verbatim
            slug = base
            while slug in self._seen:
                self._seen[base] += 1
                slug = f"{base}-{self._seen[base]}"
            self._seen[slug] = 0
            return slug
        count = self._seen.get(base, 0)
        self._seen[base] = count + 1
        return base if count == 0 else f"{base}-{count}"


__all__ = ["Slugger", "github_slug", "split_explicit_id"]
