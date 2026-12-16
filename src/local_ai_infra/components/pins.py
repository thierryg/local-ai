"""Effective component pins: packaged pins (``config/*.toml`` in the wheel) overlaid with
``components.pins`` of ``/etc/local-ai/config.yaml``.

The loaders of the packaged pin files call the ``overlay_*`` functions below when they read
the default file, so the installer (``local-ai install``, the Ansible role), the doctor and
the SBOM all see the pin an update wrote, exactly like the console. A pin below the
security floor of its component is refused (:class:`ConfigError`): the floor is data of the
packaged file and cannot be lowered from ``config.yaml``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.paths import Paths
from local_ai_infra.settings.components import ComponentPin

if TYPE_CHECKING:
    from local_ai_infra.monitoring.stack.catalog import ComponentSpec
    from local_ai_infra.runtimes.versions import RuntimeVersions
    from local_ai_infra.webchat.frontends.containers import ImageSpec

CONFIG_PREFIX = "components.pins"
MONITORING_KEYS = (
    "node_exporter",
    "smartctl_exporter",
    "prometheus",
    "alertmanager",
    "loki",
    "alloy",
    "grafana",
    "dcgm_exporter",
    "amd_device_metrics_exporter",
)
CHAT_KEYS = ("openwebui", "librechat", "mongodb")


def _config_file() -> Path:
    return Paths.from_env().config_file


def configured_pins(config_file: Path | None = None) -> dict[str, ComponentPin]:
    """``components.pins`` of config.yaml, validated (empty when the file has none)."""
    path = config_file or _config_file()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: cannot read component pins: {exc}") from exc
    section = data.get("components") if isinstance(data, dict) else None
    pins = section.get("pins") if isinstance(section, dict) else None
    if not isinstance(pins, dict):
        return {}
    out: dict[str, ComponentPin] = {}
    for key, raw in pins.items():
        try:
            out[str(key)] = ComponentPin.model_validate(raw)
        except ValidationError as exc:
            raise ConfigError(f"{path}: components.pins.{key}: {exc.errors()[0]['msg']}") from exc
    return out


def _floor(key: str, version: str, minimum: str) -> None:
    from local_ai_infra.runtimes.versions import version_at_least  # noqa: PLC0415

    if not version_at_least(version, minimum):
        raise ConfigError(
            f"components.pins.{key}: version {version} is below the security minimum {minimum}",
            hint="the minimum comes from the packaged pins (docs/research/ai-security.md)",
        )


# -- overlays used by the packaged-pin loaders ------------------------------------------------
def overlay_runtime_versions(
    versions: RuntimeVersions, pins: Mapping[str, ComponentPin] | None = None
) -> RuntimeVersions:
    from local_ai_infra.runtimes.versions import (  # noqa: PLC0415
        AssetFile,
        LlamaCppAsset,
    )

    pins = configured_pins() if pins is None else pins
    result = versions
    llama = pins.get("llama_cpp")
    if llama is not None:
        _floor("llama_cpp", llama.version, versions.llama_cpp.min_version)
        if not llama.build or not llama.assets:
            raise ConfigError("components.pins.llama_cpp needs build and assets")
        assets = tuple(
            LlamaCppAsset(
                a.arch, a.backend, tuple(AssetFile(f.name, f.sha256, f.size) for f in a.files)
            )
            for a in llama.assets
        )
        result = dataclasses.replace(
            result,
            llama_cpp=dataclasses.replace(
                result.llama_cpp,
                version=llama.version.lstrip("v"),
                build=llama.build,
                commit=llama.commit or "",
                assets=assets,
            ),
        )
    vllm = pins.get("vllm")
    if vllm is not None:
        _floor("vllm", vllm.version, versions.vllm.min_version)
        result = dataclasses.replace(
            result,
            vllm=dataclasses.replace(
                result.vllm,
                version=vllm.version.lstrip("v"),
                image=vllm.image or result.vllm.image,
                digest=vllm.digest or "",
            ),
        )
    ollama = pins.get("ollama")
    if ollama is not None:
        _floor("ollama", ollama.version, versions.ollama.min_version)
        result = dataclasses.replace(
            result, ollama=dataclasses.replace(result.ollama, version=ollama.version.lstrip("v"))
        )
    return result


def overlay_monitoring(
    catalog: dict[str, ComponentSpec], pins: Mapping[str, ComponentPin] | None = None
) -> dict[str, ComponentSpec]:
    pins = configured_pins() if pins is None else pins
    out = dict(catalog)
    for key in MONITORING_KEYS:
        pin, spec = pins.get(key), catalog.get(key)
        if pin is None or spec is None:
            continue
        changes: dict[str, Any] = {"version": pin.version}
        if spec.image is not None:
            changes["digest"] = pin.digest
            changes["image"] = pin.image or spec.image
        else:
            changes["sha256"] = dict(pin.sha256)
            if pin.url:
                changes["url"] = pin.url
            if pin.checksums_url:
                changes["checksums_url"] = pin.checksums_url
        out[key] = dataclasses.replace(spec, **changes)
    return out


def overlay_chat_images(
    images: dict[str, ImageSpec], pins: Mapping[str, ComponentPin] | None = None
) -> dict[str, ImageSpec]:
    pins = configured_pins() if pins is None else pins
    out = dict(images)
    for key in CHAT_KEYS:
        pin, spec = pins.get(key), images.get(key)
        if pin is None or spec is None:
            continue
        if not pin.digest:
            raise ConfigError(f"components.pins.{key}: a container image needs its digest")
        out[key] = dataclasses.replace(
            spec,
            image=pin.image or spec.image,
            tag=pin.tag or spec.tag,
            version=pin.version.lstrip("v"),
            digest=pin.digest,
            source=pin.source,
            verified=pin.verified,
        )
    return out


def overlay_web_versions(
    versions: dict[str, Any], pins: Mapping[str, ComponentPin] | None = None
) -> dict[str, Any]:
    pins = configured_pins() if pins is None else pins
    pin = pins.get("caddy")
    if pin is None or "caddy" not in versions:
        return versions
    caddy = dict(versions["caddy"])
    caddy["version"] = pin.version.lstrip("v")
    caddy["sha256"] = dict(pin.sha256)
    caddy.pop("sha512", None)  # belonged to the packaged version
    caddy["verified"] = pin.verified
    return {**versions, "caddy": caddy}


# -- writing ------------------------------------------------------------------------------------
def pin_dict(pin: ComponentPin) -> dict[str, Any]:
    """YAML-friendly form of a pin (defaults omitted)."""
    return pin.model_dump(mode="json", exclude_defaults=True)


__all__ = [
    "CHAT_KEYS",
    "CONFIG_PREFIX",
    "MONITORING_KEYS",
    "configured_pins",
    "overlay_chat_images",
    "overlay_monitoring",
    "overlay_runtime_versions",
    "overlay_web_versions",
    "pin_dict",
]
