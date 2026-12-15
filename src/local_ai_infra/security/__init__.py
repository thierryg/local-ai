"""SBOM generation and vulnerability checks for the whole installation, AI models included.

Public API (stable names, used by the web console and the CLI)::

    from local_ai_infra.security import (
        generate_sbom, scan_vulnerabilities, scan_models, latest_results, list_sboms,
        SbomFormat, list_suppressions, add_suppression,
    )

Long operations are synchronous; the web console runs them in its job manager.
See ``docs/security/sbom-and-vulnerabilities.md``.
"""

from __future__ import annotations

from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.security import store
from local_ai_infra.security.models_check import ModelSecurityReport, scan_models
from local_ai_infra.security.sbom import generate_sbom, list_sboms
from local_ai_infra.security.scan import ScanReport, scan_vulnerabilities
from local_ai_infra.security.suppressions import add_suppression, list_suppressions
from local_ai_infra.security.types import SbomFormat, SbomResult


def latest_results(ctx: AppContext) -> dict[str, Any]:
    """Latest SBOM metadata and latest scan report (``{}`` parts when none yet)."""
    pointers = store.read_pointers(ctx.paths)
    scan_ptr = pointers.get("scan") or {}
    report = store.load_json(scan_ptr.get("path")) or {}
    return {
        "sbom": pointers.get("sbom"),
        "sbom_cyclonedx": pointers.get("sbom_cyclonedx"),
        "sbom_spdx": pointers.get("sbom_spdx"),
        "scan": scan_ptr or None,
        "report": report,
        "models": report.get("models", []),
        "suppressions": list_suppressions(ctx),
    }


__all__ = [
    "ModelSecurityReport",
    "SbomFormat",
    "SbomResult",
    "ScanReport",
    "add_suppression",
    "generate_sbom",
    "latest_results",
    "list_sboms",
    "list_suppressions",
    "scan_models",
    "scan_vulnerabilities",
]
