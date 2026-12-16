"""Safe Markdown rendering (server side, no JavaScript renderer, no dependency).

Input is untrusted (model output) or packaged (the user guide). Every text fragment is
HTML-escaped **first**; only a small Markdown subset is then turned into markup built by
this module:

* fenced code blocks (```` ```lang ````; an unterminated fence runs to the end);
* ATX headings (``#`` to ``####``) with stable ``id`` anchors (for a table of contents);
* bullet (``-``, ``*``) and numbered (``1.``) lists, one level;
* paragraphs (blank line) and line breaks;
* inline code (`` `x` ``), bold (``**x**``);
* links ``[text](target)`` **only** when the caller allows them (``links=True``, used for the
  packaged guide) and only to same-site paths (``/...``), in-page anchors (``#...``) or
  ``https://`` URLs; any other target is shown as plain text.

No raw HTML, image, ``javascript:`` URL or event handler can be produced: a model answering
``<img src=x onerror=...>`` shows that text literally. Chat messages are rendered with
``links=False`` (a model must not be able to plant a phishing link).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from markupsafe import Markup, escape

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([A-Za-z0-9_+.#-]{0,32})?.*$")
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_BULLET = re.compile(r"^\s{0,3}[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^\s{0,3}\d{1,3}[.)]\s+(.*)$")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_LINK = re.compile(r"\[([^\]\n]{1,200})\]\(([^)\s]{1,500})\)")
_SAFE_TARGET = re.compile(r"^(/(?!/)[^\s\"'<>\\]*|#[A-Za-z0-9_-]+|https://[^\s\"'<>\\]+)$")


@dataclass
class Rendered:
    html: Markup
    toc: list[tuple[int, str, str]] = field(default_factory=list)
    """``(level, anchor, text)`` of each heading, in order."""


def slug(text: str) -> str:
    """Heading anchor, always ``h-...`` so rendered content can never clobber an element id
    of the page itself (``id="content"`` in a model answer would shadow the composer)."""
    value = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return "h-" + (value[:64] or "section")


def _inline(text: str, links: bool) -> str:
    """Escape ``text`` then apply the inline subset (input is never re-parsed as HTML)."""
    out: list[str] = []
    last = 0
    for match in _INLINE_CODE.finditer(text):
        out.append(_spans(text[last : match.start()], links))
        out.append(f"<code>{escape(match.group(1))}</code>")
        last = match.end()
    out.append(_spans(text[last:], links))
    return "".join(out)


def _spans(text: str, links: bool) -> str:
    if not links:
        return _bold(str(escape(text)))
    out: list[str] = []
    last = 0
    for match in _LINK.finditer(text):
        out.append(_bold(str(escape(text[last : match.start()]))))
        label, target = match.group(1), match.group(2)
        if _SAFE_TARGET.match(target):
            rel = ' rel="noopener noreferrer"' if target.startswith("https://") else ""
            out.append(f'<a href="{escape(target)}"{rel}>{_bold(str(escape(label)))}</a>')
        else:
            out.append(_bold(str(escape(match.group(0)))))
        last = match.end()
    out.append(_bold(str(escape(text[last:]))))
    return "".join(out)


def _bold(escaped: str) -> str:
    return _BOLD.sub(r"<strong>\1</strong>", escaped)


def _blocks(lines: list[str], links: bool, toc: list[tuple[int, str, str]]) -> list[str]:
    """Headings, lists and paragraphs of a fence-free run of lines."""
    html: list[str] = []
    para: list[str] = []
    items: list[str] = []
    kind = ""

    def flush_para() -> None:
        if para:
            html.append("<p>" + "<br>\n".join(para) + "</p>")
            para.clear()

    def flush_list() -> None:
        nonlocal kind
        if items:
            html.append(f"<{kind}>" + "".join(f"<li>{i}</li>" for i in items) + f"</{kind}>")
            items.clear()
        kind = ""

    for line in lines:
        heading = _HEADING.match(line)
        bullet = _BULLET.match(line)
        numbered = None if bullet else _NUMBERED.match(line)
        if heading:
            flush_para()
            flush_list()
            level = len(heading.group(1))
            text = heading.group(2)
            anchor = slug(text)
            used = {a for _, a, _ in toc}
            suffix = 2
            base = anchor
            while anchor in used:
                anchor, suffix = f"{base}-{suffix}", suffix + 1
            toc.append((level, anchor, text))
            html.append(f'<h{level + 1} id="{anchor}">{_inline(text, links)}</h{level + 1}>')
        elif bullet or numbered:
            flush_para()
            wanted = "ul" if bullet else "ol"
            if kind and kind != wanted:
                flush_list()
            kind = wanted
            match = bullet or numbered
            items.append(_inline(match.group(1) if match else line, links))
        elif not line.strip():
            flush_para()
            flush_list()
        elif items and line.startswith(("  ", "\t")):
            items[-1] += " " + _inline(line.strip(), links)  # continuation of a list item
        else:
            flush_list()
            para.append(_inline(line, links))
    flush_para()
    flush_list()
    return html


def render_document(text: str, *, links: bool = False) -> Rendered:
    """HTML (escaped, see module docstring) and the table of contents of ``text``."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    html: list[str] = []
    prose: list[str] = []
    toc: list[tuple[int, str, str]] = []
    i = 0
    while i < len(lines):
        match = _FENCE.match(lines[i])
        if match is None:
            prose.append(lines[i])
            i += 1
            continue
        html += _blocks(prose, links, toc)
        prose = []
        fence = match.group(1)
        lang = match.group(2) or ""
        body: list[str] = []
        i += 1
        while i < len(lines) and not lines[i].strip().startswith(fence):
            body.append(lines[i])
            i += 1
        i += 1  # closing fence (or end of text)
        cls = f' class="language-{escape(lang)}"' if lang else ""
        label = f'<span class="lang">{escape(lang)}</span>' if lang else ""
        code = escape("\n".join(body))
        html.append(f'<div class="code">{label}<pre><code{cls}>{code}</code></pre></div>')
    html += _blocks(prose, links, toc)
    return Rendered(Markup("\n".join(html)), toc)  # noqa: S704 - every fragment is escaped


def render_markdown(text: str) -> Markup:
    """HTML of a chat message (no links)."""
    return render_document(text, links=False).html
