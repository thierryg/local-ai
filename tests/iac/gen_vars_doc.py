"""Generate the variable reference from the roles' meta/argument_specs.yml.

Writes:
  * ansible/collections/ansible_collections/localai/infra/roles/<role>/README.md
  * the block between the GENERATED markers of docs/deployment/ansible.md

The argument specs are the single source: Ansible validates them at run time, and this
script turns them into documentation. ``--check`` exits 1 when a file is out of date
(used by tests/iac/run.sh).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
ROLES = REPO / "ansible/collections/ansible_collections/localai/infra/roles"
DOC = REPO / "docs/deployment/ansible.md"
BEGIN = "<!-- BEGIN GENERATED VARIABLES (tests/iac/gen_vars_doc.py) -->"
END = "<!-- END GENERATED VARIABLES -->"
ORDER = [
    "common",
    "preflight",
    "tool",
    "config",
    "server",
    "models",
    "tuning",
    "monitoring",
    "webconsole",
    "chat",
    "clients",
    "verify",
    "backup",
    "rollback",
    "uninstall",
]


def _text(value: Any) -> str:
    if isinstance(value, list):
        value = " ".join(str(v) for v in value)
    text = str(value or "").replace("|", "\\|").replace("\n", " ")
    # ansible-doc markup -> Markdown
    for macro in ("C(", "I(", "B("):
        while macro in text:
            start = text.index(macro)
            end = text.find(")", start)
            if end < 0:
                break
            inner = text[start + 2 : end]
            text = text[:start] + (f"`{inner}`" if macro == "C(" else inner) + text[end + 1 :]
    return text


def _type(opt: dict[str, Any]) -> str:
    kind = opt.get("type", "str")
    if kind == "list" and opt.get("elements"):
        kind = f"list[{opt['elements']}]"
    if opt.get("choices"):
        kind += " (" + ", ".join(f"`{c}`" for c in opt["choices"]) + ")"
    return kind


def _default(opt: dict[str, Any]) -> str:
    if opt.get("required"):
        return "**required**"
    if "default" not in opt:
        return "see defaults/main.yml"
    if opt.get("no_log"):
        return '`""` (secret)'
    return (
        "`"
        + yaml.safe_dump(opt["default"], default_flow_style=True)
        .strip()
        .removesuffix("...")
        .strip()
        + "`"
    )


def _rows(options: dict[str, Any], prefix: str = "") -> list[str]:
    rows: list[str] = []
    for name, raw in options.items():
        opt = raw or {}
        secret = " Secret (no_log)." if opt.get("no_log") else ""
        desc = _text(opt.get("description"))
        rows.append(f"| `{prefix}{name}` | {_type(opt)} | {_default(opt)} | {desc}{secret} |")
        if isinstance(opt.get("options"), dict):
            sub = f"{prefix}{name}[]." if opt.get("type") == "list" else f"{prefix}{name}."
            rows += _rows(opt["options"], sub)
    return rows


def _entry(role: str, entry: str, spec: dict[str, Any], level: str) -> list[str]:
    title = f"{level} `{role}`" + ("" if entry == "main" else f" (entry point `{entry}`)")
    lines = [title, "", _text(spec.get("short_description")), ""]
    for paragraph in spec.get("description", []) or []:
        lines += [_text(paragraph), ""]
    options = spec.get("options") or {}
    if options:
        lines += ["| Variable | Type | Default | Description |", "|---|---|---|---|"]
        lines += _rows(options)
    else:
        lines.append("No argument.")
    return [*lines, ""]


def role_readme(role: str) -> str:
    specs = yaml.safe_load((ROLES / role / "meta/argument_specs.yml").read_text())["argument_specs"]
    meta = yaml.safe_load((ROLES / role / "meta/main.yml").read_text())
    desc = meta["galaxy_info"]["description"]
    lines = [
        f"# Role `localai.infra.{role}`",
        "",
        f"{desc}.",
        "",
        "Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; "
        "Ansible validates",
        "these arguments before the role runs. Shared variables (paths, runtimes, models, web,",
        "tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.",
        "",
    ]
    for entry, spec in specs.items():
        lines += _entry(role, entry, spec, "##")
    return "\n".join(lines).rstrip() + "\n"


def doc_block() -> str:
    lines = [BEGIN, ""]
    for role in ORDER:
        specs = yaml.safe_load((ROLES / role / "meta/argument_specs.yml").read_text())[
            "argument_specs"
        ]
        for entry, spec in specs.items():
            lines += _entry(role, entry, spec, "####")
    lines.append(END)
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if a file is out of date")
    args = parser.parse_args()
    stale: list[str] = []
    for role in ORDER:
        path = ROLES / role / "README.md"
        text = role_readme(role)
        if not path.exists() or path.read_text() != text:
            stale.append(str(path.relative_to(REPO)))
            if not args.check:
                path.write_text(text)
    doc = DOC.read_text()
    if BEGIN not in doc or END not in doc:
        print(f"{DOC}: markers missing", file=sys.stderr)
        return 1
    new = doc[: doc.index(BEGIN)] + doc_block() + doc[doc.index(END) + len(END) :]
    if new != doc:
        stale.append(str(DOC.relative_to(REPO)))
        if not args.check:
            DOC.write_text(new)
    if args.check and stale:
        print("out of date (run python tests/iac/gen_vars_doc.py):\n  " + "\n  ".join(stale))
        return 1
    print("variable reference " + ("up to date" if not stale else f"written: {len(stale)} file(s)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
