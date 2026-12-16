"""Which Markdown files go into the documentation PDF, in which order, grouped in parts.

Order, first rule that applies:

1. ``docs/pdf-order.txt`` (see :func:`parse_order_file`): parts and files, globs allowed;
2. else the docs index (``docs/README.md`` or ``docs/index.md``): files in the order of their
   first link, then the other files folder by folder.

In both cases a folder expanded by a glob (or by rule 2) lists its own ``README.md`` /
``index.md`` first, then the files that index links to, then the others by name. A file
found under ``docs/`` but placed nowhere is appended to an "Other documents" part and
reported, so a new document is never silently dropped.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

ORDER_FILE = "pdf-order.txt"
INDEX_NAMES = ("README.md", "index.md")
DEFAULT_EXCLUDES = ("**/node_modules/**", "**/.*/**", "manuals/**")
"""Never collected by the heuristic: dependencies, hidden folders, generated manuals."""
_LINK = re.compile(r"\]\(\s*<?([^)\s>#]+\.md)(?:#[^)\s>]*)?>?(?:\s+\"[^\"]*\")?\s*\)")
_PART = re.compile(r"^\[(.+)\]$")


@dataclass(frozen=True)
class Source:
    path: Path
    """Absolute, resolved path of the Markdown file."""
    part: str
    """Title of the part (outline level 1) the file belongs to."""


@dataclass
class Selection:
    sources: list[Source]
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class OrderEntry:
    part: str
    pattern: str
    optional: bool = False
    exclude: bool = False


def page_id(path: Path, root: Path) -> str:
    """Stable HTML id of a file: ``doc-`` + its path relative to ``root``, slugged."""
    if _inside(path, root):
        rel = path.relative_to(root).as_posix()
    elif _inside(path, root.parent):
        rel = "root/" + path.relative_to(root.parent).as_posix()
    else:
        rel = "ext/" + path.name
    rel = rel.removesuffix(".md")
    return "doc-" + re.sub(r"[^a-z0-9]+", "-", rel.lower()).strip("-")


def linked_markdown(index: Path) -> list[Path]:
    """Markdown files linked from ``index``, resolved, in order of first appearance."""
    found: list[Path] = []
    in_fence = False
    for line in index.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for target in _LINK.findall(line):
            if "://" in target:
                continue
            path = (index.parent / target).resolve()
            if path not in found:
                found.append(path)
    return found


def folder_order(folder: Path, files: Iterable[Path]) -> list[Path]:
    """``files`` of ``folder``: its index first, then in the index's link order, then by name."""
    pool = sorted(files)
    index = next((folder / n for n in INDEX_NAMES if (folder / n) in pool), None)
    ordered: list[Path] = []
    if index is not None:
        ordered.append(index)
        ordered += [p for p in linked_markdown(index) if p in pool and p not in ordered]
    ordered += [p for p in pool if p not in ordered]
    return ordered


def part_title(rel_folder: str) -> str:
    if rel_folder in ("", "."):
        return "Introduction"
    return rel_folder.split("/", maxsplit=1)[0].replace("-", " ").replace("_", " ").capitalize()


def parse_order_file(text: str) -> list[OrderEntry]:
    """Entries of ``pdf-order.txt``.

    * ``[Part title]`` starts a part;
    * ``path/to/file.md`` (relative to ``docs/``; ``../README.md`` reaches the repository
      root) places a file; a glob (``concepts/*.md``) places every match not placed by
      another line, folder index first;
    * a leading ``?`` marks an optional file (no warning when it does not exist yet);
    * a leading ``!`` excludes matches (``!manuals/**``);
    * ``#`` starts a comment.
    """
    part = "Documentation"
    entries: list[OrderEntry] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip() if not raw.lstrip().startswith("[") else raw.strip()
        if not line:
            continue
        if match := _PART.match(line):
            part = match.group(1).strip()
            continue
        optional = line.startswith("?")
        exclude = line.startswith("!")
        pattern = line.lstrip("?!").strip()
        entries.append(OrderEntry(part, pattern, optional=optional, exclude=exclude))
    return entries


def _matches(rel: str, patterns: Sequence[str]) -> bool:
    return any(
        fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(rel, p.removeprefix("**/")) for p in patterns
    )


def collect(docs: Path) -> list[Path]:
    """Every Markdown file under ``docs`` (resolved), default exclusions applied."""
    out = []
    for path in sorted(docs.rglob("*.md")):
        rel = path.relative_to(docs).as_posix()
        if _matches(rel, DEFAULT_EXCLUDES):
            continue
        out.append(path.resolve())
    return out


def _rel(path: Path, docs: Path) -> str:
    try:
        return path.relative_to(docs).as_posix()
    except ValueError:
        return Path("..", path.name).as_posix()


def select(
    docs: Path,
    *,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    order_text: str | None = None,
    order_name: str = ORDER_FILE,
    strict: bool = False,
) -> Selection:
    """Files of the PDF, in order. ``include`` / ``exclude`` are globs relative to ``docs``
    (``--include`` keeps only matching files). ``order_name`` is the order file under
    ``docs``; with ``strict`` only the files it places are kept (no "Other documents": a
    thematic PDF such as the AI knowledge book), and the file must exist."""
    docs = docs.resolve()
    if order_text is None:
        order_file = docs / order_name
        if order_file.is_file():
            order_text = order_file.read_text(encoding="utf-8")
        elif strict:
            return Selection([], errors=[f"{order_name} does not exist"])
    available = collect(docs)
    if order_text is not None:
        selection = _from_order(
            docs, available, parse_order_file(order_text), order_name=order_name, strict=strict
        )
    else:
        selection = _from_index(docs, available)
    kept = []
    for source in selection.sources:
        rel = _rel(source.path, docs)
        if include and not _matches(rel, include):
            continue
        if exclude and _matches(rel, exclude):
            continue
        kept.append(source)
    selection.sources = kept
    return selection


def _from_order(
    docs: Path,
    available: list[Path],
    entries: list[OrderEntry],
    *,
    order_name: str = ORDER_FILE,
    strict: bool = False,
) -> Selection:
    selection = Selection([])
    excluded = [e.pattern for e in entries if e.exclude]
    explicit = {
        (docs / e.pattern).resolve() for e in entries if not e.exclude and not _is_glob(e.pattern)
    }
    placed: list[Path] = []
    for entry in entries:
        if entry.exclude:
            continue
        if _is_glob(entry.pattern):
            matches = [
                p
                for p in available
                if fnmatch.fnmatch(_rel(p, docs), entry.pattern)
                and p not in explicit
                and p not in placed
                and not _matches(_rel(p, docs), excluded)
            ]
            by_folder: dict[Path, list[Path]] = {}
            for path in matches:
                by_folder.setdefault(path.parent, []).append(path)
            for folder in sorted(by_folder):
                for path in folder_order(folder, by_folder[folder]):
                    placed.append(path)
                    selection.sources.append(Source(path, entry.part))
            continue
        path = (docs / entry.pattern).resolve()
        if not path.is_file():
            if not entry.optional:
                selection.errors.append(f"{order_name}: {entry.pattern} does not exist")
            continue
        if not _inside(path, docs.parent):
            selection.errors.append(f"{order_name}: {entry.pattern} is outside the repository")
            continue
        if path not in placed:
            placed.append(path)
            selection.sources.append(Source(path, entry.part))
    if strict:
        return selection
    rest = [p for p in available if p not in placed and not _matches(_rel(p, docs), excluded)]
    for path in rest:
        selection.warnings.append(f"{_rel(path, docs)} is not placed by {order_name}")
        selection.sources.append(Source(path, "Other documents"))
    return selection


def _from_index(docs: Path, available: list[Path]) -> Selection:
    selection = Selection([])
    index = next((docs / n for n in INDEX_NAMES if (docs / n).is_file()), None)
    placed: list[Path] = []
    if index is not None:
        placed.append(index.resolve())
        placed += [p for p in linked_markdown(index) if p in available and p not in placed]
    by_folder: dict[Path, list[Path]] = {}
    for path in available:
        if path not in placed:
            by_folder.setdefault(path.parent, []).append(path)
    for folder in sorted(by_folder):
        placed += folder_order(folder, by_folder[folder])
    for path in placed:
        rel_folder = path.parent.relative_to(docs).as_posix() if _inside(path, docs) else ""
        selection.sources.append(Source(path, part_title(rel_folder)))
    return selection


def _is_glob(pattern: str) -> bool:
    return any(c in pattern for c in "*?[")


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


__all__ = [
    "ORDER_FILE",
    "OrderEntry",
    "Selection",
    "Source",
    "collect",
    "folder_order",
    "linked_markdown",
    "page_id",
    "parse_order_file",
    "select",
]
