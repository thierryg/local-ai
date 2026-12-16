"""Admin guide of the console (``/admin/guide``): Markdown shipped in the package.

The sections are the files of :data:`GUIDE_DIR` listed in :data:`SECTIONS` (a fixed
allow-list: the URL never reaches the file system). Translations live in
``guide/<language>/<section>.md``; a section without a translation is shown in English with
a notice (per page fallback). They are rendered by the
escaping-first :mod:`local_ai_infra.core.markdown`, so the HTML can be inserted as is.
The long form stays in ``docs/administration/*.md``.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from local_ai_infra.core.markdown import render_markdown, toc
from local_ai_infra.i18n import N_, get_language
from local_ai_infra.i18n.languages import LANGUAGE_NAMES, SOURCE_LANGUAGE
from local_ai_infra.webadmin.app import AdminDep, WebState
from local_ai_infra.webadmin.navigation import register_nav

GUIDE_DIR = Path(__file__).resolve().parent / "guide"
SECTIONS: tuple[tuple[str, str], ...] = (
    ("getting-started", N_("Getting started")),
    ("chat-users-and-groups", N_("Chat users and groups")),
    ("invitations-and-smtp", N_("Invitations and SMTP")),
    ("two-factor", N_("Two-factor authentication")),
    ("single-sign-on", N_("Single sign-on (SSO)")),
    ("credentials-and-tokens", N_("Credentials and tokens")),
    ("models-and-runtimes", N_("Models and runtimes")),
    ("certificates", N_("Certificates")),
    ("security-cve", N_("Security and CVE scans")),
    ("backups", N_("Backups")),
    ("troubleshooting", N_("Troubleshooting")),
)
_TITLES = dict(SECTIONS)


def section_file(name: str, lang: str) -> tuple[Path, str]:
    """``(file, language shown)``: the translation when it exists, else English."""
    if lang != SOURCE_LANGUAGE:
        translated = GUIDE_DIR / lang / f"{name}.md"
        if translated.is_file():
            return translated, lang
    return GUIDE_DIR / f"{name}.md", SOURCE_LANGUAGE


@functools.lru_cache(maxsize=len(SECTIONS) * 16)
def _load(name: str, lang: str) -> dict[str, Any]:
    title = _TITLES[name]  # allow-list first: no user input reaches the path otherwise
    path, shown = section_file(name, lang)
    text = path.read_text(encoding="utf-8")
    headings = [{"level": lv, "id": hid, "title": t} for lv, hid, t in toc(text) if lv == 2]
    return {"name": name, "title": title, "html": render_markdown(text), "toc": headings,
            "language": shown, "language_name": LANGUAGE_NAMES[shown],
            "fallback": shown != lang}  # fmt: skip


def load_section(name: str, lang: str | None = None) -> dict[str, Any]:
    """``{"name", "title", "html", "toc", "language", "language_name", "fallback"}`` of one
    section in ``lang`` (default: the current language), ``KeyError`` when unknown. ``title``
    is the English key: templates translate it."""
    return _load(name, lang or get_language())


def register(app: FastAPI, state: WebState, *, render: Callable[..., Response]) -> None:
    """Add ``GET /admin/guide`` and ``GET /admin/guide/{section}`` (admin session)."""
    del state  # the guide is static; kept for the common register() signature
    register_nav("guide", N_("Admin guide"), "/admin/guide", section="overview", order=90)

    @app.get("/admin/guide", response_class=HTMLResponse)
    def guide_index(request: Request, p: AdminDep) -> Response:
        sections = [load_section(name) for name, _ in SECTIONS]
        return render(request, "guide.html", p, page="guide", sections=sections, section=None)

    @app.get("/admin/guide/{section}", response_class=HTMLResponse)
    def guide_section(request: Request, section: str, p: AdminDep) -> Response:
        if section not in _TITLES:
            raise HTTPException(404, "unknown guide section")
        names = [name for name, _ in SECTIONS]
        index = names.index(section)
        previous = SECTIONS[index - 1] if index > 0 else None
        following = SECTIONS[index + 1] if index + 1 < len(SECTIONS) else None
        return render(
            request,
            "guide.html",
            p,
            page="guide",
            sections=[{"name": n, "title": t} for n, t in SECTIONS],
            section=load_section(section),
            previous=previous,
            following=following,
        )
