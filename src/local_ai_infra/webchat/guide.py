"""User guide of the web chat: ``/_auth/guide`` (public, every front-end mode).

The guide is Markdown shipped in the package (``webchat/guide/NN-*.md``, concatenated in file
name order) and rendered by the shared escaping renderer of packaged documents
(:mod:`local_ai_infra.core.markdown`, also used by the console's admin guide).
Sections adapt to the server with line comments::

    <!-- if builtin -->      ... <!-- endif -->   built-in UI only
    <!-- if thirdparty -->   ... <!-- endif -->   Open WebUI or LibreChat
    <!-- if openwebui -->, <!-- if librechat -->, <!-- if tokens -->, <!-- if mfa -->,
    <!-- if history -->      (personal tokens enabled, 2FA not off, history kept)

Translations: ``guide/<language>/NN-*.md`` with the same file names; a file without a
translation is shown in English (per page fallback, announced on the page). Translated
headings keep the English anchor with a trailing ``{#id}``.

The page is public (also linked from the login page) and contains no account data.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from markupsafe import Markup

from local_ai_infra.core.markdown import render_markdown, toc
from local_ai_infra.i18n import get_language
from local_ai_infra.i18n.languages import LANGUAGE_NAMES, SOURCE_LANGUAGE
from local_ai_infra.webchat.app import ChatState

GUIDE_DIR = Path(__file__).resolve().parent / "guide"
_CONDITION = re.compile(r"^<!--\s*if\s+([a-z]+)\s*-->\s*$")
_END = re.compile(r"^<!--\s*endif\s*-->\s*$")

Render = Callable[..., Response]


def guide_flags(state: ChatState) -> frozenset[str]:
    chat = state.chat
    flags: set[str] = {chat.frontend}
    flags.add("builtin" if chat.frontend == "builtin" else "thirdparty")
    if chat.personal_tokens:
        flags.add("tokens")
    if chat.mfa != "off":
        flags.add("mfa")
    if chat.history:
        flags.add("history")
    if state.sso is not None and state.sso.enabled:
        flags.add("sso")
    return frozenset(flags)


def select(text: str, flags: frozenset[str]) -> str:
    """Keep the lines whose enclosing conditions are all in ``flags`` (nesting allowed)."""
    stack: list[bool] = []
    kept: list[str] = []
    for line in text.splitlines():
        if match := _CONDITION.match(line.strip()):
            stack.append(match.group(1) in flags)
            continue
        if _END.match(line.strip()):
            if stack:
                stack.pop()
            continue
        if all(stack):
            kept.append(line)
    return "\n".join(kept)


_MARKUP = re.compile(r"[`*]|\[([^\]]*)\]\([^)]*\)")


def guide_files(lang: str) -> list[tuple[Path, str]]:
    """``(file, language shown)`` of every page: the translation when it exists."""
    out: list[tuple[Path, str]] = []
    for english in sorted(GUIDE_DIR.glob("*.md")):
        translated = GUIDE_DIR / lang / english.name
        if lang != SOURCE_LANGUAGE and translated.is_file():
            out.append((translated, lang))
        else:
            out.append((english, SOURCE_LANGUAGE))
    return out


def guide_languages(lang: str) -> tuple[str, bool]:
    """``(native name of the language shown, some pages fell back to English)``."""
    shown = {language for _, language in guide_files(lang)}
    main = lang if lang in shown else SOURCE_LANGUAGE
    return LANGUAGE_NAMES[main], shown != {lang}


@lru_cache(maxsize=64)
def build_guide(
    flags: frozenset[str], lang: str = SOURCE_LANGUAGE
) -> tuple[Markup, list[tuple[int, str, str]]]:
    """``(body HTML, table of contents)``; TOC titles are plain text (escaped by Jinja)."""
    parts = [path.read_text(encoding="utf-8") for path, _ in guide_files(lang)]
    text = select("\n\n".join(parts), flags)
    contents = [
        (level, anchor, _MARKUP.sub(lambda m: m.group(1) or "", title))
        for level, anchor, title in toc(text)
    ]
    return Markup(render_markdown(text)), contents  # noqa: S704 - escaping-first renderer


def register_guide_routes(app: FastAPI, state: ChatState, render: Render) -> None:
    @app.get("/_auth/guide", response_class=HTMLResponse)
    def guide(request: Request) -> Response:
        lang = get_language()
        body, contents = build_guide(guide_flags(state), lang)
        top = [entry for entry in contents if entry[0] <= 2]
        shown, fallback = guide_languages(lang)
        return render(request, "guide.html", state.identity(request), body=body, toc=top,
                      guide_language=shown, guide_fallback=fallback)  # fmt: skip
