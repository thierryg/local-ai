"""CycloneDX 1.7 JSON rendering (ECMA-424; latest release 1.7.2, 2026-09-17, verified on
https://github.com/CycloneDX/specification/releases on 2026-12-15).

* ML-BOM: installed models are ``machine-learning-model`` components with a ``modelCard``;
  their weight files are ``file`` components carrying SHA-256 hashes, linked through the
  ``dependencies`` graph.
* The scan report can be exported as a CycloneDX VDR: the same BOM plus a
  ``vulnerabilities`` array (``affects`` -> bom-ref), the format consumed by Dependency-Track.
* Output is validated in the tests against the vendored official JSON schema
  (``config/security/schemas/bom-1.7.schema.json``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from local_ai_infra import __version__
from local_ai_infra.security.findings import Finding
from local_ai_infra.security.types import Component, Inventory, Kind

SPEC_VERSION = "1.7"
SCHEMA_URL = "http://cyclonedx.org/schema/bom-1.7.schema.json"


def _license(value: str) -> dict[str, Any]:
    if value.startswith("expr:"):
        return {"expression": value[5:]}
    if value.startswith("name:"):
        return {"license": {"name": value[5:]}}
    return {"license": {"id": value}}


def _licenses(values: list[str]) -> list[dict[str, Any]]:
    exprs = [v for v in values if v.startswith("expr:")]
    if exprs:  # CycloneDX: an expression must be the only entry
        return [_license(exprs[0])]
    return [_license(v) for v in values]


def component(comp: Component) -> dict[str, Any]:
    data: dict[str, Any] = {"type": comp.type, "bom-ref": comp.bom_ref, "name": comp.name}
    if comp.group:
        data["group"] = comp.group
    if comp.version:
        data["version"] = comp.version
    if comp.supplier:
        data["supplier"] = {"name": comp.supplier}
    if comp.description:
        data["description"] = comp.description
    if comp.licenses:
        data["licenses"] = _licenses(comp.licenses)
    if comp.hashes:
        data["hashes"] = [{"alg": k, "content": v} for k, v in sorted(comp.hashes.items())]
    if comp.purl:
        data["purl"] = comp.purl
    if comp.cpe:
        data["cpe"] = comp.cpe
    if comp.external_refs:
        data["externalReferences"] = [{"type": t, "url": u} for t, u in comp.external_refs]
    if comp.model_card and comp.type == "machine-learning-model":
        data["modelCard"] = comp.model_card
    props = {
        "local-ai:kind": comp.kind.value,
        "local-ai:ecosystem": comp.ecosystem or "",
        "local-ai:package": comp.package_name or "",
        "local-ai:source-package": comp.source_package or "",
        "local-ai:source-version": comp.source_version or "",
        **comp.properties,
    }
    data["properties"] = [{"name": k, "value": str(v)} for k, v in sorted(props.items()) if v]
    return data


def render(
    inventory: Inventory,
    *,
    created_at: str,
    serial: str | None = None,
    findings: Iterable[Finding] | None = None,
) -> dict[str, Any]:
    tool_ref = next((c.bom_ref for c in inventory.components if c.kind.value == "tool"), None)
    props = [{"name": k, "value": v} for k, v in sorted(inventory.host.items())]
    props += [{"name": f"local-ai:os:{k}", "value": v} for k, v in inventory.distro.items() if v]
    props += [{"name": "local-ai:note", "value": n} for n in inventory.notes]
    bom: dict[str, Any] = {
        "$schema": SCHEMA_URL,
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": serial or f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": created_at,
            "tools": {
                "components": [
                    {
                        "type": "application",
                        "group": "local-ai-infra",
                        "name": "local-ai security sbom",
                        "version": __version__,
                    }
                ]
            },
            "lifecycles": [{"phase": "operations"}],
            "properties": props,
        },
        "components": [component(c) for c in inventory.components],
    }
    if tool_ref:
        bom["metadata"]["component"] = {
            "type": "application",
            "bom-ref": "host",
            "name": "local-ai inference server",
            "version": __version__,
        }
    refs = {c.bom_ref for c in inventory.components}
    deps = [
        {"ref": c.bom_ref, "dependsOn": sorted(d for d in c.depends_on if d in refs)}
        for c in inventory.components
        if c.depends_on
    ]
    if tool_ref:
        deps.append({"ref": "host", "dependsOn": [tool_ref]})
    if deps:
        bom["dependencies"] = deps
    if findings is not None:
        bom["vulnerabilities"] = [vulnerability(f) for f in findings if f.component_ref in refs]
    return bom


_RATING_METHOD = {"4.0": "CVSSv4", "3.1": "CVSSv31", "3.0": "CVSSv3"}


def vulnerability(finding: Finding) -> dict[str, Any]:
    source = next((s for s in finding.sources if s.role == "record"), None) or (
        finding.sources[0] if finding.sources else None
    )
    data: dict[str, Any] = {
        "bom-ref": f"vuln:{finding.id}:{finding.component_ref}",
        "id": finding.id,
        "description": finding.summary[:2000] if finding.summary else None,
        "affects": [{"ref": finding.component_ref}],
    }
    if source is not None:
        data["source"] = {"name": source.name, "url": source.url}
    ratings = []
    for c in finding.cvss:
        rating: dict[str, Any] = {
            "method": _RATING_METHOD.get(c.version, "other"),
            "vector": c.vector,
            "source": {"name": c.source or "CVSS"},
        }
        if c.score is not None:
            rating["score"] = c.score
            rating["severity"] = c.severity.label
        ratings.append(rating)
    if not ratings:
        ratings.append({"severity": finding.severity.label, "method": "other"})
    data["ratings"] = ratings
    cwes = [int(c.split("-", 1)[1]) for c in finding.cwes if c.split("-", 1)[-1].isdigit()]
    if cwes:
        data["cwes"] = cwes
    if finding.aliases:
        data["references"] = [
            {"id": a, "source": {"name": "GitHub" if a.startswith("GHSA-") else "alias"}}
            for a in finding.aliases
        ]
    if finding.fixed:
        data["recommendation"] = finding.advice()
    if finding.record_published:
        data["published"] = finding.record_published
    if finding.record_updated:
        data["updated"] = finding.record_updated
    if finding.suppression:
        data["analysis"] = {
            "state": finding.suppression.get("state", "not_affected"),
            "detail": finding.suppression.get("justification", ""),
        }
        if finding.suppression.get("vex_justification"):
            data["analysis"]["justification"] = finding.suppression["vex_justification"]
    return {k: v for k, v in data.items() if v is not None}


def components_from_bom(doc: dict[str, Any]) -> list[Component]:
    """Rebuild scanner components from a CycloneDX BOM written by :func:`render`."""
    out = []
    for item in doc.get("components", []) or []:
        props = {p.get("name"): p.get("value") for p in item.get("properties", []) or []}
        kind = props.pop("local-ai:kind", None)
        if kind not in {k.value for k in Kind}:
            kind = Kind.EXTERNAL.value
        comp = Component(
            bom_ref=str(item.get("bom-ref") or item.get("purl") or item.get("name")),
            kind=Kind(kind),
            name=str(item.get("name", "")),
            version=item.get("version"),
            type=str(item.get("type", "library")),
            purl=item.get("purl"),
            ecosystem=props.pop("local-ai:ecosystem", None) or None,
            package_name=props.pop("local-ai:package", None) or None,
            source_package=props.pop("local-ai:source-package", None) or None,
            source_version=props.pop("local-ai:source-version", None) or None,
            hashes={h["alg"]: h["content"] for h in item.get("hashes", []) or []},
            properties={k: str(v) for k, v in props.items() if k},
        )
        out.append(comp)
    return out
