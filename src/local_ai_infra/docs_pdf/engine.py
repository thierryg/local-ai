"""HTML to PDF engines: WeasyPrint (primary), headless Chromium (fallback).

WeasyPrint implements CSS Paged Media: page numbers in the table of contents
(``target-counter``), running headers (``string-set``), PDF bookmarks from headings
(``bookmark-level``) and internal links. Its URL fetcher is replaced by
:class:`LocalFetcher`: only ``file:`` URLs under the allowed folders are read, every other
URL fails, so the build never touches the network.

Chromium (``--headless --print-to-pdf``) is the fallback when WeasyPrint or Pango is
missing: images are inlined as ``data:`` URIs, the browser runs with a dead proxy, outline
comes from ``--generate-pdf-document-outline``; the table of contents has no page numbers
and the running header has no chapter title (Chromium supports neither ``target-counter``
nor ``string-set``).
"""

from __future__ import annotations

import base64
import mimetypes
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from local_ai_infra.docs_pdf.mermaid import find_browser

ENGINES = ("auto", "weasyprint", "chromium")
INSTALL_HELP = """\
No PDF engine is available. Install one of them:

  WeasyPrint (recommended; Python package + the Pango system library):
    uv pip install -p .venv -e '.[docs]'
    Debian / Ubuntu:  sudo apt install libpango-1.0-0 libpangoft2-1.0-0 \\
                        fonts-noto-cjk fonts-liberation
    Fedora / RHEL:    sudo dnf install pango google-noto-sans-cjk-fonts liberation-sans-fonts
    Arch Linux:       sudo pacman -S pango noto-fonts-cjk ttf-liberation
    openSUSE:         sudo zypper install libpango-1_0-0 noto-sans-cjk-fonts liberation-fonts

  Chromium (fallback, fewer features: no page numbers in the table of contents):
    Debian / Ubuntu:  sudo apt install chromium   (or Google Chrome from its signed repository)
    Fedora / RHEL:    sudo dnf install chromium
    Arch Linux:       sudo pacman -S chromium
    or point $CHROME at a Chromium-family binary.

See docs/development/documentation-pdf.md."""
_SRC = re.compile(r'src="(file://[^"]+)"')


class EngineError(RuntimeError):
    """No usable engine, or the engine failed."""


def weasyprint_available() -> str | None:
    """``None`` when WeasyPrint imports (Pango found), else the reason."""
    try:
        import weasyprint  # noqa: F401, PLC0415 - optional dependency
    except ImportError as exc:
        return f"WeasyPrint is not installed ({exc})"
    except OSError as exc:  # Pango or another native library is missing
        return f"WeasyPrint cannot load its system libraries ({exc})"
    return None


def choose(name: str = "auto") -> str:
    """Engine to use: ``weasyprint`` or ``chromium``; :class:`EngineError` when none works."""
    if name not in ENGINES:
        raise EngineError(f"unknown engine {name!r} (choose from {', '.join(ENGINES)})")
    if name in ("auto", "weasyprint"):
        reason = weasyprint_available()
        if reason is None:
            return "weasyprint"
        if name == "weasyprint":
            raise EngineError(f"{reason}\n\n{INSTALL_HELP}")
    if find_browser() is not None:
        return "chromium"
    raise EngineError(INSTALL_HELP)


def _inside(path: Path, roots: Sequence[Path]) -> bool:
    for root in roots:
        try:
            path.relative_to(root)
        except ValueError:
            continue
        return True
    return False


def local_path(url: str, roots: Sequence[Path]) -> Path | None:
    """The file of a ``file:`` URL when it lies under one of ``roots``, else ``None``."""
    parsed = urlparse(url)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return None
    path = Path(unquote(parsed.path)).resolve()
    return path if _inside(path, roots) and path.is_file() else None


def make_fetcher(roots: Sequence[Path]) -> Any:
    """WeasyPrint URL fetcher restricted to files under ``roots`` (no network, no data:)."""
    from weasyprint.urls import URLFetcher  # noqa: PLC0415 - optional dependency

    class LocalFetcher(URLFetcher):  # type: ignore[misc]
        def fetch(self, url: str, headers: Any = None) -> Any:
            if local_path(url, roots) is None:
                raise ValueError(f"blocked resource outside the documentation: {url[:120]}")
            return super().fetch(url, headers)

    return LocalFetcher(allowed_protocols=["file"], allow_redirects=False)


def render_weasyprint(
    html: str, output: Path, *, roots: Sequence[Path], base: Path, identifier: bytes
) -> None:
    import weasyprint  # noqa: PLC0415 - optional dependency

    document = weasyprint.HTML(
        string=html, base_url=base.as_uri() + "/", url_fetcher=make_fetcher(roots)
    )
    document.write_pdf(output, pdf_identifier=identifier, optimize_images=True)


def inline_images(html: str, roots: Sequence[Path]) -> str:
    """Replace ``src="file://..."`` by ``data:`` URIs (blocked files become empty)."""

    def repl(match: re.Match[str]) -> str:
        path = local_path(match.group(1), roots)
        if path is None:
            return 'src=""'
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        data = base64.b64encode(path.read_bytes()).decode()
        return f'src="data:{kind};base64,{data}"'

    return _SRC.sub(repl, html)


def render_chromium(
    html: str,
    output: Path,
    *,
    roots: Sequence[Path],
    browser: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    browser = browser or find_browser()
    if browser is None:
        raise EngineError(INSTALL_HELP)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Not in /tmp: the snap Chromium cannot read it. Not hidden: same reason.
    with tempfile.TemporaryDirectory(prefix="pdf-build-", dir=output.parent) as tmp:
        page = Path(tmp) / "book.html"
        page.write_text(inline_images(html, roots), encoding="utf-8")
        target = Path(tmp) / "book.pdf"
        done = run(
            [
                str(browser),
                "--headless",
                "--disable-gpu",
                "--no-first-run",
                "--disable-background-networking",
                "--proxy-server=http://127.0.0.1:9",
                "--proxy-bypass-list=<-loopback>",
                f"--user-data-dir={tmp}/profile",
                "--no-pdf-header-footer",
                "--generate-pdf-document-outline",
                f"--print-to-pdf={target}",
                page.as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        if done.returncode != 0 or not target.is_file():
            raise EngineError(f"Chromium failed ({done.returncode}): {done.stderr[-500:]}")
        shutil.move(str(target), output)


__all__ = [
    "ENGINES",
    "INSTALL_HELP",
    "EngineError",
    "choose",
    "inline_images",
    "local_path",
    "make_fetcher",
    "render_chromium",
    "render_weasyprint",
    "weasyprint_available",
]
