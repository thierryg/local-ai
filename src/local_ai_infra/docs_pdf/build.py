"""Documentation PDF: select the Markdown files, render them, check links, write the PDF."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from urllib.parse import unquote, urlparse

from local_ai_infra import __version__
from local_ai_infra.docs_pdf import engine as engines
from local_ai_infra.docs_pdf.book import (
    Book,
    Chapter,
    build_date,
    git_commit,
    html_document,
    reproducible,
)
from local_ai_infra.docs_pdf.mermaid import MermaidRenderer, cache_dir
from local_ai_infra.docs_pdf.render import (
    Image,
    Link,
    Prepared,
    RenderContext,
    prepare,
    render,
)
from local_ai_infra.docs_pdf.sources import INDEX_NAMES, ORDER_FILE, Selection, page_id, select

DEFAULT_TITLE = "local-ai-infra documentation"
DEFAULT_SUBTITLE = "Installation, operation, architecture and research"
EXTERNAL_SCHEMES = ("http", "https", "mailto")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass
class Report:
    """Outcome of a build or a check."""

    name: str = "documentation"
    output: Path | None = None
    pages: int | None = None
    engine: str = ""
    mermaid_route: str = ""
    errors: list[str] = field(default_factory=list)
    """Broken links, anchors, images and missing files (``--check`` fails on them)."""
    warnings: list[str] = field(default_factory=list)
    documents: int = 0


@dataclass
class Page:
    path: Path
    part: str
    prepared: Prepared


def resolve_link(
    target: str,
    page: Path,
    pages: dict[Path, Page],
    repo: Path,
) -> Link:
    """Rewrite a Markdown link of ``page`` for the PDF.

    * ``http``, ``https``, ``mailto``: kept (clickable);
    * ``other.md`` / ``other.md#anchor`` / ``#anchor`` to a page of the PDF: internal anchor;
    * a folder with an index page in the PDF: that page;
    * an existing file that is not in the PDF: plain text (the path is in the tooltip);
    * anything else (missing file or anchor, other scheme): plain text and a problem.
    """
    raw = target.strip()
    if not raw:
        return Link("text", problem="empty link target")
    scheme = urlparse(raw).scheme.lower() if _SCHEME.match(raw) else ""
    if scheme in EXTERNAL_SCHEMES:
        return Link("external", raw)
    if scheme or raw.startswith("//"):
        return Link("text", problem=f"unsupported link scheme: {raw[:80]}")
    path_part, _, fragment = unquote(raw).partition("#")
    path_part = path_part.split("?", 1)[0]
    if not path_part:
        destination: Path | None = page
    else:
        candidate = (page.parent / path_part).resolve()
        destination = candidate
        if candidate.is_dir():
            destination = next(
                (candidate / n for n in INDEX_NAMES if (candidate / n).resolve() in pages),
                candidate,
            )
        destination = destination.resolve()
    assert destination is not None  # noqa: S101 - set on both branches
    if destination not in pages:
        if destination.exists():
            if not _inside(destination, repo):
                return Link("text", problem=f"link outside the repository: {path_part}")
            return Link("text")
        return Link("text", problem=f"missing file: {path_part}")
    target_page = pages[destination].prepared
    if not fragment:
        return Link("internal", f"#{target_page.page_id}")
    slugs = target_page.slugs
    for candidate_slug in (fragment, fragment.lower()):
        if candidate_slug in slugs:
            return Link("internal", f"#{target_page.page_id}--{candidate_slug}")
    where = path_part or "this page"
    return Link(
        "internal", f"#{target_page.page_id}", problem=f"missing anchor #{fragment} in {where}"
    )


def resolve_image(src: str, page: Path, roots: Sequence[Path]) -> Image:
    """A local image under ``roots`` (``file:`` URI); remote images are never fetched."""
    raw = unquote(src.strip())
    if _SCHEME.match(raw) or raw.startswith("//"):
        return Image(None, problem=f"remote or unsupported image not embedded: {raw[:80]}")
    path = (page.parent / raw.split("#", 1)[0]).resolve()
    if not any(_inside(path, root) for root in roots):
        return Image(None, problem=f"image outside the documentation: {raw}")
    if not path.is_file():
        return Image(None, problem=f"missing image: {raw}")
    return Image(path.as_uri())


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix() if _inside(path, root) else str(path)


@dataclass
class DocsOptions:
    docs: Path
    output: Path
    include: Sequence[str] = ()
    exclude: Sequence[str] = ()
    title: str = DEFAULT_TITLE
    mermaid: bool = True
    check: bool = False
    engine: str = "auto"
    mmdc: str | None = None
    subtitle: str = DEFAULT_SUBTITLE
    order: str = ORDER_FILE
    """Order file under ``docs``."""
    strict: bool = False
    """Keep only the files the order file places (thematic PDF)."""
    name: str = "documentation"


def load_pages(selection: Selection, docs: Path) -> dict[Path, Page]:
    pages: dict[Path, Page] = {}
    for source in selection.sources:
        text = source.path.read_text(encoding="utf-8")
        prepared = prepare(text, page_id(source.path, docs))
        pages[source.path] = Page(source.path, source.part, prepared)
    return pages


def render_pages(
    pages: dict[Path, Page],
    repo: Path,
    roots: Sequence[Path],
    diagram: MermaidRenderer,
    report: Report,
) -> list[Chapter]:
    chapters: list[Chapter] = []
    for path, page in pages.items():
        context = RenderContext(
            resolve_link=lambda t, p=path: resolve_link(t, p, pages, repo),  # type: ignore[misc]
            resolve_image=lambda s, p=path: resolve_image(s, p, roots),  # type: ignore[misc]
            diagram=diagram.get,
        )
        html = render(page.prepared, context)
        report.errors += [f"{_rel(path, repo)}: {problem}" for problem in context.problems]
        title = page.prepared.title or path.stem.replace("-", " ").capitalize()
        if page.prepared.title is None:
            html = f'<h1 id="{page.prepared.page_id}--title">{escape(title)}</h1>\n{html}'
        chapters.append(Chapter(page.prepared.page_id, title, html, page.prepared.headings,
                                part=page.part))  # fmt: skip
    return chapters


def write_pdf(
    html: str,
    output: Path,
    *,
    roots: Sequence[Path],
    engine: str,
    base: Path,
) -> str:
    """Render ``html`` with the chosen engine; returns the engine used."""
    chosen = engines.choose(engine)
    output.parent.mkdir(parents=True, exist_ok=True)
    identifier = hashlib.sha256(html.encode()).hexdigest()[:32].encode()
    if chosen == "weasyprint":
        engines.render_weasyprint(html, output, roots=roots, base=base, identifier=identifier)
    else:
        engines.render_chromium(html, output, roots=roots)
    return chosen


def count_pages(path: Path) -> int | None:
    try:
        from pypdf import PdfReader  # noqa: PLC0415 - optional (docs extra)
    except ImportError:
        return None
    return len(PdfReader(path).pages)


def build_docs(
    options: DocsOptions,
    *,
    mermaid_factory: Callable[[bool, str | None], MermaidRenderer] | None = None,
) -> Report:
    """Build (or with ``options.check`` only check) the documentation PDF."""
    docs = options.docs.resolve()
    repo = docs.parent
    report = Report(name=options.name)
    if not docs.is_dir():
        report.errors.append(f"{docs} is not a directory")
        return report
    selection = select(
        docs,
        include=options.include,
        exclude=options.exclude,
        order_name=options.order,
        strict=options.strict,
    )
    report.errors += selection.errors
    report.warnings += selection.warnings
    pages = load_pages(selection, docs)
    report.documents = len(pages)
    if not pages:
        report.errors.append("no Markdown file selected")
        return report
    factory = mermaid_factory or default_mermaid
    diagram = factory(options.mermaid, options.mmdc)
    report.mermaid_route = diagram.route
    if options.check:
        diagram.unavailable = "not rendered by --check"
    else:
        diagram.prepare(s for page in pages.values() for s in page.prepared.mermaid)
    roots = [docs, diagram.cache]
    chapters = render_pages(pages, repo, roots, diagram, report)
    if options.check:
        return report
    created = build_date()
    commit = git_commit(repo)
    cover = [("Version", __version__), ("Date", created.date().isoformat())]
    if commit:
        cover.append(("Commit", commit))
    book = Book(
        title=options.title,
        subtitle=options.subtitle,
        chapters=chapters,
        cover_lines=cover,
        created=created if reproducible() else None,
    )
    html = html_document(book)
    report.engine = write_pdf(html, options.output, roots=roots, engine=options.engine, base=docs)
    report.output = options.output
    report.pages = count_pages(options.output)
    return report


def default_mermaid(enabled: bool, mmdc: str | None) -> MermaidRenderer:
    from local_ai_infra.docs_pdf.mermaid import find_browser, find_mmdc  # noqa: PLC0415

    return MermaidRenderer(
        enabled=enabled, mmdc=find_mmdc(mmdc), browser=find_browser(), cache=cache_dir()
    )


__all__ = [
    "DEFAULT_TITLE",
    "DocsOptions",
    "Page",
    "Report",
    "build_docs",
    "count_pages",
    "default_mermaid",
    "load_pages",
    "render_pages",
    "resolve_image",
    "resolve_link",
    "write_pdf",
]
