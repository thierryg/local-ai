"""Filters used by the localai.infra roles to read the output of the ``local-ai`` CLI.

The roles never re-implement the tool: they run it with ``--json`` and use these filters to
turn its documented output into facts (changed/failed, listeners, check summaries).
Every filter is pure (no I/O) and unit tested in ``tests/iac/unit``.
"""

from __future__ import annotations

import ipaddress
import json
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
            "mount_for": mount_for,
            "runtime_endpoint": runtime_endpoint,
            "http_check": http_check,
            "missing_headers": missing_headers,
            "new_operations": new_operations,
        }
