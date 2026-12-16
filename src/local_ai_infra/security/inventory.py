# ruff: noqa: PLC0415 - peer subsystems are imported lazily (heavy, optional at import time)
"""Collect every component of the installation for the SBOM and the scanner.

Covered: the local-ai-infra package and its Python environment, inference runtimes
(llama.cpp, vLLM, Ollama), the monitoring/logging stack, the web console (Caddy), OS
packages, kernel and accelerator drivers, installed models (weights with SHA-256) and the
version pins the installer would deploy (``pins``: scanned too, never in the SBOM).
"""

from __future__ import annotations

import hashlib
import importlib.metadata as md
import os
import platform
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement

from local_ai_infra import __version__
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.distributions.os_release import read_os_release
from local_ai_infra.security import licenses, ospkg
from local_ai_infra.security import purl as purl_mod
from local_ai_infra.security.types import Component, Inventory, Kind

TOOL_NAME = "local-ai-infra"
TOOL_REF = f"pkg:pypi/{TOOL_NAME}@{__version__}"
HardwareProbe = Callable[[AppContext], dict[str, Any]]


def _meta(meta: md.PackageMetadata, key: str) -> str | None:
    # PackageMetadata (a Protocol) has no .get() in typeshed, only __contains__/__getitem__.
    value = meta[key] if key in meta else None  # noqa: SIM401
    return str(value) if value else None


def _python_licenses(meta: md.PackageMetadata) -> list[str]:
    expression = _meta(meta, "License-Expression")
    if expression:
        found = licenses.normalize(expression)
        return [found] if found else []
    out = []
    for classifier in meta.get_all("Classifier") or []:
        if classifier in licenses.CLASSIFIERS:
            out.append(licenses.CLASSIFIERS[classifier])
    if not out:
        found = licenses.normalize(_meta(meta, "License"))
        if found:
            out.append(found)
    return sorted(set(out))


def python_components() -> list[Component]:
    """The running interpreter's environment (the tool venv): importlib.metadata."""
    seen: dict[str, Component] = {}
    requires: dict[str, list[str]] = {}
    for dist in md.distributions():
        name = _meta(dist.metadata, "Name")
        if not name:
            continue
        key = purl_mod.pep503(name)
        if key in seen:
            continue
        version = dist.version
        is_tool = key == TOOL_NAME
        comp = Component(
            bom_ref=purl_mod.pypi(name, version),
            kind=Kind.TOOL if is_tool else Kind.PYTHON,
            name=name,
            version=version,
            type="application" if is_tool else "library",
            purl=purl_mod.pypi(name, version),
            description=(_meta(dist.metadata, "Summary") or "")[:200] or None,
            licenses=_python_licenses(dist.metadata),
            ecosystem="pip",
            package_name=key,
        )
        home = _meta(dist.metadata, "Home-page")
        if home and home.startswith("https://"):
            comp.external_refs.append(("website", home))
        seen[key] = comp
        deps = []
        for raw in dist.requires or []:
            try:
                req = Requirement(raw)
            except InvalidRequirement:
                continue
            if req.marker is not None:
                try:
                    if not req.marker.evaluate({"extra": ""}):
                        continue
                except (ValueError, KeyError):
                    continue
            deps.append(purl_mod.pep503(req.name))
        requires[key] = deps
    for key, comp in seen.items():
        comp.depends_on = sorted({seen[d].bom_ref for d in requires.get(key, []) if d in seen})
    if TOOL_NAME not in seen:
        seen[TOOL_NAME] = Component(
            bom_ref=TOOL_REF,
            kind=Kind.TOOL,
            name=TOOL_NAME,
            version=__version__,
            type="application",
            purl=TOOL_REF,
            licenses=["MIT"],
            ecosystem="pip",
            package_name=TOOL_NAME,
        )
    return list(seen.values())


def runtime_components(ctx: AppContext, notes: list[str]) -> list[Component]:
    from local_ai_infra.runtimes import get_runtime, load_versions, runtime_names

    try:
        pins = load_versions()
    except LocalAIError as exc:
        notes.append(f"runtime pins unreadable: {exc.message}")
        return []
    out: list[Component] = []
    for name in runtime_names():
        try:
            runtime = get_runtime(name, pins)
            status = runtime.detect(ctx)
        except (LocalAIError, OSError) as exc:
            notes.append(f"runtime {name}: detection failed: {exc}")
            continue
        if not status.installed:
            continue
        version = status.version or "unknown"
        props = {"local-ai:runtime:running": str(status.running).lower()}
        if name == "llama.cpp":
            release: dict[str, Any] = {}
            installed_release = getattr(runtime, "installed_release", None)
            if callable(installed_release):
                release = installed_release(ctx) or {}
            build = str(
                release.get("build")
                or (pins.llama_cpp.build if version == pins.llama_cpp.version else "")
            )
            props["local-ai:llama.cpp:semver"] = version
            if release.get("backend"):
                props["local-ai:llama.cpp:backend"] = str(release["backend"])
            ver = build or version
            comp = Component(
                bom_ref=f"runtime:llama.cpp@{ver}",
                kind=Kind.RUNTIME,
                name="llama.cpp",
                version=ver,
                type="application",
                purl=purl_mod.github("ggml-org", "llama.cpp", ver),
                licenses=["MIT"],
                supplier="ggml-org",
                ecosystem="llama.cpp",
                package_name="llama.cpp",
                properties=props,
            )
            comp.external_refs.append(("vcs", "https://github.com/ggml-org/llama.cpp"))
        elif name == "vllm":
            pin = pins.vllm
            comp = Component(
                bom_ref=f"runtime:vllm@{version}",
                kind=Kind.RUNTIME,
                name="vllm",
                version=version,
                type="container",
                purl=purl_mod.docker(pin.image, pin.digest or f"v{version}"),
                licenses=["Apache-2.0"],
                supplier="vllm-project",
                ecosystem="pip",
                package_name="vllm",
                properties={**props, "local-ai:image": pin.reference},
            )
            if pin.digest:
                comp.hashes["SHA-256"] = pin.digest.split(":", 1)[1]
        else:
            ver = version.removeprefix("v")
            comp = Component(
                bom_ref=f"runtime:ollama@{ver}",
                kind=Kind.RUNTIME,
                name="ollama",
                version=ver,
                type="application",
                purl=purl_mod.github("ollama", "ollama", f"v{ver}"),
                licenses=["MIT"],
                supplier="ollama",
                ecosystem="go",
                package_name="github.com/ollama/ollama",
                properties=props,
            )
        out.append(comp)
    return out


def pin_components(notes: list[str]) -> list[Component]:
    """What the installer deploys (scanned so CI catches a vulnerable pin before install)."""
    from local_ai_infra.runtimes import load_versions

    try:
        pins = load_versions()
    except LocalAIError as exc:
        notes.append(f"runtime pins unreadable: {exc.message}")
        return []
    return [
        Component(
            "pin:llama.cpp",
            Kind.RUNTIME,
            "llama.cpp",
            pins.llama_cpp.build,
            ecosystem="llama.cpp",
            package_name="llama.cpp",
            properties={"local-ai:pin": "config/runtime-versions.toml"},
        ),
        Component(
            "pin:vllm",
            Kind.RUNTIME,
            "vllm",
            pins.vllm.version,
            ecosystem="pip",
            package_name="vllm",
            properties={"local-ai:pin": "config/runtime-versions.toml"},
        ),
        Component(
            "pin:ollama",
            Kind.RUNTIME,
            "ollama",
            pins.ollama.version,
            ecosystem="go",
            package_name="github.com/ollama/ollama",
            properties={"local-ai:pin": "config/runtime-versions.toml"},
        ),
    ]


_GITHUB_PROJECTS = {
    "node_exporter": ("prometheus", "node_exporter"),
    "smartctl_exporter": ("prometheus-community", "smartctl_exporter"),
    "prometheus": ("prometheus", "prometheus"),
    "alertmanager": ("prometheus", "alertmanager"),
    "loki": ("grafana", "loki"),
    "alloy": ("grafana", "alloy"),
    "grafana": ("grafana", "grafana"),
}


def monitoring_components(ctx: AppContext, notes: list[str]) -> list[Component]:
    from local_ai_infra.monitoring.stack.catalog import load_catalog

    try:
        catalog = load_catalog()
    except LocalAIError as exc:
        notes.append(f"monitoring catalog unreadable: {exc.message}")
        return []
    out = []
    for key, spec in catalog.items():
        current = ctx.paths.opt / key / "current"
        if not current.is_symlink() and not current.is_dir():
            continue
        version = os.path.basename(os.path.realpath(current)) or spec.version
        owner, repo = _GITHUB_PROJECTS.get(key, ("", key))
        purl = (
            purl_mod.github(owner, repo, f"v{version}") if owner else purl_mod.generic(key, version)
        )
        name = key.replace("_", "-") if key in ("dcgm_exporter",) else key
        comp = Component(
            bom_ref=f"monitoring:{key}@{version}",
            kind=Kind.MONITORING,
            name=name,
            version=version,
            type="application",
            purl=purl,
            licenses=[licenses.normalize(spec.license) or f"name:{spec.license}"],
            ecosystem="github",
            package_name=key,
            properties={"local-ai:install-dir": str(current)},
        )
        if spec.url:
            comp.properties["local-ai:source-url"] = spec.url.format(version=version, arch="{arch}")
        out.append(comp)
    return out


def caddy_components(ctx: AppContext, notes: list[str]) -> list[Component]:
    try:
        from local_ai_infra.webadmin.caddy import load_versions as caddy_versions

        pin = caddy_versions()["caddy"]
    except (ImportError, LocalAIError, KeyError, OSError) as exc:
        notes.append(f"Caddy pin unreadable: {exc}")
        return []
    version = str(pin.get("version", ""))
    binary = ctx.paths.opt / "caddy" / version / "caddy"
    if not binary.exists():
        return []
    return [
        Component(
            bom_ref=f"web:caddy@{version}",
            kind=Kind.WEB,
            name="caddy",
            version=version,
            type="application",
            purl=purl_mod.github("caddyserver", "caddy", f"v{version}"),
            licenses=[str(pin.get("license", "Apache-2.0"))],
            supplier="caddyserver",
            ecosystem="go",
            package_name="github.com/caddyserver/caddy/v2",
            properties={"local-ai:binary": str(binary)},
        )
    ]


def _hardware(ctx: AppContext) -> dict[str, Any]:
    from local_ai_infra.hardware import collect_inventory

    return collect_inventory(ctx).to_dict()


def platform_components(hw: dict[str, Any], distro: ospkg.Distro, pretty: str) -> list[Component]:
    out = []
    osinfo = hw.get("os") or {}
    if distro.id:
        out.append(
            Component(
                bom_ref=f"os:{distro.id}@{distro.version_id}",
                kind=Kind.KERNEL,
                name=distro.id,
                version=distro.version_id,
                type="operating-system",
                description=pretty,
                properties={"local-ai:os:codename": distro.codename or ""},
            )
        )
    kernel = osinfo.get("kernel_release")
    if kernel:
        out.append(
            Component(
                bom_ref=f"kernel:linux@{kernel}",
                kind=Kind.KERNEL,
                name="linux-kernel",
                version=str(kernel),
                type="operating-system",
                licenses=["GPL-2.0-only"],
                properties={
                    "local-ai:kernel:build": str(osinfo.get("kernel_version") or ""),
                    "local-ai:arch": str(osinfo.get("arch") or platform.machine()),
                    "local-ai:note": "covered by the distribution feed (kernel package)",
                },
            )
        )
    drivers: dict[str, str] = {}
    for acc in hw.get("accelerators", []) or []:
        driver, version = acc.get("driver"), acc.get("driver_version")
        if driver and version and str(version) != "loaded":
            drivers.setdefault(str(driver), str(version))
    for module, version in (osinfo.get("ai_modules") or {}).items():
        if module in ("nvidia", "amdgpu") and version and version != "loaded":
            drivers.setdefault(module, str(version))
    for driver, version in sorted(drivers.items()):
        name = "nvidia-driver" if driver == "nvidia" else f"{driver}-driver"
        out.append(
            Component(
                bom_ref=f"driver:{driver}@{version}",
                kind=Kind.DRIVER,
                name=name,
                version=version,
                type="device-driver",
                properties={"local-ai:kernel-module": driver},
            )
        )
    return out


def _hf_license(tag: str | None) -> list[str]:
    found = licenses.normalize(tag)
    return [found] if found else []


def model_components(ctx: AppContext, notes: list[str]) -> list[Component]:
    from local_ai_infra.models.store import ModelLock, store_dir

    try:
        lock = ModelLock.load(ctx.paths)
    except LocalAIError as exc:
        notes.append(f"models.lock unreadable: {exc.message}")
        return []
    endpoint = ctx.settings.models.hf_endpoint.rstrip("/")
    out: list[Component] = []
    for entry in lock.entries:
        files: list[Component] = []
        if entry.source in ("hf", "local"):
            base = (
                Path(entry.store_path)
                if entry.store_path
                else store_dir(ctx.paths, entry.repo, entry.sha)
            )
            for f in entry.files:
                files.append(
                    Component(
                        bom_ref=f"model-file:{entry.repo}@{entry.sha}/{f.path}",
                        kind=Kind.MODEL_FILE,
                        name=f.path,
                        version=entry.sha[:12],
                        type="file",
                        hashes={"SHA-256": f.sha256},
                        properties={
                            "local-ai:file:size": str(f.size),
                            "local-ai:file:path": str(base / f.path),
                            "local-ai:file:source-url": (
                                f"{endpoint}/{entry.repo}/resolve/{entry.sha}/{f.path}"
                            ),
                        },
                    )
                )
            purl = purl_mod.huggingface(entry.repo, entry.sha)
            refs = [("distribution", f"{endpoint}/{entry.repo}/tree/{entry.sha}")]
            source_url = f"{endpoint}/{entry.repo}"
        else:
            name, _, tag = entry.repo.partition(":")
            purl = purl_mod.generic(
                name.replace("/", "-"),
                tag or "latest",
                download_url=f"https://registry.ollama.ai/v2/library/{name}/manifests/{tag}",
                checksum=entry.sha,
            )
            refs = [("distribution", f"https://ollama.com/library/{name}")]
            source_url = f"https://registry.ollama.ai/{entry.repo}"
        model = Component(
            bom_ref=f"model:{entry.id}@{entry.sha}",
            kind=Kind.MODEL,
            name=entry.repo,
            version=entry.sha,
            type="machine-learning-model",
            purl=purl,
            licenses=_hf_license(entry.license),
            group=entry.repo.split("/", 1)[0],
            external_refs=refs,
            depends_on=[f.bom_ref for f in files],
            properties={
                "local-ai:model:id": entry.id,
                "local-ai:model:source": entry.source,
                "local-ai:model:source-url": source_url,
                "local-ai:model:retrieved_at": entry.installed_at,
                "local-ai:model:license-class": entry.license_class or "",
                "local-ai:model:quantization": entry.quantization or "",
                "local-ai:model:active": str(entry.active).lower(),
            },
            model_card={
                "modelParameters": {
                    "task": "text-generation",
                    "modelArchitecture": entry.quantization or "unknown",
                },
                "properties": [
                    {"name": "local-ai:quantization", "value": entry.quantization or "none"},
                    {"name": "local-ai:license-class", "value": entry.license_class or ""},
                ],
            },
        )
        out.append(model)
        out.extend(files)
    return out


def read_distro(ctx: AppContext) -> tuple[ospkg.Distro, str]:
    from local_ai_infra.distributions.detect import classify

    fields = read_os_release(ctx.paths.os_release) if ctx.paths.os_release.exists() else {}
    dist = classify(fields) if fields else None
    return (
        ospkg.Distro(
            id=fields.get("ID", "").lower(),
            version_id=fields.get("VERSION_ID", ""),
            codename=fields.get("VERSION_CODENAME") or None,
            family=dist.family.value if dist else "unknown",
        ),
        fields.get("PRETTY_NAME", ""),
    )


def host_metadata(*, hash_hostname: bool) -> dict[str, str]:
    name = socket.gethostname()
    if hash_hostname:
        return {"local-ai:host:hostname-sha256": hashlib.sha256(name.encode()).hexdigest()}
    return {"local-ai:host:hostname": name}


def collect_inventory(
    ctx: AppContext,
    *,
    include_os_packages: bool = True,
    hash_hostname: bool = True,
    hardware: HardwareProbe | None = None,
    python: Callable[[], list[Component]] = python_components,
) -> Inventory:
    notes: list[str] = []
    distro, pretty = read_distro(ctx)
    components = python()
    components += runtime_components(ctx, notes)
    components += monitoring_components(ctx, notes)
    components += caddy_components(ctx, notes)
    try:
        hw = (hardware or _hardware)(ctx)
    except (LocalAIError, OSError) as exc:
        notes.append(f"hardware inventory failed: {exc}")
        hw = {}
    components += platform_components(hw, distro, pretty)
    if include_os_packages:
        components += ospkg.collect(ctx, distro, notes)
    components += model_components(ctx, notes)
    unique: dict[str, Component] = {}
    for comp in components:
        unique.setdefault(comp.bom_ref, comp)
    tool = next((c for c in unique.values() if c.kind is Kind.TOOL), None)
    if tool is not None:
        tool.depends_on = sorted(
            set(tool.depends_on)
            | {
                c.bom_ref
                for c in unique.values()
                if c.kind in (Kind.RUNTIME, Kind.MONITORING, Kind.WEB, Kind.MODEL)
            }
        )
    host = host_metadata(hash_hostname=hash_hostname)
    host["local-ai:host:arch"] = platform.machine()
    return Inventory(
        components=list(unique.values()),
        host=host,
        distro={
            "id": distro.id,
            "version_id": distro.version_id,
            "codename": distro.codename or "",
            "family": distro.family,
            "pretty_name": pretty,
        },
        notes=notes,
    )
