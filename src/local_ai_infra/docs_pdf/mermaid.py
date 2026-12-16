"""Mermaid diagrams: rendered to PNG by mermaid-cli (``mmdc``), else shown as source.

Route: ``mmdc`` (Node.js + a Chromium-family browser driven by puppeteer) renders every
diagram of a build in **one** browser session (a Markdown batch file); when a batch fails
(one invalid diagram fails the whole batch), it is split in two and retried, down to single
diagrams, so only the broken ones fall back. A diagram that cannot be rendered is shown as
its Mermaid source with a note: a diagram never fails the build.

The browser runs with a dead proxy (``127.0.0.1:9``), so nothing is fetched from the
network. PNG images are cached by content hash under ``$XDG_CACHE_HOME/local-ai-infra/
docs-pdf/mermaid`` (key: source, mermaid-cli version and rendering settings).

``mmdc`` is looked up in this order: ``--mmdc``, ``$MMDC``, ``PATH``, then the per-user
install documented in ``docs/development/documentation-pdf.md``
(``~/.local/share/local-ai-infra/mermaid-cli/node_modules/.bin/mmdc``).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

MERMAID_CLI_VERSION = "12.2.0"
"""Version documented and tested (``npm install @mermaid-js/mermaid-cli@12.2.0``)."""
USER_INSTALL = Path("~/.local/share/local-ai-infra/mermaid-cli/node_modules/.bin/mmdc")
SCALE = 2
"""Device pixel ratio of the PNG images (printed at half their pixel size)."""
_CONFIG = {
    "theme": "default",
    "themeVariables": {
        "fontFamily": "Liberation Sans, DejaVu Sans, Noto Sans CJK JP, sans-serif",
    },
}
_BROWSER_ARGS = [
    "--proxy-server=http://127.0.0.1:9",  # offline: any network request fails at once
    "--proxy-bypass-list=<-loopback>",
    "--disable-background-networking",
    "--no-first-run",
]
BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")

Run = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class Diagram:
    """A rendered diagram (``image`` set) or the reason it was not rendered."""

    image: Path | None = None
    width: float = 0.0
    """Width in CSS pixels (PNG width divided by :data:`SCALE`)."""
    height: float = 0.0
    error: str | None = None


def png_size(path: Path) -> tuple[int, int]:
    """``(width, height)`` in pixels from the PNG ``IHDR`` chunk."""
    with path.open("rb") as handle:
        head = handle.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} is not a PNG file")
    width, height = struct.unpack(">II", head[16:24])
    return int(width), int(height)


def find_browser() -> Path | None:
    """A Chromium-family browser: ``$PUPPETEER_EXECUTABLE_PATH``, ``$CHROME``, then ``PATH``.

    Snap packages come last: their confinement hides ``/tmp`` from the browser."""
    for variable in ("PUPPETEER_EXECUTABLE_PATH", "CHROME"):
        value = os.environ.get(variable)
        if value and Path(value).is_file():
            return Path(value)
    found = [shutil.which(name) for name in BROWSERS]
    paths = [Path(p) for p in found if p]
    paths.sort(key=lambda p: str(p.resolve()).startswith("/snap/"))
    return paths[0] if paths else None


def _find_node() -> str | None:
    node = os.environ.get("NODE") or shutil.which("node")
    if node:
        return node
    nvm = Path("~/.nvm/versions/node").expanduser()
    candidates = sorted(nvm.glob("v*/bin/node"), key=lambda p: _version_key(p.parent.parent.name))
    return str(candidates[-1]) if candidates else None


def _version_key(name: str) -> tuple[int, ...]:
    parts = name.lstrip("v").split(".")
    return tuple(int(p) if p.isdigit() else 0 for p in parts)


def find_mmdc(explicit: str | None = None) -> list[str] | None:
    """Command prefix running mermaid-cli, or ``None`` when it is not installed.

    ``mmdc`` is a Node.js script: it is started with an explicit ``node`` (``$NODE``,
    ``PATH`` or the newest ``~/.nvm`` version) so ``make`` works without nvm in ``PATH``."""
    candidates = [explicit, os.environ.get("MMDC"), shutil.which("mmdc"), str(USER_INSTALL)]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        if not path.is_file():
            continue
        script = path.resolve()
        with script.open("rb") as handle:
            first = handle.readline()
        if first.startswith(b"#!") and b"node" in first:
            node = _find_node()
            return [node, str(script)] if node else None
        return [str(script)]
    return None


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path("~/.cache").expanduser())
    return Path(base) / "local-ai-infra" / "docs-pdf" / "mermaid"


class MermaidRenderer:
    """Renders the diagrams of a build (call :meth:`prepare` once, then :meth:`get`)."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        mmdc: Sequence[str] | None = None,
        browser: Path | None = None,
        cache: Path | None = None,
        run: Run = subprocess.run,
        timeout: float = 600.0,
    ) -> None:
        self.command = list(mmdc) if mmdc else None
        self.browser = browser
        self.cache = cache or cache_dir()
        self._run = run
        self._timeout = timeout
        self._results: dict[str, Diagram] = {}
        if not enabled:
            self.unavailable: str | None = "disabled (--no-mermaid)"
        elif self.command is None:
            self.unavailable = "mermaid-cli (mmdc) not found"
        elif self.browser is None:
            self.unavailable = "no Chromium-family browser found for mermaid-cli"
        else:
            self.unavailable = None

    @property
    def route(self) -> str:
        if self.unavailable:
            return f"Mermaid source shown as code ({self.unavailable})"
        return f"mermaid-cli PNG ({' '.join(self.command or [])}; browser {self.browser})"

    def key(self, source: str) -> str:
        material = json.dumps([source, MERMAID_CLI_VERSION, SCALE, _CONFIG], sort_keys=True)
        return hashlib.sha256(material.encode()).hexdigest()

    def get(self, source: str) -> Diagram:
        """The diagram of ``source`` (rendered on demand when :meth:`prepare` missed it)."""
        if self.unavailable:
            return Diagram(error=self.unavailable)
        if source not in self._results:
            self.prepare([source])
        return self._results[source]

    def prepare(self, sources: Iterable[str]) -> None:
        """Render every diagram not cached yet, in as few mermaid-cli runs as possible."""
        if self.unavailable:
            return
        todo: list[str] = []
        for source in dict.fromkeys(sources):
            cached = self.cache / f"{self.key(source)}.png"
            if cached.is_file():
                self._results[source] = _diagram(cached)
            else:
                todo.append(source)
        if not todo:
            return
        self.cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mermaid-") as tmp:
            self._group(Path(tmp), todo)

    def _group(self, work: Path, todo: list[str]) -> None:
        """One batch; on failure split it in two (a broken diagram costs ~2 log2(n) runs)."""
        if len(todo) == 1:
            self._single(work, todo[0])
            return
        if self._batch(work, todo):
            return
        half = len(todo) // 2
        self._group(work, todo[:half])
        self._group(work, todo[half:])

    def _base_args(self, work: Path) -> list[str]:
        config = work / "config.json"
        config.write_text(json.dumps(_CONFIG), encoding="utf-8")
        puppeteer = work / "puppeteer.json"
        puppeteer.write_text(
            json.dumps({"executablePath": str(self.browser), "args": _BROWSER_ARGS}),
            encoding="utf-8",
        )
        args = ["-c", str(config), "-p", str(puppeteer)]
        return [*args, "-e", "png", "-s", str(SCALE), "-b", "white", "-q"]

    def _call(self, work: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        return self._run(
            [*(self.command or []), *self._base_args(work), *args],
            capture_output=True,
            text=True,
            timeout=self._timeout,
            check=False,
        )

    def _batch(self, work: Path, todo: list[str]) -> bool:
        source_md = work / "batch.md"
        fences = [f"```mermaid\n{source.rstrip()}\n```\n" for source in todo]
        source_md.write_text("\n".join(fences), encoding="utf-8")
        out_dir = Path(tempfile.mkdtemp(prefix="batch-", dir=work))
        try:
            done = self._call(work, ["-i", str(source_md), "-o", str(out_dir / "out.md")])
        except (OSError, subprocess.TimeoutExpired):
            return False
        images = [out_dir / f"out-{n}.png" for n in range(1, len(todo) + 1)]
        if done.returncode != 0 or not all(image.is_file() for image in images):
            return False
        for source, image in zip(todo, images, strict=True):
            self._store(source, image)
        return True

    def _single(self, work: Path, source: str) -> None:
        name = self.key(source)
        source_file = work / f"{name}.mmd"
        source_file.write_text(source, encoding="utf-8")
        image = work / f"{name}.png"
        try:
            done = self._call(work, ["-i", str(source_file), "-o", str(image)])
        except (OSError, subprocess.TimeoutExpired) as exc:
            self._results[source] = Diagram(error=f"mermaid-cli failed: {exc}")
            return
        if done.returncode != 0 or not image.is_file():
            self._results[source] = Diagram(error=_first_error(done.stderr))
            return
        self._store(source, image)

    def _store(self, source: str, image: Path) -> None:
        cached = self.cache / f"{self.key(source)}.png"
        shutil.copyfile(image, cached)
        self._results[source] = _diagram(cached)


def _diagram(path: Path) -> Diagram:
    try:
        width, height = png_size(path)
    except (OSError, ValueError) as exc:
        return Diagram(error=str(exc))
    return Diagram(image=path, width=width / SCALE, height=height / SCALE)


def _first_error(stderr: str) -> str:
    """First two lines of mermaid-cli's error (the message and the offending text)."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()][:2]
    if not lines:
        return "mermaid-cli failed without a message"
    return "mermaid-cli: " + " ".join(lines)[:240]


__all__ = [
    "MERMAID_CLI_VERSION",
    "Diagram",
    "MermaidRenderer",
    "cache_dir",
    "find_browser",
    "find_mmdc",
    "png_size",
]
