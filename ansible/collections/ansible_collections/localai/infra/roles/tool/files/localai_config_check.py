#!/usr/bin/env python3
"""Validate a local-ai configuration file with the tool's own schema (Ansible helper).

Run with the interpreter of the local-ai virtual environment, so the pydantic schema of the
installed version is the single source of truth (unknown keys are rejected).

  validate FILE        exit 0 and print {"ok": true, "effective": {...}}; exit 5 if invalid
  compare FILE_A FILE_B  print {"ok": true, "equal": bool} (effective settings equality)
  validate-policy FILE   ai-policy.yaml (presets, routing, limits) with the API front's schema
  validate-api-front FILE  api-front.yaml (model_map...) with the API front's schema
  validate-sso FILE      chat SSO settings ({sso: {...}}, keys of chat.sso) with the chat's schema
  compile-params         stdin {"params": {"llama.cpp": {...}}, "settings": {"llama_cpp": {...}}}
                         -> {"ok": true, "runtimes": {"llama_cpp": {...}}}: typed runtime
                         parameters compiled by the tool (runtimes/params.py) into the
                         runtimes.<rt> sections of config.yaml (extra_args, env, settings)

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


SECTIONS = {"llama.cpp": "llama_cpp", "vllm": "vllm", "ollama": "ollama"}


def _validate_policy(path: Path) -> dict:  # type: ignore[type-arg]
    from local_ai_infra.apifront.ai_policy import parse_policy

    text = path.read_text(encoding="utf-8")
    return parse_policy(text, source=str(path)).model_dump(mode="json")


def _validate_api_front(path: Path) -> dict:  # type: ignore[type-arg]
    import yaml
    from pydantic import ValidationError

    from local_ai_infra.apifront.config import ApiFrontSettings

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    section = data.get("api_front", data) if isinstance(data, dict) else data
    try:
        return ApiFrontSettings.model_validate(section).model_dump(mode="json")
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _validate_sso(path: Path) -> dict:  # type: ignore[type-arg]
    import yaml
    from pydantic import ValidationError

    from local_ai_infra.settings.chat import SsoSettings

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    section = data.get("sso", data) if isinstance(data, dict) else data
    try:
        return SsoSettings.model_validate(section).model_dump(mode="json")
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _compile_params(document: dict) -> dict:  # type: ignore[type-arg]
    from local_ai_infra.runtimes import params

    settings = document.get("settings") or {}
    out = {}
    for runtime, values in (document.get("params") or {}).items():
        if runtime not in SECTIONS:
            raise ConfigError(f"runtime params: unknown runtime {runtime!r} ({', '.join(SECTIONS)})")
        current = dict(settings.get(SECTIONS[runtime]) or {})
        raw = [str(a) for a in current.get("extra_args") or []]
        # Values already in the section (known flags of extra_args, plain settings, env)
        # stay; the declared typed parameters override them.
        typed, remaining = params.parse_args(runtime, raw)
        for spec in params.runtime_params(runtime).specs:
            if spec.store == "setting" and spec.flag in current:
                typed[spec.key] = current[spec.flag]
            elif spec.store == "env" and spec.flag in (current.get("env") or {}):
                typed[spec.key] = current["env"][spec.flag]
        try:
            valid = params.validate_params(runtime, {**typed, **(values or {})})
            out[SECTIONS[runtime]] = params.build_section(runtime, valid, remaining, current)
        except Exception as exc:  # ParamErrors / UsageError: one message per field
            detail = getattr(exc, "errors", None) or getattr(exc, "message", str(exc))
            raise ConfigError(f"runtime params {runtime}: {detail}") from exc
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("file", type=Path)
    compare = sub.add_parser("compare")
    compare.add_argument("first", type=Path)
    compare.add_argument("second", type=Path)
    sub.add_parser("validate-policy").add_argument("file", type=Path)
    sub.add_parser("validate-api-front").add_argument("file", type=Path)
    sub.add_parser("validate-sso").add_argument("file", type=Path)
    sub.add_parser("compile-params")
    args = parser.parse_args()
    try:
        if args.command == "validate":
            settings = _load(args.file)
            print(json.dumps({"ok": True, "effective": settings.model_dump(mode="json")}))
        elif args.command == "validate-policy":
            print(json.dumps({"ok": True, "effective": _validate_policy(args.file)}))
        elif args.command == "validate-api-front":
            print(json.dumps({"ok": True, "effective": _validate_api_front(args.file)}))
        elif args.command == "validate-sso":
            print(json.dumps({"ok": True, "effective": _validate_sso(args.file)}))
        elif args.command == "compile-params":
            document = json.loads(sys.stdin.read() or "{}")
            print(json.dumps({"ok": True, "runtimes": _compile_params(document)}))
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
