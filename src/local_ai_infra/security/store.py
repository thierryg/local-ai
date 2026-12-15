"""Persisted results under ``/var/lib/local-ai/security`` (mode 0640, rotation, latest pointers).

Layout::

    /var/lib/local-ai/security/sbom-<UTC>.cdx.json      CycloneDX SBOM
    /var/lib/local-ai/security/sbom-<UTC>.spdx.json     SPDX SBOM
    /var/lib/local-ai/security/scan-<UTC>.json          scan report (JSON)
    /var/lib/local-ai/security/scan-<UTC>.vdr.cdx.json  scan as CycloneDX VDR
    /var/lib/local-ai/security/latest.json              pointers to the newest of each kind

The newest ``KEEP`` files of each kind are kept; older ones are deleted at write time.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.security.types import SbomFormat, SbomResult

KEEP = 20
MODE = 0o640


def security_dir(paths: Paths) -> Path:
    return paths.state / "security"


def _pointer_file(paths: Paths) -> Path:
    return security_dir(paths) / "latest.json"


def read_pointers(paths: Paths) -> dict[str, Any]:
    try:
        data = json.loads(_pointer_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update_pointer(paths: Paths, key: str, value: dict[str, Any]) -> None:
    data = read_pointers(paths)
    data[key] = value
    atomic_write(_pointer_file(paths), json.dumps(data, indent=2, sort_keys=True).encode(), MODE)


def stamp_of(created_at: str) -> str:
    """``2026-12-15T13:01:57Z`` -> ``20261215T130157Z`` (file-name safe, sortable)."""
    return created_at.replace("-", "").replace(":", "")


def write_document(paths: Paths, name: str, doc: dict[str, Any]) -> tuple[Path, str]:
    data = json.dumps(doc, indent=2, sort_keys=False).encode() + b"\n"
    path = security_dir(paths) / name
    security_dir(paths).mkdir(parents=True, exist_ok=True, mode=0o750)
    atomic_write(path, data, MODE)
    return path, hashlib.sha256(data).hexdigest()


def rotate(paths: Paths, pattern: str, keep: int = KEEP) -> list[Path]:
    files = sorted(security_dir(paths).glob(pattern), key=lambda p: p.name, reverse=True)
    removed = []
    for old in files[keep:]:
        old.unlink(missing_ok=True)
        old.with_name(old.name + ".meta").unlink(missing_ok=True)
        removed.append(old)
    return removed


def save_sbom(paths: Paths, result: SbomResult) -> None:
    rotate(paths, f"sbom-*{result.format.suffix}")
    _update_pointer(paths, f"sbom_{result.format.value}", result.to_dict())
    _update_pointer(paths, "sbom", result.to_dict())
    meta = result.path.with_name(result.path.name + ".meta")
    atomic_write(meta, json.dumps(result.to_dict(), sort_keys=True).encode(), MODE)


def list_sbom_results(paths: Paths) -> list[SbomResult]:
    out: list[SbomResult] = []
    base = security_dir(paths)
    if not base.is_dir():
        return out
    for fmt in SbomFormat:
        for path in base.glob(f"sbom-*{fmt.suffix}"):
            out.append(_sbom_result(path, fmt))
    return sorted(out, key=lambda r: r.created_at, reverse=True)


def _sbom_result(path: Path, fmt: SbomFormat) -> SbomResult:
    meta = path.with_name(path.name + ".meta")
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        return SbomResult(
            path=path,
            format=fmt,
            component_count=int(data["component_count"]),
            created_at=str(data["created_at"]),
            sha256=str(data["sha256"]),
            engine=str(data.get("engine", "builtin")),
            spec_version=str(data.get("spec_version", "")),
        )
    except (OSError, ValueError, KeyError):
        raw = path.read_bytes()
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = {}
        count = len(doc.get("components", []) or doc.get("packages", []) or [])
        created = (
            (doc.get("metadata") or {}).get("timestamp")
            or (doc.get("creationInfo") or {}).get("created")
            or ""
        )
        return SbomResult(path, fmt, count, str(created), hashlib.sha256(raw).hexdigest())


def save_scan(paths: Paths, report: dict[str, Any], vdr: dict[str, Any] | None) -> Path:
    stamp = stamp_of(str(report["created_at"]))
    path, digest = write_document(paths, f"scan-{stamp}.json", report)
    if vdr is not None:
        write_document(paths, f"scan-{stamp}.vdr.cdx.json", vdr)
    rotate(paths, "scan-*Z.json")
    rotate(paths, "scan-*.vdr.cdx.json")
    _update_pointer(
        paths,
        "scan",
        {
            "path": str(path),
            "sha256": digest,
            "created_at": report["created_at"],
            "status": report.get("status"),
            "totals": report.get("totals"),
        },
    )
    return path


def load_json(path: str | os.PathLike[str] | None) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None
