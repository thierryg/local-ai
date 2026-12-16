"""Filters used by the localai.infra roles to read the output of the ``local-ai`` CLI.

The roles never re-implement the tool: they run it with ``--json`` and use these filters to
turn its documented output into facts (changed/failed, listeners, check summaries).
Every filter is pure (no I/O) and unit tested in ``tests/iac/unit``.
"""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any


def cli_json(stdout: Any) -> dict[str, Any] | list[Any]:
    """Return the JSON value printed on stdout by ``local-ai --json``.

    The tool prints exactly one JSON document on stdout in ``--json`` mode (human output
    goes to stderr). If something else precedes it (a warning from a dependency), the last
    line that starts a JSON object or array is used. Never raises: an unparsable output is
    returned as ``{"ok": False, "parse_error": ...}`` so the calling task can fail with a
    clear message instead of a Jinja traceback.
    """
    text = "" if stdout is None else str(stdout).strip()
    if not text:
        return {"ok": False, "parse_error": "empty output (was --json passed?)"}
    try:
        value = json.loads(text)
    except ValueError:
        value = None
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if line.lstrip().startswith(("{", "[")):
                try:
                    value = json.loads("\n".join(lines[index:]))
                    break
                except ValueError:
                    continue
        if value is None:
            return {"ok": False, "parse_error": "stdout is not JSON", "head": text[:200]}
    if isinstance(value, (dict, list)):
        return value
    return {"ok": False, "parse_error": f"unexpected JSON type {type(value).__name__}"}


def install_changes(report: Any) -> list[dict[str, Any]]:
    """Plan entries whose ``action`` is not ``unchanged`` (what an install would do)."""
    if not isinstance(report, dict):
        return []
    plan = report.get("plan") or []
    return [
        item
        for item in plan
        if isinstance(item, dict) and str(item.get("action", "")).lower() != "unchanged"
    ]


def _split_address(local: str) -> tuple[str, int] | None:
    if local.startswith("["):  # [::1]:9931
        host, _, port = local[1:].partition("]:")
    else:
        host, _, port = local.rpartition(":")
    if not port.isdigit():
        return None
    host = host.split("%", 1)[0]  # 127.0.0.53%lo
    return host, int(port)


def _is_loopback(host: str) -> bool:
    if host in ("*", ""):
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def ss_listeners(stdout: Any) -> list[dict[str, Any]]:
    """Parse ``ss -H -ltn`` (or ``-lun``) output.

    Columns: State Recv-Q Send-Q Local-Address:Port Peer-Address:Port [Process].
    """
    listeners: list[dict[str, Any]] = []
    for line in ("" if stdout is None else str(stdout)).splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        parsed = _split_address(fields[3])
        if parsed is None:
            continue
        host, port = parsed
        listeners.append(
            {"address": host, "port": port, "loopback": _is_loopback(host), "raw": line.strip()}
        )
    return listeners


def exposure_violations(listeners: Any, managed_ports: Any) -> list[dict[str, Any]]:
    """Listeners on a loopback-only managed port that are bound to a non-loopback address."""
    ports = {int(p) for p in (managed_ports or [])}
    return [
        item
        for item in (listeners or [])
        if isinstance(item, dict) and int(item.get("port", -1)) in ports and not item["loopback"]
    ]


def check_summary(checks: Any, warning_is_failure: bool = False) -> dict[str, Any]:
    """Aggregate ``[{name, status, detail}]`` records (status: pass|warn|fail|skip|info).

    Unknown statuses count as failures, so a typo can never hide a problem.
    """
    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0, "info": 0}
    for check in checks or []:
        status = str(check.get("status", "fail")) if isinstance(check, dict) else "fail"
        counts[status if status in counts else "fail"] += 1
    if counts["fail"] or (warning_is_failure and counts["warn"]):
        verdict = "FAILED"
    elif counts["warn"]:
        verdict = "PASSED_WITH_WARNINGS"
    else:
        verdict = "PASSED"
    return {"counts": counts, "total": sum(counts.values()), "verdict": verdict}


def mount_for(mounts: Any, path: str) -> dict[str, Any]:
    """The entry of ``ansible_facts.mounts`` holding ``path`` (longest prefix), or ``{}``."""
    best: dict[str, Any] = {}
    target = str(path).rstrip("/") or "/"
    for entry in mounts or []:
        mount = str(entry.get("mount", "")) if isinstance(entry, dict) else ""
        if not mount:
            continue
        inside = mount == "/" or target == mount or target.startswith(mount.rstrip("/") + "/")
        if inside and len(mount) > len(str(best.get("mount", ""))):
            best = entry
    return best


def runtime_endpoint(pair: Any, health_paths: Any) -> dict[str, Any]:
    """``[settings, key]`` of an enabled runtime -> ``{name, base, health}`` (loopback probe)."""
    settings, key = pair
    host = str(settings.get("host") or "127.0.0.1")
    if host in ("0.0.0.0", "::", ""):  # noqa: S104 - wildcard bind: probe through loopback
        host = "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    return {
        "name": key,
        "base": f"http://{host}:{int(settings.get('port'))}",
        "health": (health_paths or {}).get(key, "/health"),
    }


def http_check(result: Any, prefix: str) -> dict[str, Any]:
    """Turn one ``ansible.builtin.uri`` loop result (registered with failed_when: false)
    into a check record. The accepted codes are read from the task's own ``status_code``."""
    item = result.get("item", {}) if isinstance(result, dict) else {}
    label = item.get("name", "") if isinstance(item, dict) else str(item)
    name = f"{prefix} {label}".strip()
    if not isinstance(result, dict) or result.get("skipped"):
        return {"name": name, "status": "skip", "detail": "not applicable"}
    args = (result.get("invocation") or {}).get("module_args") or {}
    expected = [int(code) for code in (args.get("status_code") or [200])]
    status = int(result.get("status", -1))
    url = result.get("url") or args.get("url") or ""
    if status in expected:
        return {"name": name, "status": "pass", "detail": f"HTTP {status} {url}".strip()}
    reason = result.get("msg") or "no response"
    return {
        "name": name,
        "status": "fail",
        "detail": f"HTTP {status} (expected {expected}) {url}: {reason}".strip(),
    }


def missing_headers(result: Any, expected: Any) -> list[str]:
    """Headers absent from an ``ansible.builtin.uri`` result, or not containing the expected
    substring (``""`` = presence only). Names use the uri module's lowercase_underscore form."""
    missing: list[str] = []
    data = result if isinstance(result, dict) else {}
    for name, needle in (expected or {}).items():
        value = data.get(name)
        if value is None or (needle and str(needle).lower() not in str(value).lower()):
            missing.append(name)
    return missing


def new_operations(after: Any, before: Any) -> list[dict[str, Any]]:
    """Journal entries (``local-ai rollback --list --json``) created between two snapshots
    that recorded at least one change. Used where a command does not report ``changed``."""
    known = {e.get("op_id") for e in (before or []) if isinstance(e, dict)}
    return [
        e
        for e in (after or [])
        if isinstance(e, dict) and e.get("op_id") not in known and int(e.get("actions") or 0) > 0
    ]


def prune(value: Any) -> Any:
    """Recursively drop ``None`` values and the mappings left empty (tool defaults apply)."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            cleaned = prune(item)
            if cleaned is None or (isinstance(cleaned, dict) and not cleaned):
                continue
            out[key] = cleaned
        return out
    if isinstance(value, (list, tuple)):
        return [prune(item) for item in value]
    return value


def chat_names(value: Any, collection: str = "users", key: str = "username") -> list[str]:
    """Names in the output of ``local-ai --json chat users list`` (or ``groups list``).

    Accepts the plausible shapes: a list of objects, ``{"<collection>": [...]}``, or
    ``{"<collection>": {"<name>": {...}}}``; ``key`` is the name field (``username`` for
    users, ``name`` for groups). Anything else (a parse error) gives ``[]``, so the role then
    tries to create the entries and the tool reports the real problem."""
    items = value.get(collection, []) if isinstance(value, dict) else value
    if isinstance(items, dict):
        return sorted(str(name) for name in items)
    if not isinstance(items, list):
        return []
    names = []
    for item in items:
        if isinstance(item, dict) and item.get(key):
            names.append(str(item[key]))
        elif isinstance(item, str):
            names.append(item)
    return sorted(set(names))


def secret_values(scalars: Any, lists: Any = None) -> dict[str, str]:
    """Flatten the secret variables into ``{label: value}`` (non-empty values only).

    ``scalars``: ``{var_name: value}``. ``lists``: ``{var_name: [{<key>: ..., password: ...}]}``
    where each item is labelled ``var_name[<username or name>].password``."""
    out: dict[str, str] = {}
    for name, value in (scalars or {}).items():
        if value not in (None, "") and str(value) != "":
            out[str(name)] = str(value)
    for name, items in (lists or {}).items():
        for index, item in enumerate(items or []):
            if not isinstance(item, dict):
                continue
            value = item.get("password")
            if value in (None, "") or str(value) == "":
                continue
            key = item.get("username") or item.get("name") or index
            out[f"{name}[{key}].password"] = str(value)
    return out


def secret_violations(secrets: Any, allowed: Any) -> list[str]:
    """Labels of the secrets whose value is not one of ``allowed`` (the values of the
    ``vault_*`` variables plus inline ``!vault`` values): plaintext in the inventory."""
    permitted = {str(v) for v in (allowed or []) if v not in (None, "")}
    return sorted(str(k) for k, v in (secrets or {}).items() if str(v) not in permitted)


def iac_patterns(document: Any, file: str, depth: int = 2) -> list[str]:
    """Key patterns of ``/etc/local-ai/iac.yaml`` for the keys a document declares.

    ``{"runtimes": {"llama_cpp": {...}}}`` with ``depth=2`` -> ``["config.yaml:runtimes.llama_cpp"]``
    (the console's ``IacMarkers.manages`` also covers every key below). Dots inside a key
    (model names such as ``qwen2.5-7b``) are escaped as ``\\.``, like ``local-ai config``."""
    out: list[str] = []

    def walk(node: Any, path: list[str]) -> None:
        if isinstance(node, dict) and node and len(path) < depth:
            for key in sorted(node, key=str):
                walk(node[key], [*path, str(key).replace(".", "\\.")])
        elif path:
            out.append(f"{file}:{'.'.join(path)}")

    walk(document or {}, [])
    return out


def _same(left: Any, right: Any) -> bool:
    """Equality after a JSON round trip (tuples, lists and key order do not matter)."""
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def sso_assignments(
    desired: Any, current: Any, nested: tuple[str, ...] = ("sync", "logout")
) -> list[str]:
    """``KEY=VALUE`` arguments of ``local-ai chat sso set`` for the declared keys that differ.

    ``desired`` is ``localai_chat_sso`` (any key of ``chat.sso``), ``current`` the ``settings``
    of ``local-ai --json chat sso status``. Sub-settings in ``nested`` are compared key by key
    (``sync.realm=...``); every value is JSON, which the tool parses as YAML. Undeclared keys
    are not returned: the console keeps them (drift policy)."""
    out: list[str] = []
    have = current if isinstance(current, dict) else {}
    for key in sorted(desired or {}, key=str):
        value = desired[key]
        if key in nested and isinstance(value, dict):
            sub = have.get(key) if isinstance(have.get(key), dict) else {}
            out.extend(
                f"{key}.{name}={json.dumps(value[name])}"
                for name in sorted(value, key=str)
                if name not in sub or not _same(value[name], sub[name])
            )
        elif key not in have or not _same(value, have[key]):
            out.append(f"{key}={json.dumps(value)}")
    return out


def alert_set_args(desired: Any, current: Any) -> list[str]:
    """Options of ``local-ai security alerts set`` that change something.

    ``desired``: ``{enabled: None|bool, min_severity, digest, max_per_day, include_models,
    recipients}`` (``recipients`` ``None`` = not managed); ``current``: ``alerts`` of
    ``local-ai --json security alerts show``. Empty list = nothing to change."""
    want = desired or {}
    have = current if isinstance(current, dict) else {}
    cve = have.get("cve") if isinstance(have.get("cve"), dict) else {}
    out: list[str] = []
    if "enabled" in want and want["enabled"] != cve.get("enabled"):
        out.append("--enabled=" + {None: "auto", True: "on", False: "off"}[want["enabled"]])
    if "min_severity" in want and want["min_severity"] != cve.get("min_severity"):
        out.append(f"--min-severity={want['min_severity']}")
    if "digest" in want and bool(want["digest"]) != cve.get("digest"):
        out.append("--digest" if want["digest"] else "--per-finding")
    if "max_per_day" in want and int(want["max_per_day"]) != cve.get("max_per_day"):
        out.append(f"--max-per-day={int(want['max_per_day'])}")
    if "include_models" in want and bool(want["include_models"]) != cve.get(
        "include_model_findings"
    ):
        out.append("--models" if want["include_models"] else "--no-models")
    wanted = want.get("recipients")
    if wanted is not None:
        have_rcpt = [str(r).lower() for r in have.get("recipients") or []]
        if [str(r).strip().lower() for r in wanted if str(r).strip()] != have_rcpt:
            out.append("--clear-recipients")
            out.extend(f"--recipient={r}" for r in wanted if str(r).strip())
    return out


_ADAPTER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ADAPTER_HF = re.compile(
    r"^hf:[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}@[0-9a-f]{40}$"
)


def adapter_errors(declared: Any) -> list[str]:
    """Problems of ``localai_lora_adapters`` found without a host (empty = valid): pinned
    sources only (``hf:<org>/<repo>@<40-hex commit>`` or an absolute path without ``..``),
    format gguf/peft, scale 0-4, a license for a local source, unique names."""
    errors: list[str] = []
    seen: set[str] = set()
    for item in declared or []:
        if not isinstance(item, dict):
            errors.append("an item is not a mapping")
            continue
        name = str(item.get("name", ""))
        label = f"adapter {name or '?'}"
        if not _ADAPTER_NAME.match(name):
            errors.append(f"{label}: invalid name")
        if name in seen:
            errors.append(f"{label}: declared twice")
        seen.add(name)
        source = str(item.get("source", ""))
        if source.startswith("hf:"):
            if not _ADAPTER_HF.match(source):
                errors.append(f"{label}: source must be hf:<org>/<repo>@<full 40-hex commit SHA>")
        elif not source.startswith("/") or ".." in source.split("/"):
            errors.append(f"{label}: source must be hf:...@<sha> or an absolute host path")
        elif not item.get("license"):
            errors.append(f"{label}: a local source needs a license")
        if item.get("format") not in ("gguf", "peft"):
            errors.append(f"{label}: format must be gguf (llama.cpp) or peft (vLLM)")
        try:
            scale = float(item.get("scale", 1.0))
        except (TypeError, ValueError):
            scale = -1.0
        if not 0.0 <= scale <= 4.0:
            errors.append(f"{label}: scale must be between 0 and 4")
    return errors


_ADAPTER_MUTABLE = ("scale", "expose_as", "allowed_users", "allowed_groups", "attached")


def _adapter_desired(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "scale": float(item.get("scale", 1.0)),
        "expose_as": item.get("expose_as") or None,
        "allowed_users": sorted(item.get("allowed_users") or []),
        "allowed_groups": sorted(item.get("allowed_groups") or []),
        "attached": bool(item.get("attached", True)),
    }


def adapter_plan(declared: Any, current: Any, prune: bool = False) -> dict[str, Any]:
    """What ``localai_lora_adapters`` changes, from ``local-ai --json models adapters list``.

    Returns ``{"add": [...], "update": [...], "remove": [names], "conflicts": [messages]}``:
    ``add`` = declared adapters not registered; ``update`` = registered ones whose scale,
    public name, allow-lists or attachment differ; ``conflicts`` = registered with another
    base model, format or pinned source (never replaced silently: remove first);
    ``remove`` = registered but not declared, only with ``prune``."""
    rows = {}
    if isinstance(current, dict):
        rows = {str(r.get("name")): r for r in current.get("adapters") or [] if isinstance(r, dict)}
    out: dict[str, Any] = {"add": [], "update": [], "remove": [], "conflicts": []}
    names = set()
    for item in declared or []:
        name = str(item["name"])
        names.add(name)
        row = rows.get(name)
        if row is None:
            out["add"].append(item)
            continue
        source = str(item.get("source", ""))
        pinned = source.startswith("hf:")
        same_source = row.get("source") == source if pinned else row.get("source") == "local"
        if row.get("base") != item.get("base_model") or row.get("format") != item.get("format") or not same_source:
            out["conflicts"].append(
                f"adapter {name}: registered with base {row.get('base')}, format "
                f"{row.get('format')}, source {row.get('source')}: remove it first"
            )
            continue
        have = {
            "scale": float(row.get("scale", 1.0)),
            "expose_as": row.get("expose_as") or None,
            "allowed_users": sorted(row.get("allowed_users") or []),
            "allowed_groups": sorted(row.get("allowed_groups") or []),
            "attached": bool(row.get("attached")),
        }
        if have != _adapter_desired(item):
            out["update"].append(item)
    if prune:
        out["remove"] = sorted(n for n in rows if n not in names)
    return out


def adapter_add_args(item: dict[str, Any]) -> list[str]:
    """Arguments of ``local-ai models adapters add`` for one ``localai_lora_adapters`` item."""
    args = [
        "models", "adapters", "add", str(item["name"]),
        "--base", str(item["base_model"]),
        "--source", str(item["source"]),
        "--format", str(item["format"]),
        "--scale", str(float(item.get("scale", 1.0))),
    ]  # fmt: skip
    if item.get("license"):
        args += ["--license", str(item["license"])]
    if item.get("expose_as"):
        args += ["--expose-as", str(item["expose_as"])]
    if item.get("file"):
        args += ["--file", str(item["file"])]
    for user in item.get("allowed_users") or []:
        args += ["--allow-user", str(user)]
    for group in item.get("allowed_groups") or []:
        args += ["--allow-group", str(group)]
    if item.get("accept_license"):
        args.append("--accept-license")
    args.append("--attach" if item.get("attached", True) else "--no-attach")
    return args


class FilterModule:
    """Ansible filter plugin entry point."""

    def filters(self) -> dict[str, Any]:
        return {
            "cli_json": cli_json,
            "install_changes": install_changes,
            "ss_listeners": ss_listeners,
            "exposure_violations": exposure_violations,
            "check_summary": check_summary,
            "prune": prune,
            "chat_names": chat_names,
            "mount_for": mount_for,
            "runtime_endpoint": runtime_endpoint,
            "http_check": http_check,
            "missing_headers": missing_headers,
            "new_operations": new_operations,
            "secret_values": secret_values,
            "iac_patterns": iac_patterns,
            "secret_violations": secret_violations,
            "sso_assignments": sso_assignments,
            "alert_set_args": alert_set_args,
            "adapter_plan": adapter_plan,
            "adapter_errors": adapter_errors,
            "adapter_add_args": adapter_add_args,
        }
