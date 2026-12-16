"""Markdown to HTML for the PDF (markdown-it-py, CommonMark + GFM tables).

Safety: raw HTML is **disabled** (``html=False``: an HTML tag in Markdown is shown as text),
links are limited to ``http``, ``https`` and ``mailto`` or rewritten to anchors of the PDF by a
:class:`LinkResolver`, and images are limited to local files the resolver accepts. Nothing in
the HTML can make the PDF engine fetch a remote resource.

Two steps so links can be checked against every page: :func:`prepare` parses a page and
assigns heading ids (``<page id>--<slug>``); :func:`render` resolves links and produces the
HTML.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape
from typing import Any, Literal

from markdown_it import MarkdownIt
from markdown_it.token import Token

from local_ai_infra.docs_pdf.mermaid import Diagram
from local_ai_infra.docs_pdf.slug import Slugger, split_explicit_id

LinkKind = Literal["internal", "external", "text"]
WIDE_TABLE_COLUMNS = 5
"""Tables with more columns get a smaller font (class ``wide``); 8+ columns: ``wider``."""
_ALERT = re.compile(
    r"<blockquote>\n<p>\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(?:\n|</p>\n<p>)?",
)


@dataclass(frozen=True)
class Link:
    kind: LinkKind
    href: str = ""
    problem: str | None = None
    """Broken target (missing file or anchor), reported by ``--check``."""


@dataclass(frozen=True)
class Image:
    uri: str | None
    problem: str | None = None


@dataclass(frozen=True)
class Heading:
    level: int
    anchor: str
    """Full HTML id (``<page id>--<slug>``)."""
    slug: str
    text: str


@dataclass
class Prepared:
    page_id: str
    tokens: list[Token]
    headings: list[Heading]
    mermaid: list[str]

    @property
    def slugs(self) -> set[str]:
        return {h.slug for h in self.headings}

    @property
    def title(self) -> str | None:
        first = next((h for h in self.headings if h.level == 1), None)
        return first.text if first else None


@dataclass
class RenderContext:
    """What :func:`render` needs from the build: link, image and diagram resolution."""

    resolve_link: Callable[[str], Link]
    resolve_image: Callable[[str], Image]
    diagram: Callable[[str], Diagram]
    problems: list[str] = field(default_factory=list)
    mermaid_note: str = "Mermaid diagram shown as source"


def markdown() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    md.enable(["table", "strikethrough"])
    md.add_render_rule("fence", _fence)
    md.add_render_rule("code_block", _fence)
    md.add_render_rule("image", _image)
    md.add_render_rule("link_open", _link_open)
    md.add_render_rule("link_close", _link_close)
    md.add_render_rule("table_open", _table_open)
    return md


@functools.cache
def _md() -> MarkdownIt:
    return markdown()


def plain_text(inline: Token) -> str:
    """Heading text without markup (code spans keep their content)."""
    parts: list[str] = []
    for child in inline.children or []:
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
    return "".join(parts).strip()


def prepare(
    text: str, page_id: str, *, style: str = "github", slugger: Slugger | None = None
) -> Prepared:
    """Parse ``text`` and give each heading a unique id within ``page_id`` (a ``slugger``
    shared by several texts keeps their ids unique across them)."""
    tokens = _md().parse(text)
    slugger = slugger or Slugger(style=style)
    style = slugger.style
    headings: list[Heading] = []
    mermaid: list[str] = []
    for index, token in enumerate(tokens):
        if token.type == "fence" and _lang(token.info) == "mermaid":
            mermaid.append(token.content)
        if token.type != "heading_open":
            continue
        inline = tokens[index + 1]
        explicit = None
        if style == "guide":
            explicit = _strip_explicit_id(inline)
        title = plain_text(inline)
        slug = slugger.make(title, explicit)
        anchor = f"{page_id}--{slug}"
        token.attrSet("id", anchor)
        headings.append(Heading(int(token.tag[1]), anchor, slug, title))
    return Prepared(page_id, tokens, headings, mermaid)


def _strip_explicit_id(inline: Token) -> str | None:
    children = inline.children or []
    if not children or children[-1].type != "text":
        return None
    title, explicit = split_explicit_id(children[-1].content)
    if explicit is not None:
        children[-1].content = title
        inline.content = split_explicit_id(inline.content)[0]
    return explicit


def render(prepared: Prepared, context: RenderContext) -> str:
    """HTML of a prepared page; broken links and images are added to ``context.problems``."""
    for token in prepared.tokens:
        if token.type == "inline":
            _resolve_links(token.children or [], context)
    html = _md().renderer.render(prepared.tokens, _md().options, {"context": context})
    return _ALERT.sub(_alert, html)


def _resolve_links(children: list[Token], context: RenderContext) -> None:
    stack: list[Link] = []
    for child in children:
        if child.type == "link_open":
            link = context.resolve_link(str(child.attrGet("href") or ""))
            if link.problem:
                context.problems.append(link.problem)
            child.meta["link"] = link
            stack.append(link)
        elif child.type == "link_close" and stack:
            child.meta["link"] = stack.pop()


def _alert(match: re.Match[str]) -> str:
    kind = match.group(1).lower()
    return (
        f'<blockquote class="admonition {kind}">\n'
        f'<p class="admonition-title">{kind.capitalize()}</p>\n<p>'
    )


def _lang(info: str) -> str:
    return info.strip().split(maxsplit=1)[0].lower() if info.strip() else ""


def _context(env: Any) -> RenderContext:
    context = env["context"]
    assert isinstance(context, RenderContext)  # noqa: S101 - internal invariant
    return context


def _fence(_self: Any, tokens: list[Token], idx: int, _options: Any, env: Any) -> str:
    token = tokens[idx]
    lang = _lang(token.info)
    if lang == "mermaid":
        context = _context(env)
        diagram = context.diagram(token.content)
        if diagram.image is not None:
            return (
                f'<figure class="mermaid"><img src="{escape(diagram.image.as_uri(), quote=True)}"'
                f' alt="Mermaid diagram" style="width: {diagram.width:.0f}px"></figure>\n'
            )
        note = escape(f"{context.mermaid_note}: {diagram.error or 'not rendered'}")
        return (
            f'<div class="mermaid-fallback"><p class="note">{note}</p>'
            f"{highlight(token.content, 'text')}</div>\n"
        )
    return highlight(token.content, lang)


def highlight(code: str, lang: str) -> str:
    """``<pre>`` block, syntax-highlighted with Pygments when the lexer is known."""
    cls = f' class="language-{escape(lang, quote=True)}"' if lang else ""
    body = escape(code)
    try:
        from pygments import highlight as pyg_highlight  # noqa: PLC0415 - optional
        from pygments.formatters import HtmlFormatter  # noqa: PLC0415
        from pygments.lexers import get_lexer_by_name  # noqa: PLC0415
        from pygments.util import ClassNotFound  # noqa: PLC0415
    except ImportError:  # pragma: no cover - pygments comes with rich
        pass
    else:
        if lang and lang not in ("text", "txt", "plain"):
            try:
                lexer = get_lexer_by_name(lang)
            except ClassNotFound:
                pass
            else:
                formatter = HtmlFormatter(nowrap=True, noclasses=True, style="friendly")
                body = pyg_highlight(code, lexer, formatter)
    return f"<pre><code{cls}>{body}</code></pre>\n"


def _image(_self: Any, tokens: list[Token], idx: int, _options: Any, env: Any) -> str:
    token = tokens[idx]
    context = _context(env)
    alt = plain_text(token) if token.children else token.content
    image = context.resolve_image(str(token.attrGet("src") or ""))
    if image.problem:
        context.problems.append(image.problem)
    if image.uri is None:
        return f'<span class="missing-image">[{escape(alt or "image")}]</span>'
    return f'<img src="{escape(image.uri, quote=True)}" alt="{escape(alt, quote=True)}">'


def _link_open(_self: Any, tokens: list[Token], idx: int, _options: Any, _env: Any) -> str:
    link = tokens[idx].meta.get("link")
    if not isinstance(link, Link) or link.kind == "text":
        title = escape(str(tokens[idx].attrGet("href") or ""), quote=True)
        return f'<span class="unlinked" title="{title}">'
    return f'<a href="{escape(link.href, quote=True)}" class="{link.kind}">'


def _link_close(_self: Any, tokens: list[Token], idx: int, _options: Any, _env: Any) -> str:
    link = tokens[idx].meta.get("link")
    return "</span>" if not isinstance(link, Link) or link.kind == "text" else "</a>"


def _table_open(self: Any, tokens: list[Token], idx: int, options: Any, env: Any) -> str:
    columns = 0
    for token in tokens[idx + 1 :]:
        if token.type == "th_open":
            columns += 1
        elif token.type in ("thead_close", "tr_close"):
            break
    if columns >= WIDE_TABLE_COLUMNS + 3:
        tokens[idx].attrSet("class", "wide wider")
    elif columns >= WIDE_TABLE_COLUMNS:
        tokens[idx].attrSet("class", "wide")
    return str(self.renderToken(tokens, idx, options, env))


__all__ = [
    "Heading",
    "Image",
    "Link",
    "Prepared",
    "RenderContext",
    "highlight",
    "markdown",
    "plain_text",
    "prepare",
    "render",
]
