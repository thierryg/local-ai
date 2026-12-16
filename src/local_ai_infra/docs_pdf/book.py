"""One HTML document for the PDF: cover, table of contents, parts and chapters, print CSS."""

from __future__ import annotations

import datetime as dt
import os
import subprocess
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from local_ai_infra.docs_pdf.render import Heading

CJK_BY_LANG = {"ja": "JP", "ko": "KR", "zh-Hant": "TC"}


@dataclass
class Chapter:
    chapter_id: str
    title: str
    html: str
    headings: list[Heading]
    part: str | None = None


@dataclass
class Book:
    title: str
    chapters: list[Chapter]
    subtitle: str = ""
    lang: str = "en"
    cover_lines: list[tuple[str, str]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    toc_title: str = "Contents"
    toc_depth: int = 1
    """1: parts and chapters; 2: also the level-2 headings of each chapter."""
    created: dt.datetime | None = None


def build_date() -> dt.datetime:
    """``$SOURCE_DATE_EPOCH`` when set (reproducible builds), else now (UTC)."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if epoch.isdigit():
        return dt.datetime.fromtimestamp(int(epoch), tz=dt.UTC)
    return dt.datetime.now(tz=dt.UTC)


def reproducible() -> bool:
    """``$SOURCE_DATE_EPOCH`` is set: the PDF metadata carry that date (no build time)."""
    return os.environ.get("SOURCE_DATE_EPOCH", "").strip().isdigit()


def git_commit(root: Path) -> str | None:
    """Short commit of ``root`` (``+ local changes`` when tracked files differ), or ``None``."""
    git = "/usr/bin/git" if Path("/usr/bin/git").is_file() else None
    if git is None:
        return None
    try:
        head = subprocess.run(  # noqa: S603 - fixed argv, absolute path
            [git, "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True, text=True, check=False, timeout=10,
        )  # fmt: skip
        if head.returncode != 0:
            return None
        dirty = subprocess.run(  # noqa: S603 - fixed argv, absolute path
            [git, "-C", str(root), "diff", "--quiet", "HEAD", "--", ".", ":!*.pdf"],
            capture_output=True, text=True, check=False, timeout=30,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    commit = head.stdout.strip()
    return commit + (" + local changes" if dirty.returncode == 1 else "")


def _css_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def stylesheet(book: Book) -> str:
    cjk = CJK_BY_LANG.get(book.lang, "JP")
    sans = f'"Liberation Sans", "DejaVu Sans", "Noto Sans CJK {cjk}", sans-serif'
    mono = f'"DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono CJK {cjk}", monospace'
    return (
        CSS.replace("$SANS", sans).replace("$MONO", mono).replace("$TITLE", _css_string(book.title))
    )


CSS = """
@page {
  size: A4;
  margin: 20mm 16mm 18mm 16mm;
  @top-left { content: string(chapter); font: 7.5pt $SANS; color: #666; }
  @top-right { content: $TITLE; font: 7.5pt $SANS; color: #666; }
  @bottom-center { content: counter(page) " / " counter(pages); font: 8pt $SANS; color: #444; }
}
@page cover {
  @top-left { content: none; } @top-right { content: none; } @bottom-center { content: none; }
}
html { font-family: $SANS; font-size: 9.5pt; line-height: 1.42; color: #1b1f24; }
body { margin: 0; }
.cover { page: cover; text-align: left; padding-top: 55mm; }
.cover .project { font-size: 12pt; color: #555; letter-spacing: .08em; text-transform: uppercase; }
.cover h1 { font-size: 28pt; line-height: 1.15; margin: 6mm 0 3mm; border: 0;
  bookmark-level: none; string-set: none; }
.cover .subtitle { font-size: 14pt; color: #333; margin-bottom: 18mm; }
.cover table { border: 0; font-size: 10pt; width: auto; }
.cover td { border: 0; padding: 1mm 6mm 1mm 0; }
.cover .notice { margin-top: 14mm; font-size: 9pt; color: #555; }
nav.toc { break-before: page; }
nav.toc h1 { bookmark-level: 1; bookmark-label: content(); }
nav.toc ul { list-style: none; padding-left: 0; margin: 0; }
nav.toc ul ul { padding-left: 5mm; }
nav.toc li.part { margin-top: 3mm; font-weight: bold; }
nav.toc li.chapter { margin-top: .6mm; }
nav.toc li.section { font-size: 8.5pt; color: #333; }
nav.toc a { color: inherit; text-decoration: none; }
nav.toc a::after { content: leader(".") target-counter(attr(href url), page); }
section.part { break-before: page; padding-top: 70mm; }
section.part h1 { font-size: 24pt; border: 0; bookmark-level: 1; string-set: chapter content(); }
section.chapter { break-before: page; string-set: chapter attr(data-title); }
h1, h2, h3, h4, h5, h6 { break-after: avoid; line-height: 1.2; }
h1 { font-size: 18pt; border-bottom: 1px solid #ccd; padding-bottom: 1.5mm; margin: 0 0 4mm; }
h2 { font-size: 13.5pt; margin: 6mm 0 2mm; border-bottom: 1px solid #e3e6ea;
  padding-bottom: 1mm; }
h3 { font-size: 11pt; margin: 4.5mm 0 1.5mm; }
h4, h5, h6 { font-size: 9.5pt; margin: 3.5mm 0 1mm; }
.with-parts section.chapter h1 { bookmark-level: 2; }
.with-parts section.chapter h2 { bookmark-level: 3; }
.with-parts section.chapter h3 { bookmark-level: 4; }
.no-parts section.chapter h1 { bookmark-level: 1; }
.no-parts section.chapter h2 { bookmark-level: 2; }
.no-parts section.chapter h3 { bookmark-level: 3; }
h4, h5, h6 { bookmark-level: none; }
p, li { orphans: 2; widows: 2; }
a { color: #0b57d0; text-decoration: none; }
a.external::after { content: ""; }
span.unlinked { border-bottom: 1px dotted #999; }
code { font-family: $MONO; font-size: 8.3pt; background: #f2f4f7; padding: 0 .4mm;
  border-radius: 1mm; overflow-wrap: anywhere; }
pre { font-family: $MONO; font-size: 7.6pt; line-height: 1.35; background: #f6f8fa;
  border: 1px solid #e1e4e8; border-radius: 1.5mm; padding: 2mm 2.5mm;
  white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-all; }
pre code { background: none; padding: 0; font-size: inherit; overflow-wrap: anywhere; }
table { border-collapse: collapse; width: 100%; margin: 2.5mm 0; font-size: 8.3pt;
  page-break-inside: auto; }
table.wide { font-size: 7.3pt; }
table.wider { font-size: 6.4pt; }
thead { display: table-header-group; }
tr { break-inside: avoid; }
th, td { border: 1px solid #d0d7de; padding: .8mm 1.4mm; vertical-align: top;
  overflow-wrap: break-word; hyphens: auto; text-align: left; }
th { background: #f0f3f6; }
table code { font-size: 92%; overflow-wrap: anywhere; }
blockquote { margin: 2.5mm 0; padding: 1mm 3mm; border-left: 1.2mm solid #d0d7de;
  color: #3d444d; background: #fafbfc; }
blockquote.admonition { border-left-color: #0969da; }
blockquote.warning, blockquote.caution { border-left-color: #bf8700; }
blockquote.important { border-left-color: #8250df; }
.admonition-title { font-weight: bold; margin-bottom: 0; }
figure.mermaid { margin: 3mm 0; text-align: center; break-inside: avoid; }
figure.mermaid img { max-width: 100%; max-height: 225mm; height: auto; object-fit: contain; }
.mermaid-fallback .note, .condition { font-size: 8pt; color: #6a4a00; background: #fff8e5;
  padding: .8mm 2mm; margin: 2mm 0 1mm; border-radius: 1mm; }
div.conditional { border-left: 1mm solid #e6c463; padding-left: 3mm; margin: 2mm 0; }
.missing-image { color: #a40e26; }
img { max-width: 100%; }
hr { border: 0; border-top: 1px solid #d0d7de; }
"""


def _toc(book: Book, with_parts: bool) -> str:
    items: list[str] = []
    part: str | None = None
    open_part = False
    part_index = 0
    for chapter in book.chapters:
        if with_parts and chapter.part != part:
            if open_part:
                items.append("</ul></li>")
            part = chapter.part
            part_index += 1
            items.append(
                f'<li class="part"><a href="#part-{part_index}">{escape(part or "")}</a><ul>'
            )
            open_part = True
        sub = ""
        if book.toc_depth >= 2:
            entries = [
                f'<li class="section"><a href="#{escape(h.anchor, quote=True)}">'
                f"{escape(h.text)}</a></li>"
                for h in chapter.headings
                if h.level == 2
            ]
            sub = f"<ul>{''.join(entries)}</ul>" if entries else ""
        items.append(
            f'<li class="chapter"><a href="#{escape(chapter.chapter_id, quote=True)}">'
            f"{escape(chapter.title)}</a>{sub}</li>"
        )
    if open_part:
        items.append("</ul></li>")
    return (
        f'<nav class="toc"><h1 id="contents">{escape(book.toc_title)}</h1>'
        f"<ul>{''.join(items)}</ul></nav>"
    )


def html_document(book: Book) -> str:
    """The complete HTML (escaped text, no script, no remote resource)."""
    with_parts = any(chapter.part for chapter in book.chapters)
    created = ""
    if book.created is not None:
        stamp = book.created.strftime("%Y-%m-%dT%H:%M:%SZ")
        created = (
            f'<meta name="dcterms.created" content="{stamp}">'
            f'<meta name="dcterms.modified" content="{stamp}">'
        )
    cover_rows = "".join(
        f"<tr><td>{escape(k)}</td><td>{escape(v)}</td></tr>" for k, v in book.cover_lines
    )
    notices = "".join(f'<p class="notice">{escape(n)}</p>' for n in book.notices)
    body: list[str] = [
        '<section class="cover"><div class="project">local-ai-infra</div>'
        f"<h1>{escape(book.title)}</h1>"
        f'<div class="subtitle">{escape(book.subtitle)}</div>'
        f"<table>{cover_rows}</table>{notices}</section>",
        _toc(book, with_parts),
    ]
    part: str | None = None
    part_index = 0
    for chapter in book.chapters:
        if with_parts and chapter.part != part:
            part = chapter.part
            part_index += 1
            body.append(
                f'<section class="part" id="part-{part_index}"><h1>{escape(part or "")}</h1>'
                "</section>"
            )
        body.append(
            f'<section class="chapter" id="{escape(chapter.chapter_id, quote=True)}" '
            f'data-title="{escape(chapter.title, quote=True)}">{chapter.html}</section>'
        )
    layout = "with-parts" if with_parts else "no-parts"
    return (
        f'<!DOCTYPE html>\n<html lang="{escape(book.lang, quote=True)}"><head>'
        f'<meta charset="utf-8"><title>{escape(book.title)}</title>'
        f'<meta name="generator" content="local-ai-infra docs_pdf">{created}'
        f"<style>{stylesheet(book)}</style></head>"
        f'<body class="{layout}">{"".join(body)}</body></html>\n'
    )


__all__ = [
    "Book",
    "Chapter",
    "build_date",
    "git_commit",
    "html_document",
    "reproducible",
    "stylesheet",
]
