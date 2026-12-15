"""SPDX 2.3 JSON rendering (secondary export).

SPDX 3.0.1 is the current SPDX release, but 2.3 JSON remains the version accepted by most
consumers (GitHub dependency graph import, Dependency-Track, grype/syft); the output is
validated in the tests against the official 2.3 JSON schema vendored under
``config/security/schemas/spdx-2.3.schema.json``.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from local_ai_infra import __version__
from local_ai_infra.security.types import Component, Inventory

_ID_CHARS = re.compile(r"[^A-Za-z0-9.-]+")
_PURPOSE = {
    "application": "APPLICATION",
    "library": "LIBRARY",
    "container": "CONTAINER",
    "operating-system": "OPERATING-SYSTEM",
    "device-driver": "SOURCE",
    "file": "FILE",
    "machine-learning-model": "OTHER",
}
_ALG = {"SHA-256": "SHA256", "SHA-1": "SHA1", "SHA-512": "SHA512"}


def spdx_id(bom_ref: str, used: dict[str, str]) -> str:
    if bom_ref in used:
        return used[bom_ref]
    base = "SPDXRef-" + _ID_CHARS.sub("-", bom_ref).strip("-")[:120]
    candidate, n = base, 1
    while candidate in used.values():
        n += 1
        candidate = f"{base}-{n}"
    used[bom_ref] = candidate
    return candidate


def _license(values: list[str]) -> str:
    ids = [v for v in values if not v.startswith("name:")]
    if not ids:
        return "NOASSERTION"
    texts = [v[5:] if v.startswith("expr:") else v for v in ids]
    return texts[0] if len(texts) == 1 else " AND ".join(f"({t})" for t in texts)


def package(comp: Component, ident: str) -> dict[str, Any]:
    data: dict[str, Any] = {
        "SPDXID": ident,
        "name": comp.name,
        "downloadLocation": "NOASSERTION",
        "filesAnalyzed": False,
        "licenseConcluded": "NOASSERTION",
        "licenseDeclared": _license(comp.licenses),
        "copyrightText": "NOASSERTION",
        "primaryPackagePurpose": _PURPOSE.get(comp.type, "OTHER"),
    }
    if comp.version:
        data["versionInfo"] = comp.version
    if comp.supplier:
        data["supplier"] = f"Organization: {comp.supplier}"
    if comp.description:
        data["summary"] = comp.description
    checksums = [
        {"algorithm": _ALG[k], "checksumValue": v} for k, v in comp.hashes.items() if k in _ALG
    ]
    if checksums:
        data["checksums"] = checksums
    refs = []
    if comp.purl:
        refs.append(
            {
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceType": "purl",
                "referenceLocator": comp.purl,
            }
        )
    if comp.cpe:
        refs.append(
            {
                "referenceCategory": "SECURITY",
                "referenceType": "cpe23Type",
                "referenceLocator": comp.cpe,
            }
        )
    if refs:
        data["externalRefs"] = refs
    names = [v[5:] for v in comp.licenses if v.startswith("name:")]
    comment = [f"kind={comp.kind.value}"] + [f"{k}={v}" for k, v in comp.properties.items() if v]
    if names:
        comment.append("license names: " + "; ".join(names))
    data["comment"] = "; ".join(comment)[:2000]
    return data


def render(
    inventory: Inventory, *, created_at: str, namespace_id: str | None = None
) -> dict[str, Any]:
    used: dict[str, str] = {}
    packages = []
    for comp in inventory.components:
        packages.append(package(comp, spdx_id(comp.bom_ref, used)))
    relationships: list[dict[str, str]] = []
    tool = next((c for c in inventory.components if c.kind.value == "tool"), None)
    if tool is not None:
        relationships.append(
            {
                "spdxElementId": "SPDXRef-DOCUMENT",
                "relationshipType": "DESCRIBES",
                "relatedSpdxElement": used[tool.bom_ref],
            }
        )
    for comp in inventory.components:
        for dep in comp.depends_on:
            if dep in used:
                relationships.append(
                    {
                        "spdxElementId": used[comp.bom_ref],
                        "relationshipType": "DEPENDS_ON",
                        "relatedSpdxElement": used[dep],
                    }
                )
    host = ", ".join(f"{k}={v}" for k, v in inventory.host.items())
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": "local-ai inference server",
        "documentNamespace": f"urn:uuid:{namespace_id or uuid.uuid4()}",
        "creationInfo": {
            "created": created_at,
            "creators": [f"Tool: local-ai-infra-{__version__}"],
            "comment": f"host: {host}; os: {inventory.distro.get('pretty_name', '')}",
        },
        "packages": packages,
        "relationships": relationships,
    }
