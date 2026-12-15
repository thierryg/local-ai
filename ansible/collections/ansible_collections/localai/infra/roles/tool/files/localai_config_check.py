#!/usr/bin/env python3
"""Validate a local-ai configuration file with the tool's own schema (Ansible helper).

Run with the interpreter of the local-ai virtual environment, so the pydantic schema of the
installed version is the single source of truth (unknown keys are rejected).

  validate FILE        exit 0 and print {"ok": true, "effective": {...}}; exit 5 if invalid
  compare FILE_A FILE_B  print {"ok": true, "equal": bool} (effective settings equality)

Environment overrides (LOCAL_AI__*) are ignored on purpose: the file alone is validated.
Exit codes follow local_ai_infra.core.errors.ExitCode (5 = CONFIG).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    from local_ai_infra.core.errors import ConfigError, ExitCode
    from local_ai_infra.settings import load_settings
except ImportError as exc:  # pragma: no cover - broken installation
    print(json.dumps({"ok": False, "error": f"local_ai_infra not importable: {exc}"}))
    sys.exit(1)


def _load(path: Path):  # type: ignore[no-untyped-def]
    if not path.is_file():
        raise ConfigError(f"{path}: no such file")
    return load_settings(path, environ={})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("file", type=Path)
    compare = sub.add_parser("compare")
    compare.add_argument("first", type=Path)
    compare.add_argument("second", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "validate":
            settings = _load(args.file)
            print(json.dumps({"ok": True, "effective": settings.model_dump(mode="json")}))
        else:
            equal = _load(args.first) == _load(args.second)
            print(json.dumps({"ok": True, "equal": equal}))
    except ConfigError as exc:
        print(json.dumps({"ok": False, "error": exc.message, "exit_code": int(ExitCode.CONFIG)}))
        print(exc.message, file=sys.stderr)
        return int(ExitCode.CONFIG)
    return 0


if __name__ == "__main__":
    sys.exit(main())
