"""Small, escaping-first Markdown renderer (standard library only).

Used for packaged documents such as the console's admin guide. Every text fragment is
HTML-escaped **before** any markup is added, and the only markup produced is built by this
module, so no raw HTML, event handler or script can come through.

Supported subset:

* ATX headings ``#`` to ``####`` (stable ``id`` slugs, see :func:`toc`; an optional trailing
  ``{#id}`` sets the slug source, so a translated heading keeps the English anchor);
* paragraphs, bullet (``-``, ``*``, ``+``) and numbered (``1.``) lists, one level;
* fenced code blocks (```` ``` ```` or ``~~~``; an unterminated fence runs to the end);
* inline code, ``**bold**``, ``*emphasis*``;
* links ``[text](target)`` to ``http(s)://`` URLs, relative paths and ``#anchors``; any
  other target (``javascript:``, ``data:``, ``//host``...) is rendered as plain text.
  Absolute links get ``rel="noopener noreferrer"``;
* simple pipe tables (header row, ``---`` separator row, body rows).
"""

from __future__ import annotations

import re
from html import escape

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([A-Za-z0-9_+.#-]{0,32})")
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_BULLET = re.compile(r"^\s{0,3}[-*+]\s+(.*)$")
_NUMBERED = re.compile(r"^\s{0,3}\d{1,3}[.)]\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\[\]\n]{1,200})\]\(([^()\s]{1,500})\)")
_BOLD = re.compile(r"\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*")
_EM = re.compile(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])")
_ABSOLUTE = re.compile(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s\"'<>\\`]*)?$")
_RELATIVE = re.compile(r"^(?![A-Za-z][A-Za-z0-9+.-]*:)(?!//)[A-Za-z0-9_./#?=&%~+-]+$")
_PLACEHOLDER = re.compile(r"\x00(\d+)\x00")


_EXPLICIT_ID = re.compile(r"\s*\{#([a-z0-9][a-z0-9-]{0,63})\}$")


def _split_id(title: str) -> tuple[str, str]:
    """``(title, anchor source)``: a heading may end with ``{#id}`` to keep the anchor of the
    English text in a translation (``## Double authentification {#two-factor}``)."""
    match = _EXPLICIT_ID.search(title)
    if match is None:
        return title, title
    return title[: match.start()], match.group(1)


def slugify(title: str) -> str:
    """Stable anchor id: lowercase ASCII words joined by ``-`` (``section`` when empty)."""
    plain = _CODE_SPAN.sub(r"\1", title)
    plain = _LINK.sub(r"\1", plain).replace("*", "")
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return slug or "section"


def _safe_target(target: str) -> str | None:
    if _ABSOLUTE.match(target):
        return target
    if _RELATIVE.match(target):
        return target
    return None


def _inline(text: str) -> str:
    """Escape ``text`` and apply the inline subset (code, links, bold, emphasis)."""
    saved: list[str] = []

    def keep(html: str) -> str:
        saved.append(html)
        return f"\x00{len(saved) - 1}\x00"

    text = text.replace("\x00", "")

    def code(match: re.Match[str]) -> str:
        return keep(f"<code>{escape(match.group(1))}</code>")

    def link(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        safe = _safe_target(target)
        if safe is None:
            return keep(escape(match.group(0)))
        rel = ' rel="noopener noreferrer"' if safe.startswith(("http://", "https://")) else ""
        inner = _emphasis(escape(_CODE_SPAN.sub(r"\1", label)))
        return keep(f'<a href="{escape(safe, quote=True)}"{rel}>{inner}</a>')

    text = _CODE_SPAN.sub(code, text)
    text = _LINK.sub(link, text)
    html = _emphasis(escape(text))
    while _PLACEHOLDER.search(html):
        html = _PLACEHOLDER.sub(lambda m: saved[int(m.group(1))], html)
    return html


def _emphasis(html: str) -> str:
    html = _BOLD.sub(r"<strong>\1</strong>", html)
    return _EM.sub(r"<em>\1</em>", html)


def _cells(line: str) -> list[str]:
    row = line.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|"):
        row = row[:-1]
    return [cell.strip() for cell in row.split("|")]


class _Ids:
    def __init__(self) -> None:
        self.seen: dict[str, int] = {}

    def make(self, title: str) -> str:
        base = slugify(title)
        count = self.seen.get(base, 0)
        self.seen[base] = count + 1
        return base if count == 0 else f"{base}-{count}"


def _headings(text: str) -> list[tuple[int, str, str]]:
    ids = _Ids()
    found: list[tuple[int, str, str]] = []
    fence: str | None = None
    for line in text.splitlines():
        opening = _FENCE.match(line)
        if fence is not None:
            if line.strip().startswith(fence):
                fence = None
            continue
        if opening:
            fence = opening.group(1)[:3]
            continue
        heading = _HEADING.match(line)
        if heading:
            title, source = _split_id(heading.group(2))
            found.append((len(heading.group(1)), ids.make(source), title))
    return found


def toc(text: str) -> list[tuple[int, str, str]]:
    """``(level, id, title)`` of every heading, ids as produced by :func:`render_markdown`.

    ``title`` is the raw Markdown text: escape it before display."""
    return _headings(text)


def render_markdown(text: str, *, heading_ids: bool = True) -> str:  # noqa: PLR0915 - one block parser
    """Render ``text`` to safe HTML (see the module docstring for the subset)."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ids = _Ids()
    out: list[str] = []
    paragraph: list[str] = []
    items: list[str] = []
    list_tag = ""

    def flush_paragraph() -> None:
        if paragraph:
            out.append("<p>" + "<br>\n".join(_inline(p) for p in paragraph) + "</p>")
            paragraph.clear()

    def flush_list() -> None:
        nonlocal list_tag
        if items:
            body = "".join(f"<li>{_inline(item)}</li>" for item in items)
            out.append(f"<{list_tag}>{body}</{list_tag}>")
            items.clear()
        list_tag = ""

    def flush() -> None:
        flush_paragraph()
        flush_list()

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            marker = fence.group(1)[:3]
            lang = fence.group(2) or ""
            body: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(marker):
                body.append(lines[i])
                i += 1
            i += 1  # closing fence (or end of text)
            cls = f' class="language-{escape(lang, quote=True)}"' if lang else ""
            out.append(f"<pre><code{cls}>{escape(chr(10).join(body))}</code></pre>")
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            level, (title, source) = len(heading.group(1)), _split_id(heading.group(2))
            anchor = f' id="{ids.make(source)}"' if heading_ids else ""
            out.append(f"<h{level}{anchor}>{_inline(title)}</h{level}>")
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            flush()
            head = _cells(line)
            rows: list[list[str]] = []
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            html = ["<table><thead><tr>"]
            html += [f'<th scope="col">{_inline(c)}</th>' for c in head]
            html.append("</tr></thead><tbody>")
            for row in rows:
                cells = (row + [""] * len(head))[: len(head)]
                html.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in cells) + "</tr>")
            html.append("</tbody></table>")
            out.append("".join(html))
            continue
        bullet, numbered = _BULLET.match(line), _NUMBERED.match(line)
        if bullet or numbered:
            flush_paragraph()
            tag = "ul" if bullet else "ol"
            if list_tag and list_tag != tag:
                flush_list()
            list_tag = tag
            match = bullet or numbered
            items.append(match.group(1) if match else "")
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        if items and line.startswith((" ", "\t")):
            items[-1] += " " + line.strip()  # continuation of a list item
            i += 1
            continue
        flush_list()
        paragraph.append(line.strip())
        i += 1
    flush()
    return "\n".join(out)


__all__ = ["render_markdown", "slugify", "toc"]
