"""SBOM generation on the server (builtin engine, or Anchore ``syft`` when installed)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import PrecheckError, UsageError
from local_ai_infra.security import cyclonedx, spdx, store
from local_ai_infra.security.inventory import HardwareProbe, collect_inventory
from local_ai_infra.security.net import iso, utc_now
from local_ai_infra.security.types import Inventory, SbomFormat, SbomResult

ENGINES = ("builtin", "syft")


def coerce_format(fmt: SbomFormat | str) -> SbomFormat:
    if isinstance(fmt, SbomFormat):
        return fmt
    try:
        return SbomFormat(str(fmt).lower())
    except ValueError as exc:
        raise UsageError(f"unknown SBOM format {fmt!r}", hint="cyclonedx or spdx") from exc


def syft_document(ctx: AppContext, fmt: SbomFormat) -> dict[str, Any]:
    """Full-filesystem SBOM from syft (never downloaded by local-ai)."""
    binary = ctx.cmd.which("syft")
    if binary is None:
        raise PrecheckError(
            "syft is not installed",
            hint="install syft from https://github.com/anchore/syft releases, or use "
            "--engine builtin",
        )
    output = "cyclonedx-json" if fmt is SbomFormat.CYCLONEDX else "spdx-json"
    target = f"dir:{ctx.paths.root}"
    result = ctx.cmd.run([binary, "scan", target, "-o", output, "-q"], mutating=False, timeout=3600)
    try:
        data = json.loads(result.stdout)
    except ValueError as exc:
        raise PrecheckError("syft did not produce JSON") from exc
    if not isinstance(data, dict):
        raise PrecheckError("syft produced an unexpected document")
    return data


def merge_syft(ours: dict[str, Any], theirs: dict[str, Any], fmt: SbomFormat) -> dict[str, Any]:
    """Attach syft's components that we do not already describe (deduplicated by purl)."""
    if fmt is SbomFormat.CYCLONEDX:
        known = {c.get("purl") for c in ours["components"] if c.get("purl")}
        refs = {c.get("bom-ref") for c in ours["components"]}
        for comp in theirs.get("components", []) or []:
            if comp.get("purl") in known or comp.get("bom-ref") in refs:
                continue
            props = list(comp.get("properties", []))
            props.append({"name": "local-ai:engine", "value": "syft"})
            comp["properties"] = props
            ours["components"].append(comp)
            refs.add(comp.get("bom-ref"))
        ours["metadata"]["properties"].append({"name": "local-ai:engine", "value": "builtin+syft"})
        return ours
    known = {
        r.get("referenceLocator") for p in ours["packages"] for r in p.get("externalRefs", []) or []
    }
    ids = {p["SPDXID"] for p in ours["packages"]}
    for pkg in theirs.get("packages", []) or []:
        locs = {r.get("referenceLocator") for r in pkg.get("externalRefs", []) or []}
        if locs & known or pkg.get("SPDXID") in ids:
            continue
        ours["packages"].append(pkg)
        ids.add(pkg["SPDXID"])
    return ours


def render(inventory: Inventory, fmt: SbomFormat, created_at: str) -> dict[str, Any]:
    if fmt is SbomFormat.CYCLONEDX:
        return cyclonedx.render(inventory, created_at=created_at, serial=f"urn:uuid:{uuid.uuid4()}")
    return spdx.render(inventory, created_at=created_at)


def generate_sbom(
    ctx: AppContext,
    fmt: SbomFormat | str = SbomFormat.CYCLONEDX,
    include_os_packages: bool = True,
    engine: str = "builtin",
    *,
    output: Path | None = None,
    hash_hostname: bool = True,
    inventory: Inventory | None = None,
    hardware: HardwareProbe | None = None,
) -> SbomResult:
    """Generate, persist (0640, rotated) and return an SBOM of this installation."""
    fmt = coerce_format(fmt)
    if engine not in ENGINES:
        raise UsageError(f"unknown SBOM engine {engine!r}", hint=", ".join(ENGINES))
    created_at = iso(utc_now())
    ctx.console.step(
        f"collecting components (OS packages: {'yes' if include_os_packages else 'no'})"
    )
    inv = inventory or collect_inventory(
        ctx,
        include_os_packages=include_os_packages,
        hash_hostname=hash_hostname,
        hardware=hardware,
    )
    for note in inv.notes:
        ctx.console.verbose(note)
    doc = render(inv, fmt, created_at)
    if engine == "syft":
        doc = merge_syft(doc, syft_document(ctx, fmt), fmt)
    count = len(doc.get("components", []) if fmt is SbomFormat.CYCLONEDX else doc["packages"])
    name = f"sbom-{store.stamp_of(created_at)}{fmt.suffix}"
    path, digest = store.write_document(ctx.paths, name, doc)
    result = SbomResult(
        path=path,
        format=fmt,
        component_count=count,
        created_at=created_at,
        sha256=digest,
        engine=engine,
        spec_version=cyclonedx.SPEC_VERSION if fmt is SbomFormat.CYCLONEDX else "SPDX-2.3",
    )
    store.save_sbom(ctx.paths, result)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(path.read_bytes())
    ctx.console.ok(f"SBOM written: {path} ({count} components, sha256 {digest[:16]}...)")
    return result


def list_sboms(ctx: AppContext) -> list[SbomResult]:
    return store.list_sbom_results(ctx.paths)
