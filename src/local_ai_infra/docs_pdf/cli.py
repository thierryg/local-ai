"""Command line of ``scripts/docs_to_pdf.py`` (``make docs-pdf``).

    docs_to_pdf.py [docs] [--docs docs] [--output docs/local-ai-documentation.pdf]
                   [--include GLOB] [--exclude GLOB] [--title TITLE] [--no-mermaid] [--check]
    docs_to_pdf.py manuals [--kind admin|user] [--lang CODE] [--output-dir docs/manuals]
    docs_to_pdf.py knowledge [--output docs/local-ai-ai-knowledge.pdf]
                   (AI knowledge book: how LLMs, VLMs and other models work)
    docs_to_pdf.py all     (documentation PDF, AI knowledge book and every manual)

Exit status: 0 success; 1 ``--check`` found broken links, anchors or missing files (or the
build found none to render); 2 no PDF engine or invalid usage.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from local_ai_infra.docs_pdf.build import DEFAULT_TITLE, DocsOptions, Report, build_docs
from local_ai_infra.docs_pdf.engine import ENGINES, EngineError

COMMANDS = ("docs", "knowledge", "manuals", "all")
DEFAULT_OUTPUT = "local-ai-documentation.pdf"
KNOWLEDGE_OUTPUT = "local-ai-ai-knowledge.pdf"
KNOWLEDGE_ORDER = "pdf-knowledge.txt"
KNOWLEDGE_TITLE = "How AI models work"
KNOWLEDGE_SUBTITLE = (
    "LLMs, VLMs and other models: concepts, architecture, parameters, training, "
    "inference, hardware, licenses and security"
)


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--docs", type=Path, default=Path("docs"), help="docs folder")
    parser.add_argument(
        "--no-mermaid",
        action="store_true",
        help="show Mermaid diagrams as source (do not run mermaid-cli)",
    )
    parser.add_argument(
        "--check", action="store_true", help="check links, anchors and files without rendering"
    )
    parser.add_argument("--engine", choices=ENGINES, default="auto",
                        help="PDF engine (default: WeasyPrint, else Chromium)")  # fmt: skip


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="docs_to_pdf.py", description="Convert the Markdown documentation to PDF."
    )
    sub = top.add_subparsers(dest="command")
    docs = sub.add_parser("docs", help="documentation PDF (default command)")
    _common(docs)
    docs.add_argument("--output", type=Path, help=f"PDF file (default: <docs>/{DEFAULT_OUTPUT})")
    docs.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="keep only files matching GLOB (relative to --docs; repeatable)",
    )
    docs.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                      help="drop files matching GLOB (repeatable)")  # fmt: skip
    docs.add_argument("--title", default=DEFAULT_TITLE)
    docs.add_argument("--mmdc", help="mermaid-cli executable (default: $MMDC, PATH, user install)")
    knowledge = sub.add_parser(
        "knowledge", help=f"AI knowledge book (files placed by <docs>/{KNOWLEDGE_ORDER})"
    )
    _common(knowledge)
    knowledge.add_argument("--output", type=Path,
                           help=f"PDF file (default: <docs>/{KNOWLEDGE_OUTPUT})")  # fmt: skip
    knowledge.add_argument("--mmdc", help="mermaid-cli executable")
    for name in ("manuals", "all"):
        summary = "admin and user manuals" if name == "manuals" else "PDF and manuals"
        manuals = sub.add_parser(name, help=summary)
        _common(manuals)
        manuals.add_argument("--kind", action="append", choices=("admin", "user"), default=[],
                             help="manual to build (repeatable; default: both)")  # fmt: skip
        manuals.add_argument("--lang", action="append", default=[], metavar="CODE",
                             help="language code (repeatable; default: all)")  # fmt: skip
        manuals.add_argument("--output-dir", type=Path,
                             help="folder of the manuals (default: <docs>/manuals)")  # fmt: skip
    return top


def _print_report(name: str, report: Report, out: TextIO) -> None:
    for warning in report.warnings:
        print(f"warning: {warning}", file=out)
    for error in report.errors:
        print(f"{'error' if not report.output else 'warning'}: {error}", file=out)
    if report.output is not None:
        size = report.output.stat().st_size
        pages = f"{report.pages} pages, " if report.pages is not None else ""
        print(f"{name}: {report.output} ({pages}{size / 1_048_576:.1f} MiB, "
              f"{report.documents} documents, engine {report.engine})", file=out)  # fmt: skip
    else:
        print(f"{name}: {report.documents} documents checked, {len(report.errors)} problem(s)",
              file=out)  # fmt: skip
    if report.mermaid_route:
        print(f"  mermaid: {report.mermaid_route}", file=out)


def main(argv: Sequence[str] | None = None, out: TextIO = sys.stdout) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list or args_list[0] not in (*COMMANDS, "-h", "--help"):
        args_list.insert(0, "docs")
    args = parser().parse_args(args_list)
    reports: list[tuple[str, Report]] = []
    try:
        if args.command in ("docs", "all"):
            output = getattr(args, "output", None) or args.docs / DEFAULT_OUTPUT
            options = DocsOptions(
                docs=args.docs,
                output=output,
                include=getattr(args, "include", []),
                exclude=getattr(args, "exclude", []),
                title=getattr(args, "title", DEFAULT_TITLE),
                mermaid=not args.no_mermaid,
                check=args.check,
                engine=args.engine,
                mmdc=getattr(args, "mmdc", None),
            )
            reports.append(("documentation", build_docs(options)))
        if args.command in ("knowledge", "all"):
            knowledge = DocsOptions(
                docs=args.docs,
                output=(getattr(args, "output", None) if args.command == "knowledge" else None)
                or args.docs / KNOWLEDGE_OUTPUT,
                title=KNOWLEDGE_TITLE,
                subtitle=KNOWLEDGE_SUBTITLE,
                order=KNOWLEDGE_ORDER,
                strict=True,
                mermaid=not args.no_mermaid,
                check=args.check,
                engine=args.engine,
                mmdc=getattr(args, "mmdc", None),
                name="AI knowledge",
            )
            reports.append(("AI knowledge", build_docs(knowledge)))
        if args.command in ("manuals", "all"):
            from local_ai_infra.docs_pdf.manuals import ManualError, build_manuals  # noqa: PLC0415

            try:
                built = build_manuals(
                    args.output_dir or args.docs / "manuals",
                    kinds=args.kind or ("admin", "user"),
                    langs=args.lang,
                    engine=args.engine,
                    check=args.check,
                    mermaid=not args.no_mermaid,
                )
            except ManualError as exc:
                print(f"error: {exc}", file=out)
                return 2
            reports += [(r.name, r) for r in built]
    except EngineError as exc:
        print(f"error: {exc}", file=out)
        return 2
    for name, report in reports:
        _print_report(name, report, out)
    if args.check:
        return 1 if any(r.errors for _, r in reports) else 0
    return 1 if any(r.output is None for _, r in reports) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
