"""Escaping-first Markdown renderer: subset, anchors, and an XSS battery."""

from __future__ import annotations

import re

import pytest

from local_ai_infra.core.markdown import render_markdown, slugify, toc


def test_block_subset() -> None:
    html = render_markdown(
        "# Title\n\nPara one\nline two\n\n- a\n- b\n\n1. x\n2. y\n\n"
        "| A | B |\n|---|:-:|\n| 1 | 2 |\n\n```sh\necho hi\n```\n"
    )
    assert '<h1 id="title">Title</h1>' in html
    assert "<p>Para one<br>\nline two</p>" in html
    assert "<ul><li>a</li><li>b</li></ul>" in html
    assert "<ol><li>x</li><li>y</li></ol>" in html
    assert '<th scope="col">A</th>' in html
    assert "<td>2</td>" in html
    assert '<pre><code class="language-sh">echo hi</code></pre>' in html


def test_inline_subset() -> None:
    html = render_markdown("**b** *e* `c` [t](https://example.org/x) [r](/admin/guide) [a](#top)")
    assert "<strong>b</strong>" in html
    assert "<em>e</em>" in html
    assert "<code>c</code>" in html
    assert '<a href="https://example.org/x" rel="noopener noreferrer">t</a>' in html
    assert '<a href="/admin/guide">r</a>' in html
    assert '<a href="#top">a</a>' in html


def test_heading_ids_and_toc_are_stable() -> None:
    text = "# A b\n## Same\n## Same\n```\n# not a heading\n```\n#### Deep `x`"
    assert toc(text) == [(1, "a-b", "A b"), (2, "same", "Same"), (2, "same-1", "Same"),
                         (4, "deep-x", "Deep `x`")]  # fmt: skip
    html = render_markdown(text)
    for _, anchor, _ in toc(text):
        assert f'id="{anchor}"' in html
    assert "id=" not in render_markdown("# A", heading_ids=False)
    assert slugify("!!!") == "section"


def test_unterminated_fence_runs_to_the_end() -> None:
    assert render_markdown("```\n<b>x") == "<pre><code>&lt;b&gt;x</code></pre>"


XSS = [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    '<a href="javascript:alert(1)">x</a>',
    "[x](javascript:alert(1))",
    "[x](JavaScript:alert(1))",
    "[x](data:text/html;base64,PHNjcmlwdD4=)",
    "[x](vbscript:msgbox)",
    "[x](//evil.example/)",
    "[x](&#106;avascript:alert(1))",
    '[x](https://ok.example/"onmouseover="alert(1))',
    "[x](https://ok.example/'onmouseover='alert(1))",
    "[<img src=x onerror=alert(1)>](https://ok.example/)",
    '[" onclick="alert(1)](/path)',
    "**<svg onload=alert(1)>**",
    "*<iframe src=//evil>*",
    "`<script>`",
    "```\n</code></pre><script>alert(1)</script>\n```",
    "```html onload=alert(1)\n<b>\n```",
    "# <script>alert(1)</script>",
    "| <script> | b |\n|---|---|\n| <img onerror=x> | c |",
    "&lt;script&gt; &amp; &#x3C;script&#x3E;",
    "- <style>body{}</style>\n- x",
    "\x00<script>\x00",
]


@pytest.mark.parametrize("source", XSS)
def test_xss_battery(source: str) -> None:
    html = render_markdown(source)
    assert "<script" not in html.lower()
    assert "<img" not in html.lower()
    assert "<svg" not in html.lower()
    assert "<iframe" not in html.lower()
    assert "<style" not in html.lower()
    assert re.search(r"<[a-z]+[^>]*\son[a-z]+=", html, re.IGNORECASE) is None
    for href in re.findall(r'href="([^"]*)"', html):
        assert href.startswith(("https://", "http://", "/", "#")), href
        assert not href.startswith("//"), href
        assert not set(href) & {'"', "'", "<"}, href
    # Only the markup this module builds may appear.
    tags = set(re.findall(r"</?([a-z0-9]+)", html))
    assert tags <= {"p", "br", "h1", "h2", "h3", "h4", "ul", "ol", "li", "pre", "code",
                    "strong", "em", "a", "table", "thead", "tbody", "tr", "th", "td"}  # fmt: skip


def test_entities_are_shown_literally() -> None:
    assert render_markdown("&lt;b&gt;") == "<p>&amp;lt;b&amp;gt;</p>"
