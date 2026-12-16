"""Documentation to PDF: ordering, anchors, links, sanitizing, Mermaid fallback, engines,
manuals, and one real rendering (skipped without WeasyPrint)."""

from __future__ import annotations

import importlib.util
import io
import subprocess
from pathlib import Path
from typing import Any

import pytest

from local_ai_infra.docs_pdf import engine as engines
from local_ai_infra.docs_pdf import manuals
from local_ai_infra.docs_pdf.book import Book, Chapter, html_document
from local_ai_infra.docs_pdf.build import DocsOptions, build_docs, resolve_image, resolve_link
from local_ai_infra.docs_pdf.cli import main
from local_ai_infra.docs_pdf.mermaid import Diagram, MermaidRenderer, png_size
from local_ai_infra.docs_pdf.render import Image, Link, RenderContext, prepare, render
from local_ai_infra.docs_pdf.slug import Slugger, github_slug, split_explicit_id
from local_ai_infra.docs_pdf.sources import page_id, parse_order_file, select

PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000064000000320806000000"
    "4f9a5d6a0000000d49444154789c636001000000050001a5f645400000000049454e44ae426082"
)  # header says 100 x 50


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def no_diagram(_source: str) -> Diagram:
    return Diagram(error="disabled")


def html_of(text: str, **context: Any) -> str:
    ctx = RenderContext(
        resolve_link=context.get("link", lambda t: Link("external", t)),
        resolve_image=context.get("image", lambda _s: Image(None, problem="no image")),
        diagram=context.get("diagram", no_diagram),
    )
    return render(prepare(text, "p"), ctx)


# -- anchors ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Hello, World!", "hello-world"),
        ("API v1 (beta)", "api-v1-beta"),
        ("3.1 The two file formats", "31-the-two-file-formats"),
        ("Русский язык", "русский-язык"),
        ("繁體中文 support", "繁體中文-support"),
        ("snake_case and dash-case", "snake_case-and-dash-case"),
        ("Q&A: what's new?", "qa-whats-new"),
    ],
)
def test_github_slug(title: str, slug: str) -> None:
    assert github_slug(title) == slug


def test_github_duplicates_follow_github_slugger() -> None:
    slugger = Slugger()
    assert [slugger.make(t) for t in ("A", "A", "A-1", "A")] == ["a", "a-1", "a-1-1", "a-2"]


def test_guide_slugs_keep_the_explicit_english_id() -> None:
    assert split_explicit_id("Double authentification {#two-factor}") == (
        "Double authentification",
        "two-factor",
    )
    prepared = prepare("# Titre\n\n## Double authentification {#two-factor}\n", "g", style="guide")
    assert [h.slug for h in prepared.headings] == ["titre", "two-factor"]
    assert prepared.headings[1].text == "Double authentification"


def test_heading_ids_use_code_text_and_page_prefix() -> None:
    prepared = prepare("# The `local-ai tune` command\n", "doc-x")
    assert prepared.headings[0].anchor == "doc-x--the-local-ai-tune-command"
    assert prepared.title == "The local-ai tune command"


# -- ordering --------------------------------------------------------------------------------
def test_heuristic_follows_the_index_then_folders(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write(docs, "index.md", "# Map\n[b](b/two.md) [a](a/one.md)\n")
    write(docs, "a/one.md", "# One\n")
    write(docs, "a/zeta.md", "# Zeta\n")
    write(docs, "b/two.md", "# Two\n")
    write(docs, "c/README.md", "# C\n[y](y.md) [x](x.md)\n")
    write(docs, "c/x.md", "# X\n")
    write(docs, "c/y.md", "# Y\n")
    names = [s.path.relative_to(docs).as_posix() for s in select(docs, order_text=None).sources]
    assert names == [
        "index.md", "b/two.md", "a/one.md", "a/zeta.md", "c/README.md", "c/y.md", "c/x.md",
    ]  # fmt: skip


def test_order_file(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write(tmp_path, "README.md", "# Project\n")
    for rel in ("index.md", "c/a.md", "c/b.md", "c/glossary.md", "stray.md", "manuals/README.md"):
        write(docs, rel, f"# {rel}\n")
    order = (
        "# comment\n[Intro]\n../README.md\nindex.md\n[Concepts]\nc/*.md\n"
        "[Appendix]\n?c/glossary.md\n?c/later.md\nmissing.md\n!stray.md\n"
    )
    selection = select(docs, order_text=order)
    placed = [(s.part, s.path.name) for s in selection.sources]
    assert placed == [
        ("Intro", "README.md"), ("Intro", "index.md"), ("Concepts", "a.md"),
        ("Concepts", "b.md"), ("Appendix", "glossary.md"),
    ]  # fmt: skip
    assert selection.errors == ["pdf-order.txt: missing.md does not exist"]
    assert selection.warnings == []  # stray.md excluded, manuals/ excluded by default


def test_unplaced_file_is_appended_and_reported(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write(docs, "index.md", "# I\n")
    write(docs, "new.md", "# New\n")
    selection = select(docs, order_text="[Intro]\nindex.md\n")
    assert selection.sources[-1].part == "Other documents"
    assert selection.warnings == ["new.md is not placed by pdf-order.txt"]


def test_strict_order_keeps_only_placed_files(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    for rel in ("c/a.md", "c/b.md", "other.md"):
        write(docs, rel, f"# {rel}\n")
    write(docs, "book.txt", "[Concepts]\nc/*.md\nmissing.md\n")
    selection = select(docs, order_name="book.txt", strict=True)
    assert [s.path.name for s in selection.sources] == ["a.md", "b.md"]
    assert selection.warnings == []  # other.md is simply not in this book
    assert selection.errors == ["book.txt: missing.md does not exist"]
    missing = select(docs, order_name="nope.txt", strict=True)
    assert missing.sources == []
    assert missing.errors == ["nope.txt does not exist"]


def test_knowledge_book_cli(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write(docs, "index.md", "# I\n[a](c/a.md)\n")
    write(docs, "c/a.md", "# A\n[back](../index.md) [gone](gone.md)\n")
    out = io.StringIO()
    assert main(["knowledge", "--check", "--docs", str(docs)], out=out) == 1
    assert "pdf-knowledge.txt does not exist" in out.getvalue()
    write(docs, "pdf-knowledge.txt", "[Concepts]\nc/a.md\n")
    out = io.StringIO()
    assert main(["knowledge", "--check", "--docs", str(docs)], out=out) == 1
    text = out.getvalue()
    assert "missing file: gone.md" in text  # broken link reported
    assert "index.md" not in text  # a page outside the book is printed as text, not an error
    assert "AI knowledge: 1 documents checked" in text
    write(docs, "c/gone.md", "# Gone\n")
    assert main(["knowledge", "--check", "--docs", str(docs)], out=io.StringIO()) == 0


def test_include_exclude(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    for rel in ("a/one.md", "a/two.md", "b/three.md"):
        write(docs, rel, "# t\n")
    kept = select(docs, include=["a/*"], exclude=["*two.md"], order_text=None).sources
    assert [s.path.name for s in kept] == ["one.md"]


def test_order_file_parsing() -> None:
    entries = parse_order_file("[Part # one]\n?x.md  # note\n!y/**\n")
    assert [(e.part, e.pattern, e.optional, e.exclude) for e in entries] == [
        ("Part # one", "x.md", True, False),
        ("Part # one", "y/**", False, True),
    ]


def test_page_ids_are_unique_for_root_files(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    assert page_id(docs / "README.md", docs) == "doc-readme"
    assert page_id(tmp_path / "README.md", docs) == "doc-root-readme"
    assert page_id(docs / "architecture" / "overview.md", docs) == "doc-architecture-overview"


# -- links and images ------------------------------------------------------------------------
@pytest.fixture
def site(tmp_path: Path) -> dict[str, Any]:
    docs = tmp_path / "docs"
    a = write(docs, "a.md", "# A\n## Sub part\n")
    b = write(docs, "sub/b.md", "# B\n## Русский\n")
    write(docs, "sub/README.md", "# Sub index\n")
    write(tmp_path, "PROGRESS.md", "# Progress\n")
    from local_ai_infra.docs_pdf.build import Page  # noqa: PLC0415

    pages = {
        p.resolve(): Page(p.resolve(), "P", prepare(p.read_text(), page_id(p, docs)))
        for p in (a, b, docs / "sub" / "README.md")
    }
    return {"root": tmp_path, "docs": docs, "a": a.resolve(), "b": b.resolve(), "pages": pages}


def test_link_rewriting(site: dict[str, Any]) -> None:
    def res(target: str, page: str = "a") -> Link:
        return resolve_link(target, site[page], site["pages"], site["root"])

    assert res("https://example.org/x") == Link("external", "https://example.org/x")
    assert res("mailto:ops@example.org").kind == "external"
    assert res("sub/b.md") == Link("internal", "#doc-sub-b")
    assert res("sub/b.md#%D1%80%D1%83%D1%81%D1%81%D0%BA%D0%B8%D0%B9") == Link(
        "internal", "#doc-sub-b--русский"
    )
    assert res("#sub-part") == Link("internal", "#doc-a--sub-part")
    assert res("../a.md#Sub-Part", page="b") == Link("internal", "#doc-a--sub-part")
    assert res("sub/") == Link("internal", "#doc-sub-readme")
    assert res("../PROGRESS.md") == Link("text")  # exists, not in the PDF
    missing = res("nope.md")
    assert missing.kind == "text"
    assert missing.problem == "missing file: nope.md"
    assert res("sub/b.md#nowhere").problem == "missing anchor #nowhere in sub/b.md"
    assert res("javascript:alert(1)").kind == "text"
    assert res("//evil.example/x").kind == "text"


def test_images_are_local_only(site: dict[str, Any]) -> None:
    docs = site["docs"]
    (docs / "img.png").write_bytes(PNG_1x1)
    ok = resolve_image("img.png", site["a"], [docs])
    assert ok.uri == (docs / "img.png").resolve().as_uri()
    assert resolve_image("https://example.org/x.png", site["a"], [docs]).uri is None
    assert resolve_image("../PROGRESS.md", site["a"], [docs]).problem is not None
    assert resolve_image("none.png", site["a"], [docs]).problem == "missing image: none.png"


# -- HTML ------------------------------------------------------------------------------------
def test_raw_html_is_escaped() -> None:
    html = html_of(
        '<script>alert(1)</script>\n\nText <img src=x onerror="alert(2)"> and '
        "[x](javascript:alert(3))\n"
    )
    assert "<script" not in html
    assert "<img" not in html
    assert "&lt;script&gt;" in html
    assert 'href="javascript' not in html


def test_unresolved_links_become_text_with_problem() -> None:
    problems: list[str] = []
    ctx = RenderContext(
        resolve_link=lambda _t: Link("text", problem="missing file: x.md"),
        resolve_image=lambda _s: Image(None),
        diagram=no_diagram,
        problems=problems,
    )
    html = render(prepare("[label](x.md)\n", "p"), ctx)
    assert '<span class="unlinked" title="x.md">label</span>' in html
    assert problems == ["missing file: x.md"]


def test_tables_get_a_width_class() -> None:
    narrow = html_of("| a | b |\n|---|---|\n| 1 | 2 |\n")
    wide = html_of("| a | b | c | d | e |\n|---|---|---|---|---|\n| 1 | 2 | 3 | 4 | 5 |\n")
    wider = html_of("|" + " x |" * 9 + "\n|" + "---|" * 9 + "\n|" + " 1 |" * 9 + "\n")
    assert "<table>" in narrow
    assert '<table class="wide">' in wide
    assert '<table class="wide wider">' in wider


def test_code_blocks_are_escaped_and_highlighted() -> None:
    html = html_of("```python\nx = '<b>'\n```\n\n```unknown-lang\n<i>\n```\n")
    assert '<pre><code class="language-python">' in html
    assert "<b>" not in html.replace("<pre>", "")
    assert "&lt;i&gt;" in html


def test_github_alerts_become_admonitions() -> None:
    html = html_of("> [!WARNING]\n> Back up first.\n")
    assert '<blockquote class="admonition warning">' in html
    assert "Back up first." in html


def test_mermaid_fallback_shows_the_source() -> None:
    html = html_of('```mermaid\nflowchart LR\n  A-->B["<x>"]\n```\n')
    assert 'class="mermaid-fallback"' in html
    assert "Mermaid diagram shown as source: disabled" in html
    assert "A--&gt;B[&quot;&lt;x&gt;&quot;]" in html


def test_mermaid_image_is_used(tmp_path: Path) -> None:
    image = tmp_path / "d.png"
    image.write_bytes(PNG_1x1)
    html = html_of(
        "```mermaid\nflowchart LR\n```\n",
        diagram=lambda _s: Diagram(image=image, width=50, height=25),
    )
    assert f'<img src="{image.as_uri()}"' in html
    assert "width: 50px" in html


def test_book_structure() -> None:
    chapter = Chapter("doc-a", "A <b>", "<h1>A</h1>", [], part="Intro")
    html = html_document(Book(title='T "q"', chapters=[chapter], cover_lines=[("Version", "1")]))
    assert '<section class="part" id="part-1">' in html
    assert 'data-title="A &lt;b&gt;"' in html
    assert 'content: "T \\"q\\""' in html  # running header, CSS-escaped
    assert '<a href="#doc-a">A &lt;b&gt;</a>' in html
    assert "<script" not in html


# -- Mermaid renderer ------------------------------------------------------------------------
class FakeMmdc:
    """Records calls; writes PNGs unless the input contains ``BROKEN``."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        source = Path(argv[argv.index("-i") + 1])
        output = Path(argv[argv.index("-o") + 1])
        text = source.read_text()
        if "BROKEN" in text:
            return subprocess.CompletedProcess(
                argv, 1, "", "Error: Parse error on line 2:\n...a; b\n"
            )
        if source.suffix == ".md":
            for n in range(1, text.count("```mermaid") + 1):
                (output.parent / f"out-{n}.png").write_bytes(PNG_1x1)
        else:
            output.write_bytes(PNG_1x1)
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_mermaid_batch_then_cache(tmp_path: Path) -> None:
    fake = FakeMmdc()
    renderer = MermaidRenderer(mmdc=["mmdc"], browser=Path("/bin/true"), cache=tmp_path, run=fake)
    renderer.prepare(["graph A", "graph B", "graph A"])
    assert len(fake.calls) == 1  # one batch for both diagrams
    assert "--proxy-server" not in " ".join(fake.calls[0])  # browser flags go in the config
    diagram = renderer.get("graph B")
    assert diagram.image is not None
    assert (diagram.width, diagram.height) == (50, 25)
    again = MermaidRenderer(mmdc=["mmdc"], browser=Path("/bin/true"), cache=tmp_path, run=fake)
    again.prepare(["graph A", "graph B"])
    assert len(fake.calls) == 1  # served from the cache


def test_mermaid_broken_diagram_falls_back_alone(tmp_path: Path) -> None:
    fake = FakeMmdc()
    renderer = MermaidRenderer(mmdc=["mmdc"], browser=Path("/bin/true"), cache=tmp_path, run=fake)
    renderer.prepare(["graph OK", "BROKEN"])
    assert len(fake.calls) == 3  # failed batch, then one call per half
    fake.calls.clear()
    sources = [f"graph {n}" for n in range(8)] + ["BROKEN"]
    MermaidRenderer(
        mmdc=["mmdc"], browser=Path("/bin/true"), cache=tmp_path / "c", run=fake
    ).prepare(sources)
    assert len(fake.calls) == 9  # 9 = 4 ok + 5; 5 = 2 ok + 3; 3 = 1 + 2; 2 = 1 + BROKEN
    assert renderer.get("graph OK").image is not None
    broken = renderer.get("BROKEN")
    assert broken.image is None
    assert broken.error == "mermaid-cli: Error: Parse error on line 2: ...a; b"


def test_mermaid_unavailable_routes() -> None:
    assert MermaidRenderer(enabled=False).get("x").error == "disabled (--no-mermaid)"
    assert MermaidRenderer(mmdc=None, browser=Path("/x")).unavailable == (
        "mermaid-cli (mmdc) not found"
    )
    no_browser = MermaidRenderer(mmdc=["mmdc"], browser=None)
    assert "Mermaid source shown as code" in no_browser.route


def test_png_size(tmp_path: Path) -> None:
    path = tmp_path / "x.png"
    path.write_bytes(PNG_1x1)
    assert png_size(path) == (100, 50)
    path.write_bytes(b"GIF89a")
    with pytest.raises(ValueError, match="not a PNG"):
        png_size(path)


# -- engines ---------------------------------------------------------------------------------
def test_missing_engine_lists_what_to_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engines, "weasyprint_available", lambda: "WeasyPrint is not installed")
    monkeypatch.setattr(engines, "find_browser", lambda: None)
    with pytest.raises(engines.EngineError) as caught:
        engines.choose("auto")
    message = str(caught.value)
    for hint in ("apt install", "dnf install", "pacman -S", "zypper install", ".[docs]"):
        assert hint in message
    with pytest.raises(engines.EngineError, match="not installed"):
        engines.choose("weasyprint")


def test_chromium_is_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engines, "weasyprint_available", lambda: "missing")
    monkeypatch.setattr(engines, "find_browser", lambda: Path("/usr/bin/chromium"))
    assert engines.choose("auto") == "chromium"


def test_fetcher_scope(tmp_path: Path) -> None:
    inside = write(tmp_path, "docs/x.png", "x")
    outside = write(tmp_path, "secret.txt", "x")
    roots = [(tmp_path / "docs").resolve()]
    assert engines.local_path(inside.resolve().as_uri(), roots) == inside.resolve()
    assert engines.local_path(outside.resolve().as_uri(), roots) is None
    assert engines.local_path("https://example.org/x.png", roots) is None
    assert engines.local_path("file://host/etc/passwd", roots) is None
    html = engines.inline_images(
        f'<img src="{inside.resolve().as_uri()}"><img src="{outside.resolve().as_uri()}">', roots
    )
    assert 'src="data:image/png;base64,eA=="' in html
    assert 'src=""' in html


def test_chromium_command_is_offline(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def fake(argv: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        target = next(a for a in argv if a.startswith("--print-to-pdf=")).split("=", 1)[1]
        Path(target).write_bytes(b"%PDF-1.7")
        return subprocess.CompletedProcess(argv, 0, "", "")

    output = tmp_path / "out" / "x.pdf"
    engines.render_chromium("<p>x</p>", output, roots=[], browser=Path("/c"), run=fake)
    assert output.read_bytes() == b"%PDF-1.7"
    assert "--proxy-server=http://127.0.0.1:9" in seen[0]
    assert not list(output.parent.glob("pdf-build-*"))  # temporary folder removed


# -- check mode and CLI ----------------------------------------------------------------------
def test_check_reports_broken_links(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    write(docs, "index.md", "# I\n[ok](a.md#x) [bad](a.md#y) [gone](gone.md)\n")
    write(docs, "a.md", "# A\n## X\n")
    report = build_docs(DocsOptions(docs=docs, output=tmp_path / "o.pdf", check=True))
    assert report.errors == [
        "docs/index.md: missing anchor #y in a.md",
        "docs/index.md: missing file: gone.md",
    ]
    assert not (tmp_path / "o.pdf").exists()
    out = io.StringIO()
    assert main(["--check", "--docs", str(docs)], out=out) == 1
    assert "missing file: gone.md" in out.getvalue()
    write(docs, "gone.md", "# Gone\n")
    (docs / "index.md").write_text("# I\n[ok](a.md#x) [gone](gone.md)\n")
    assert main(["docs", "--check", "--docs", str(docs)], out=io.StringIO()) == 0


def test_cli_reports_missing_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docs = tmp_path / "docs"
    write(docs, "index.md", "# I\n")
    monkeypatch.setattr(engines, "weasyprint_available", lambda: "missing")
    monkeypatch.setattr(engines, "find_browser", lambda: None)
    out = io.StringIO()
    assert main(["--docs", str(docs), "--no-mermaid"], out=out) == 2
    assert "No PDF engine is available" in out.getvalue()


# -- manuals ---------------------------------------------------------------------------------
needs_web = pytest.mark.skipif(
    importlib.util.find_spec("fastapi") is None, reason="the guides need the web extra"
)


@needs_web
def test_manual_languages() -> None:
    assert manuals.languages("admin") == ["en", "fr"]
    user = manuals.languages("user")
    assert len(user) == 12
    assert user[0] == "en"
    assert {"ja", "ko", "zh-Hant", "ru"} <= set(user)


@needs_web
def test_admin_order_follows_the_console() -> None:
    from local_ai_infra.webadmin.guide_view import SECTIONS  # noqa: PLC0415

    pages = manuals.guide_pages("admin", "fr")
    assert [p.name for p in pages] == [name for name, _ in SECTIONS]
    assert all(p.path.parent.name == "fr" for p in pages if p.language == "fr")


@needs_web
def test_user_order_follows_the_chat_and_falls_back() -> None:
    pages = manuals.guide_pages("user", "ja")
    names = [p.name for p in pages]
    assert names == sorted(names)
    assert names[0] == "01-first-login"
    assert manuals.guide_pages("user", "en")[0].language == "en"


@needs_web
def test_conditions_keep_every_block_like_the_chat_with_all_flags() -> None:
    from local_ai_infra.webchat.guide import select as chat_select  # noqa: PLC0415

    text = (
        "Intro\n<!-- if builtin -->\nBuilt in\n<!-- endif -->\n<!-- if thirdparty -->\n"
        "Third\n<!-- if openwebui -->\nOWUI\n<!-- endif -->\n<!-- endif -->\nEnd\n"
    )
    marked = manuals.mark_conditions(text)
    stripped = [ln for ln in marked.splitlines() if ln and not ln.startswith("%%")]
    every_flag = frozenset(manuals.CONDITION_LABELS)
    assert stripped == [ln for ln in chat_select(text, every_flag).splitlines() if ln]
    html = html_of(marked)
    framed = manuals.apply_conditions(html, "fr")
    assert framed.count('<div class="conditional">') == 3
    assert framed.count("</div>") == 3
    assert "Open WebUI (Activé)" in framed
    assert "%%" not in framed


def test_conditions_degrade_to_notes_inside_blocks() -> None:
    html = "<ul><li>%%IF:mfa%% text %%ENDIF%%</li></ul>"
    out = manuals.apply_conditions(html, "en")
    assert out == (
        '<ul><li><span class="condition">Two-factor authentication (Enabled)</span> text </li></ul>'
    )


def test_guide_links() -> None:
    first = prepare("# Getting started\n## First steps\n", "ch-getting-started", style="guide")
    two = prepare("# Two-factor\n## Recovery codes\n", "ch-two-factor", style="guide")
    chapters = {"getting-started": first, "two-factor": two}

    def res(target: str, kind: manuals.Kind = "admin") -> Link:
        return manuals.resolve_guide_link(target, kind=kind, chapter=first, chapters=chapters)

    assert res("/admin/guide/two-factor") == Link("internal", "#ch-two-factor")
    assert res("/admin/guide/two-factor#recovery-codes") == Link(
        "internal", "#ch-two-factor--recovery-codes"
    )
    assert res("#first-steps") == Link("internal", "#ch-getting-started--first-steps")
    assert res("/admin/guide/unknown").problem == "unknown guide section: /admin/guide/unknown"
    assert res("/_auth/account") == Link("text")
    assert res("#recovery-codes", "user") == Link("internal", "#ch-two-factor--recovery-codes")
    assert res("https://example.org").kind == "external"


@needs_web
def test_packaged_guides_have_no_broken_links(tmp_path: Path) -> None:
    reports = manuals.build_manuals(tmp_path, check=True)
    assert len(reports) == 14  # admin en, fr + user in 12 languages
    assert [e for r in reports for e in r.errors] == []
    assert not list(tmp_path.iterdir())


@needs_web
def test_unknown_language_is_an_error(tmp_path: Path) -> None:
    reports = manuals.build_manuals(tmp_path, kinds=["user"], langs=["xx"], check=True)
    assert reports[0].errors == ["unknown language 'xx'"]


# -- real rendering --------------------------------------------------------------------------
def test_render_small_book(tmp_path: Path) -> None:
    if engines.weasyprint_available() is not None:
        pytest.skip("WeasyPrint (docs extra) is not installed")
    pypdf = pytest.importorskip("pypdf")
    docs = tmp_path / "docs"
    write(docs, "index.md", "# Map\n\nRead [the guide](guide/one.md#setup).\n")
    write(
        docs,
        "guide/one.md",
        "# Guide one\n\n## Setup\n\nLanguages: 繁體中文, Русский, 日本語.\n\n"
        "```mermaid\nflowchart LR\n  A-->B\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n",
    )
    write(docs, "guide/two.md", "# Guide two\n\n```sh\n" + "x" * 400 + "\n```\n")
    output = tmp_path / "out.pdf"
    report = build_docs(
        DocsOptions(docs=docs, output=output, mermaid=False, engine="weasyprint", title="Small")
    )
    assert report.errors == []
    assert report.engine == "weasyprint"
    reader = pypdf.PdfReader(output)
    assert len(reader.pages) == report.pages
    assert report.pages is not None
    assert report.pages >= 6  # cover, contents, part, three chapters
    titles: list[str] = []

    def walk(items: list[Any]) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item)
            else:
                titles.append(item.title)

    walk(reader.outline)
    assert {"Contents", "Map", "Guide one", "Setup", "Guide two"} <= set(titles)
    text = "".join(page.extract_text() for page in reader.pages)
    assert "繁體中文" in text
    assert "Русский" in text
    assert "Mermaid diagram shown as source" in text
    links = [
        annot.get_object().get("/A", {}).get("/URI")
        for page in reader.pages
        for annot in page.get("/Annots") or []
    ]
    assert all(uri is None for uri in links)  # internal links only, nothing remote
