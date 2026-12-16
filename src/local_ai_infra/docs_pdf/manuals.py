"""Admin and user manuals: PDFs of the guides built into the web console and the web chat.

Single source of truth: the packaged guides are read where they live
(``webadmin/guide/`` and ``webchat/guide/``), in the order the web UIs use
(:data:`local_ai_infra.webadmin.guide_view.SECTIONS`,
:func:`local_ai_infra.webchat.guide.guide_files`), with the same per-page fallback to
English. Heading ids follow :mod:`local_ai_infra.core.markdown` (``{#id}`` suffixes), so the
guides' own ``#anchor`` and ``/admin/guide/<section>`` links become PDF links.

Conditional blocks of the user guide (``<!-- if mfa -->`` ... ``<!-- endif -->``) depend on the
server configuration; a manual describes every configuration, so **every block is kept**
and framed with a note naming the feature it needs (translated when the i18n catalogs have
the words). The web chat still shows only the blocks of its own configuration.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Literal

from local_ai_infra import __version__
from local_ai_infra.docs_pdf.book import (
    Book,
    Chapter,
    build_date,
    git_commit,
    html_document,
    reproducible,
)
from local_ai_infra.docs_pdf.build import Report, count_pages, default_mermaid, write_pdf
from local_ai_infra.docs_pdf.mermaid import MermaidRenderer
from local_ai_infra.docs_pdf.render import Image, Link, Prepared, RenderContext, prepare, render
from local_ai_infra.docs_pdf.slug import Slugger
from local_ai_infra.i18n import AVAILABLE_LANGUAGES, LANGUAGE_NAMES, SOURCE_LANGUAGE
from local_ai_infra.i18n.catalog import translate_known, use_language

Kind = Literal["admin", "user"]
KINDS: tuple[Kind, ...] = ("admin", "user")
_SRC = Path(__file__).resolve().parent.parent
GUIDE_DIRS: dict[Kind, Path] = {
    "admin": _SRC / "webadmin" / "guide",
    "user": _SRC / "webchat" / "guide",
}
CONDITION_LABELS = {
    "builtin": "Built-in web chat",
    "thirdparty": "Open WebUI or LibreChat",
    "openwebui": "Open WebUI",
    "librechat": "LibreChat",
    "tokens": "Personal API tokens",
    "mfa": "Two-factor authentication",
    "history": "History",
    "sso": "Single sign-on (SSO)",
}
"""Feature named by each ``<!-- if flag -->`` (catalog msgids where one exists)."""
_IF = re.compile(r"^\s*<!--\s*if\s+([a-z]+)\s*-->\s*$")
_ENDIF = re.compile(r"^\s*<!--\s*endif\s*-->\s*$")
_IF_MARK = "%%IF:{}%%"
_END_MARK = "%%ENDIF%%"
_IF_BLOCK = re.compile(r"<p>%%IF:([a-z]+)%%</p>")
_END_BLOCK = re.compile(r"<p>%%ENDIF%%</p>")
_IF_ANY = re.compile(r"%%IF:([a-z]+)%%")
_ADMIN_LINK = re.compile(r"^/admin/guide(?:/([a-z0-9-]+))?/?$")


class ManualError(RuntimeError):
    pass


@dataclass(frozen=True)
class GuidePage:
    name: str
    path: Path
    language: str
    """Language shown (``en`` when the page has no translation)."""


def languages(kind: Kind) -> list[str]:
    """Languages with at least one translated page (always English), in registry order."""
    folder = GUIDE_DIRS[kind]
    return [
        code
        for code in AVAILABLE_LANGUAGES
        if code == SOURCE_LANGUAGE or any((folder / code).glob("*.md"))
    ]


def guide_pages(kind: Kind, lang: str) -> list[GuidePage]:
    """Pages of a guide in the order of the web UI, with its per-page English fallback."""
    try:
        if kind == "admin":
            from local_ai_infra.webadmin.guide_view import (  # noqa: PLC0415
                SECTIONS,
                section_file,
            )

            out = []
            for name, _title in SECTIONS:
                path, shown = section_file(name, lang)
                out.append(GuidePage(name, path, shown))
            return out
        from local_ai_infra.webchat.guide import guide_files  # noqa: PLC0415
    except ImportError as exc:  # the guides' modules import FastAPI
        raise ManualError(
            f"the manuals need the web extra ({exc}): uv pip install -p .venv -e '.[web,docs]'"
        ) from exc
    return [GuidePage(path.stem, path, shown) for path, shown in guide_files(lang)]


def mark_conditions(text: str) -> str:
    """Replace ``<!-- if X -->`` / ``<!-- endif -->`` lines by paragraph markers (all kept)."""
    out: list[str] = []
    for line in text.splitlines():
        if match := _IF.match(line):
            out += ["", _IF_MARK.format(match.group(1)), ""]
        elif _ENDIF.match(line):
            out += ["", _END_MARK, ""]
        else:
            out.append(line)
    return "\n".join(out)


def condition_note(flag: str, lang: str) -> str:
    with use_language(lang):
        label = translate_known(CONDITION_LABELS.get(flag, flag))
        enabled = translate_known("Enabled")
    return f"{label} ({enabled})"


def apply_conditions(html: str, lang: str) -> str:
    """Turn the markers into framed blocks with a note (plain notes if the markers ended up
    inside another block, so the HTML always stays balanced)."""
    opened = len(_IF_BLOCK.findall(html))
    closed = len(_END_BLOCK.findall(html))
    if opened == html.count("%%IF:") and closed == html.count(_END_MARK) and opened == closed:
        html = _IF_BLOCK.sub(
            lambda m: (
                '<div class="conditional"><p class="condition">'
                f"{escape(condition_note(m.group(1), lang))}</p>"
            ),
            html,
        )
        return _END_BLOCK.sub("</div>", html)
    html = _IF_ANY.sub(
        lambda m: f'<span class="condition">{escape(condition_note(m.group(1), lang))}</span>',
        html,
    )
    return html.replace(_END_MARK, "")


def resolve_guide_link(
    target: str,
    *,
    kind: Kind,
    chapter: Prepared,
    chapters: dict[str, Prepared],
) -> Link:
    """Links of a guide: ``http(s)``/``mailto`` kept, ``#anchor`` and guide URLs rewritten,
    other server paths (``/_auth/account``) shown as text."""
    raw = target.strip()
    if raw.startswith(("http://", "https://", "mailto:")):
        return Link("external", raw)
    path, _, fragment = raw.partition("#")
    if kind == "admin":
        if not path:
            destination = chapter
        elif match := _ADMIN_LINK.match(path):
            if match.group(1) is None:
                return Link("internal", "#contents")
            found = chapters.get(match.group(1))
            if found is None:
                return Link("text", problem=f"unknown guide section: {path}")
            destination = found
        else:
            return Link("text")
        return _anchor(destination, fragment)
    if path not in ("", "/_auth/guide"):
        return Link("text")
    if not fragment:
        return Link("internal", "#contents")
    for page in chapters.values():  # one page in the web chat: anchors are global
        if fragment in page.slugs:
            return Link("internal", f"#{page.page_id}--{fragment}")
    return Link("text", problem=f"missing anchor #{fragment}")


def _anchor(page: Prepared, fragment: str) -> Link:
    if not fragment:
        return Link("internal", f"#{page.page_id}")
    if fragment in page.slugs:
        return Link("internal", f"#{page.page_id}--{fragment}")
    return Link("internal", f"#{page.page_id}", problem=f"missing anchor #{fragment}")


def output_path(kind: Kind, lang: str, out_dir: Path) -> Path:
    return out_dir / f"local-ai-{kind}-manual-{lang}.pdf"


def _titles(kind: Kind, lang: str) -> tuple[str, str]:
    native = LANGUAGE_NAMES.get(lang, lang)
    if kind == "admin":
        with use_language(lang):
            title = translate_known("Admin guide")
        if title == "Admin guide":
            title = "Administrator manual"
        return title, f"local-ai-infra · {native}"
    return "User manual", f"local-ai-infra · {native}"


def build_manual(
    kind: Kind,
    lang: str,
    out_dir: Path,
    *,
    engine: str = "auto",
    check: bool = False,
    diagram: MermaidRenderer | None = None,
) -> Report:
    """Build (or check) one manual in one language."""
    report = Report(name=f"{kind} manual ({lang})")
    if lang not in languages(kind):
        report.errors.append(f"no {kind} guide in language {lang!r}")
        return report
    pages = guide_pages(kind, lang)
    shared = Slugger(style="guide") if kind == "user" else None
    prepared: dict[str, Prepared] = {}
    for page in pages:
        text = mark_conditions(page.path.read_text(encoding="utf-8"))
        prefix = "ug" if kind == "user" else f"ch-{page.name}"
        prepared[page.name] = prepare(text, prefix, slugger=shared or Slugger(style="guide"))
    diagram = diagram or default_mermaid(not check, None)
    if any(p.mermaid for p in prepared.values()):
        report.mermaid_route = diagram.route
    if check:
        diagram.unavailable = "not rendered by --check"
    else:
        diagram.prepare(s for p in prepared.values() for s in p.mermaid)
    roots = [GUIDE_DIRS[kind], diagram.cache]
    chapters: list[Chapter] = []
    for page in pages:
        chapter = prepared[page.name]
        context = RenderContext(
            resolve_link=lambda t, c=chapter: resolve_guide_link(  # type: ignore[misc]
                t, kind=kind, chapter=c, chapters=prepared
            ),
            resolve_image=lambda _src: Image(None, problem="images are not supported in guides"),
            diagram=diagram.get,
        )
        html = apply_conditions(render(chapter, context), lang)
        rel = page.path.relative_to(GUIDE_DIRS[kind]).as_posix()
        report.errors += [f"{kind} guide {rel}: {problem}" for problem in context.problems]
        title = chapter.title or page.name
        chapters.append(Chapter(f"ch-{page.name}", title, html, chapter.headings))
    report.documents = len(chapters)
    if check:
        return report
    created = build_date()
    title, subtitle = _titles(kind, lang)
    with use_language(lang):
        cover = [
            (translate_known("Version"), __version__),
            (translate_known("Date"), created.date().isoformat()),
            (translate_known("Language"), LANGUAGE_NAMES.get(lang, lang)),
        ]
        notices = []
        if any(page.language != lang for page in pages):
            notices.append(
                translate_known(
                    "Some sections of this guide are not translated yet and appear in English."
                )
            )
        toc_title = translate_known("Contents")
    commit = git_commit(_SRC.parent.parent)
    if commit:
        cover.append(("Commit", commit))
    if kind == "user":
        notices.append(
            "Framed sections apply only when the named feature is enabled on your server."
        )
    book = Book(
        title=title,
        subtitle=subtitle,
        lang=lang,
        chapters=chapters,
        cover_lines=cover,
        notices=notices,
        toc_title=toc_title,
        toc_depth=2,
        created=created if reproducible() else None,
    )
    output = output_path(kind, lang, out_dir)
    report.engine = write_pdf(
        html_document(book), output, roots=roots, engine=engine, base=GUIDE_DIRS[kind]
    )
    report.output = output
    report.pages = count_pages(output)
    return report


def build_manuals(
    out_dir: Path,
    *,
    kinds: Sequence[Kind] = KINDS,
    langs: Sequence[str] = (),
    engine: str = "auto",
    check: bool = False,
    mermaid: bool = True,
) -> list[Report]:
    """Every requested manual (all languages of each guide when ``langs`` is empty)."""
    diagram = default_mermaid(mermaid, None)
    reports = []
    for kind in kinds:
        for lang in langs or languages(kind):
            if lang not in AVAILABLE_LANGUAGES:
                reports.append(Report(name=f"{kind} manual", errors=[f"unknown language {lang!r}"]))
                continue
            if langs and lang not in languages(kind):
                continue  # e.g. the admin guide exists in English and French only
            reports.append(
                build_manual(kind, lang, out_dir, engine=engine, check=check, diagram=diagram)
            )
    return reports


__all__ = [
    "CONDITION_LABELS",
    "KINDS",
    "GuidePage",
    "Kind",
    "ManualError",
    "apply_conditions",
    "build_manual",
    "build_manuals",
    "condition_note",
    "guide_pages",
    "languages",
    "mark_conditions",
    "output_path",
    "resolve_guide_link",
]
