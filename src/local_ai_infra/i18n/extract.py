"""Deterministic extraction of the message keys and catalog checks.

Sources scanned (sorted, so the output is stable):

* Python modules of the package: calls ``_("...")``, ``gettext("...")``, ``N_("...")`` and
  ``ngettext("...", "...", n)`` with literal strings (AST, never imported);
* Jinja2 templates (``*/templates/**/*.html``): the same calls, through Jinja2's own parser;
* static scripts (``*/static/**/*.js``, minified files excluded): ``t("...")`` calls.

Usage (development tool; run from the repository)::

    python -m local_ai_infra.i18n.extract                 # summary
    python -m local_ai_infra.i18n.extract --check fr      # missing / unused / placeholders
    python -m local_ai_infra.i18n.extract --missing fr    # JSON skeleton of what is missing
    python -m local_ai_infra.i18n.extract --skeleton xx   # JSON skeleton of a new language
    python -m local_ai_infra.i18n.extract --lint [FILES]  # literal text left in templates
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from jinja2 import Environment, nodes
from jinja2.ext import extract_from_ast

from local_ai_infra.i18n import catalog as cat
from local_ai_infra.i18n.languages import BY_CODE, SOURCE_LANGUAGE
from local_ai_infra.i18n.web import scan_js

PACKAGE_DIR = Path(__file__).resolve().parent.parent
FUNCTIONS = ("_", "gettext", "ngettext", "N_")
TAG_RE = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)")


@dataclass
class Message:
    key: str
    plural: str | None = None
    sources: list[str] = field(default_factory=list)
    python: bool = False
    """Used by Python code (its text must not contain markup: it is escaped when shown)."""


def _rel(path: Path) -> str:
    return path.relative_to(PACKAGE_DIR).as_posix()


def python_files() -> list[Path]:
    return sorted(p for p in PACKAGE_DIR.rglob("*.py") if "__pycache__" not in p.parts)


def template_files() -> list[Path]:
    return sorted(p for p in PACKAGE_DIR.rglob("templates/**/*.html"))


def script_files() -> list[Path]:
    return sorted(p for p in PACKAGE_DIR.rglob("static/**/*.js") if not p.name.endswith(".min.js"))


def _python_calls(path: Path) -> Iterator[tuple[int, str, str | None]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        name = node.func.id
        if name not in FUNCTIONS or not node.args:
            continue
        first = node.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            continue
        plural = None
        if name == "ngettext":
            second = node.args[1] if len(node.args) > 1 else None
            if isinstance(second, ast.Constant) and isinstance(second.value, str):
                plural = second.value
        yield node.lineno, first.value, plural


def _template_calls(env: Environment, path: Path) -> Iterator[tuple[int, str, str | None]]:
    tree = env.parse(path.read_text(encoding="utf-8"))
    for lineno, _func, message in extract_from_ast(tree, gettext_functions=FUNCTIONS[:3]):
        if isinstance(message, str):
            yield lineno, message, None
        elif message and isinstance(message[0], str):
            plural = message[1] if len(message) > 1 and isinstance(message[1], str) else None
            yield lineno, message[0], plural


def extract() -> dict[str, Message]:
    """Every message key, sorted, with its source locations."""
    found: dict[str, Message] = {}

    def add(key: str, plural: str | None, where: str, *, python: bool = False) -> None:
        message = found.setdefault(key, Message(key))
        message.plural = message.plural or plural
        message.sources.append(where)
        message.python = message.python or python

    for path in python_files():
        if path.parent.name == "i18n":
            continue  # the machinery itself (docstrings mention the calls)
        for lineno, key, plural in _python_calls(path):
            add(key, plural, f"{_rel(path)}:{lineno}", python=True)
    env = Environment(autoescape=True)
    for path in template_files():
        for lineno, key, plural in _template_calls(env, path):
            add(key, plural, f"{_rel(path)}:{lineno}")
    for path in script_files():
        for key in scan_js(path.read_text(encoding="utf-8")):
            add(key, None, _rel(path), python=True)
    return dict(sorted(found.items()))


def _without_meta(code: str) -> list[str]:
    out = []
    for path in cat.catalog_files(code):
        meta = json.loads(path.read_text(encoding="utf-8")).get("@meta")
        if (
            not isinstance(meta, dict)
            or meta.get("language") != code
            or not meta.get("review_status")
        ):
            out.append(path.name)
    return out


def tags(text: str) -> list[str]:
    return sorted(t.lower() for t in TAG_RE.findall(text))


def check(
    code: str, messages: dict[str, Message] | None = None, *, only: str | None = None
) -> list[str]:
    """Problems of the catalog of ``code`` (empty list: complete and consistent).

    ``only``: restrict to the messages used under this path prefix (no "unused" check)."""
    messages = extract() if messages is None else messages
    if only is not None:
        messages = {k: m for k, m in messages.items()
                    if any(src.startswith(only) for src in m.sources)}  # fmt: skip
    lang = BY_CODE[code]
    problems: list[str] = []
    entries: dict[str, tuple[str, cat.Entry]] = {}
    for path in cat.catalog_files(code):
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, value in data.items():
            if key.startswith("@"):
                continue
            if key in entries and entries[key][1] != value:
                problems.append(
                    f"conflicting duplicate {key!r} in {path.name} and {entries[key][0]}"
                )
            entries.setdefault(key, (path.name, value))
    for key, message in messages.items():
        if key not in entries:
            problems.append(f"missing: {key!r} ({message.sources[0]})")
            continue
        value = entries[key][1]
        forms = value if isinstance(value, list) else [value]
        if message.plural is not None and (
            not isinstance(value, list) or len(value) != lang.nplurals
        ):
            problems.append(f"plural {key!r} needs a list of {lang.nplurals} forms")
            continue
        if message.plural is None and not isinstance(value, str):
            problems.append(f"{key!r} is not a plural message: a string is expected")
            continue
        for form in forms:
            if not isinstance(form, str) or not form.strip():
                problems.append(f"empty translation of {key!r}")
                continue
            sources = [key] if message.plural is None else [key, message.plural]
            wanted = cat.placeholders(sources[-1])
            got = cat.placeholders(form)
            # Plural forms may drop %(num)d (e.g. "one model"); every other name must match.
            if [p for p in got if p != "num"] != [p for p in wanted if p != "num"] or (
                "num" in got and "num" not in wanted
            ):
                problems.append(f"placeholders differ in {key!r}: {wanted} != {got}")
            if tags(form) != tags(key):
                problems.append(f"markup differs in {key!r}: {tags(key)} != {tags(form)}")
        if message.python and TAG_RE.search(key):
            problems.append(f"{key!r} is used by code or a script: no markup allowed")
    if only is None:
        problems += [f"unused: {key!r} ({where})" for key, (where, _) in entries.items()
                     if key not in messages]  # fmt: skip
        problems += [f"{name}: no @meta header" for name in _without_meta(code)]
    return problems


# -- untranslated text in templates ------------------------------------------------------------
ALLOWED_WORDS = frozenset(
    (
        "local-ai",
        "admin",
        "Grafana",
        "Caddy",
        "Prometheus",
        "Keycloak",
        "OpenID",
        "Connect",
        "TOTP",
        "SBOM",
        "CVE",
        "CVSS",
        "KEV",
        "CISA",
        "OSV",
        "NVD",
        "SPDX",
        "CycloneDX",
        "JSON",
        "YAML",
        "Markdown",
        "HTTP",
        "HTTPS",
        "TLS",
        "ACME",
        "SMTP",
        "STARTTLS",
        "SSO",
        "OIDC",
        "IdP",
        "API",
        "GPU",
        "CPU",
        "RAM",
        "VRAM",
        "NVIDIA",
        "AMD",
        "ROCm",
        "CUDA",
        "Vulkan",
        "Metal",
        "llama.cpp",
        "vLLM",
        "Ollama",
        "SGLang",
        "Open",
        "WebUI",
        "LibreChat",
        "OpenCode",
        "Aider",
        "Codex",
        "Claude",
        "Code",
        "ChatGPT",
        "Hugging",
        "Face",
        "Let's",
        "Encrypt",
        "URL",
        "URI",
        "ID",
        "UTC",
        "KiB",
        "MiB",
        "MHz",
        "GHz",
        "W",
        "GiB",
        "TiB",
        "ms",
        "s",
        "min",
        "h",
        "B",
        "kB",
        "MB",
        "GB",
        "TB",
        "tok",
        "OK",
        "PEM",
        "ACR",
        "AMR",
        "PKCE",
        "MFA",
        "systemd",
        "journald",
        "podman",
        "docker",
        "Docker",
        "Podman",
        "htmx",
        "DNS",
        "IP",
        "SSH",
        "NTP",
        "SHA-256",
        "Argon2id",
    )
)
"""Words a template may show untranslated: product, protocol and unit names (never prose)."""

_JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.S)
_JINJA_TAG = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.S)
_RAW_BLOCKS = re.compile(r"<(script|style|code|pre|kbd|samp)\b[^>]*>.*?</\1>", re.S | re.I)
_HTML_TAG = re.compile(r"<[^>]*>", re.S)
_ATTR = re.compile(r'\b(title|aria-label|placeholder|alt|data-confirm)="([^"]*)"')
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'._/-]*")
_ENTITY = re.compile(r"&[#A-Za-z0-9]+;")


def _untranslated(text: str) -> bool:
    """``True`` when ``text`` has a word that is neither a known name nor an acronym."""
    text = _ENTITY.sub(" ", text.replace("\x00", " "))
    for word in _WORD.findall(text):
        bare = word.strip("'._/-")
        if not bare or bare in ALLOWED_WORDS or word in ALLOWED_WORDS:
            continue
        if bare.isupper() or any(c.isdigit() for c in bare) or "." in bare or "/" in bare:
            continue  # acronyms, versions, file and model names
        return True
    return False


def lint_template(path: Path) -> list[str]:
    """Literal text of a template that does not go through ``_()`` (heuristic, see the
    i18n guide): text nodes, user-visible attributes, and capitalized string constants of
    Jinja expressions (``m.status("ok", "Enrolled")``)."""
    source = path.read_text(encoding="utf-8")
    problems: list[str] = []
    stripped = _JINJA_TAG.sub("\x00", _JINJA_COMMENT.sub("", source))
    stripped = _RAW_BLOCKS.sub("\x00", stripped)
    for name, value in _ATTR.findall(stripped):
        if _untranslated(value):
            problems.append(f"{_rel(path)}: attribute {name}={value!r}")
    for segment in _HTML_TAG.sub("\x00", stripped).split("\x00"):
        if segment.strip() and _untranslated(segment):
            problems.append(f"{_rel(path)}: text {segment.strip()!r}")
    env = Environment(autoescape=True)
    tree = env.parse(source)
    inside: set[int] = set()
    for call in tree.find_all(nodes.Call):
        if isinstance(call.node, nodes.Name) and call.node.name in FUNCTIONS:
            inside.update(id(c) for c in call.find_all(nodes.Const))
    for const in tree.find_all(nodes.Const):
        value = const.value
        if (isinstance(value, str) and id(const) not in inside
                and re.match(r"^[A-Z][a-z]", value) and _untranslated(value)):  # fmt: skip
            problems.append(f"{_rel(path)}:{const.lineno}: string {value!r}")
    return problems


def lint(paths: list[Path] | None = None) -> list[str]:
    problems: list[str] = []
    for path in paths if paths is not None else template_files():
        problems += lint_template(path)
    return problems


def skeleton(code: str, *, only_missing: bool, only: str | None = None) -> dict[str, object]:
    lang = BY_CODE.get(code)
    nplurals = lang.nplurals if lang else 2
    existing = cat.catalog(code) if lang else {}
    out: dict[str, object] = {}
    for key, message in extract().items():
        if only is not None and not any(src.startswith(only) for src in message.sources):
            continue
        if only_missing and key in existing:
            continue
        out[key] = existing.get(key) or ([""] * nplurals if message.plural else "")
    if lang is None or not only_missing:
        out = {"@meta": {"language": code, "review_status": "machine-translated, needs native "
                         "review"}, **out}  # fmt: skip
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m local_ai_infra.i18n.extract")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", metavar="LANG")
    group.add_argument("--missing", metavar="LANG")
    group.add_argument("--skeleton", metavar="LANG")
    group.add_argument("--lint", nargs="*", metavar="TEMPLATE")
    parser.add_argument(
        "--only",
        metavar="PREFIX",
        help="with --check/--missing: messages "
        "used under this package path (e.g. webadmin/templates/ai/)",
    )
    args = parser.parse_args(argv)
    if args.lint is not None:
        found = lint([Path(p).resolve() for p in args.lint] or None)
        print("\n".join(found) or "ok")
        return 1 if found else 0
    if args.check:
        if args.check == SOURCE_LANGUAGE:
            print("the source language needs no catalog")
            return 0
        problems = check(args.check, only=args.only)
        print("\n".join(problems) or "ok")
        return 1 if problems else 0
    if args.missing or args.skeleton:
        data = skeleton(args.missing or args.skeleton, only_missing=bool(args.missing),
                        only=args.only)  # fmt: skip
        json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
        print()
        return 0
    messages = extract()
    plural = sum(1 for m in messages.values() if m.plural)
    print(f"{len(messages)} messages ({plural} plural)")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
