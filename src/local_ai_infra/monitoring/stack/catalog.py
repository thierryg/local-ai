"""Pinned component catalog (``config/monitoring-versions.toml``) and packaged assets.

Assets (``monitoring/`` configs and ``systemd/`` unit templates at the repository root) are
read from the source tree, or from ``local_ai_infra/_data/`` in an installed wheel.
"""

from __future__ import annotations

import platform
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from local_ai_infra.core.errors import ConfigError

_REPO_ROOT = Path(__file__).resolve().parents[4]
_PLACEHOLDER = re.compile(r"@([A-Z_]+)@")

ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def _data_dir(name: str) -> Path:
    source = _REPO_ROOT / name
    if source.exists():
        return source
    return Path(str(resources.files("local_ai_infra") / "_data" / name))


def asset_path(relative: str) -> Path:
    """Path of a packaged asset, e.g. ``monitoring/loki/loki-config.yaml``."""
    top, _, rest = relative.partition("/")
    return _data_dir(top) / rest


def read_asset(relative: str) -> str:
    try:
        return asset_path(relative).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(
            f"packaged asset missing: {relative}",
            hint="reinstall local-ai-infra (the wheel must include monitoring/ and systemd/)",
        ) from exc


def render_template(text: str, values: Mapping[str, str]) -> str:
    """Substitute ``@NAME@`` placeholders; an unknown placeholder is a packaging bug."""

    def sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise ConfigError(f"no value for template placeholder @{key}@")
        return values[key]

    return _PLACEHOLDER.sub(sub, text)


def host_arch(machine: str | None = None) -> str | None:
    return ARCHES.get((machine or platform.machine()).lower())


@dataclass(frozen=True)
class ComponentSpec:
    key: str
    version: str
    license: str
    port: int
    url: str | None = None
    checksums_url: str | None = None
    strip: int = 0
    binary: str | None = None
    rename: Mapping[str, str] = field(default_factory=dict)
    sha256: Mapping[str, str] = field(default_factory=dict)
    image: str | None = None
    digest: str | None = None

    def archive_url(self, arch: str) -> str:
        if self.url is None:
            raise ConfigError(f"{self.key}: no archive URL in the catalog")
        return self.url.format(version=self.version, arch=arch)

    def expected_sha256(self, arch: str) -> str | None:
        value = self.sha256.get(arch)
        return value.lower() if value else None

    def renames(self, arch: str) -> dict[str, str]:
        return {k.format(version=self.version, arch=arch): v for k, v in self.rename.items()}

    @property
    def pinned_image(self) -> str | None:
        if self.image is None or self.digest is None:
            return None
        return f"{self.image}@{self.digest}"


def versions_file() -> Path:
    return _data_dir("config") / "monitoring-versions.toml"


def load_catalog(path: Path | None = None) -> dict[str, ComponentSpec]:
    source = path or versions_file()
    try:
        data: dict[str, Any] = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{source}: cannot read the monitoring catalog: {exc}") from exc
    catalog = {}
    for key, raw in data.get("components", {}).items():
        try:
            catalog[key] = ComponentSpec(key=key, **raw)
        except TypeError as exc:
            raise ConfigError(f"{source}: component {key}: {exc}") from exc
    if path is None:  # pins written by a component update (components.pins of config.yaml)
        from local_ai_infra.components.pins import overlay_monitoring  # noqa: PLC0415

        catalog = overlay_monitoring(catalog)
    return catalog
