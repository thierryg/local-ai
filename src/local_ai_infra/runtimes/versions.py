"""Runtime version pins (``config/runtime-versions.toml``) and version comparison.

The pin file is data: it is parsed with :mod:`tomllib` and validated here, so a malformed
digest or a missing field fails loudly with :class:`ConfigError` instead of weakening the
integrity checks at download time.

Version override (``runtimes.<name>.version``)
----------------------------------------------
The setting is an explicit override of the pinned version. It is honored only when the pin
file carries integrity data for that version: an ``[[llama_cpp.alternates]]`` entry (build,
assets and their SHA-256) or a ``[[vllm.alternates]]`` entry (image digest). Without it the
override is refused with :class:`ConfigError`, unless ``--allow-unverified-download`` is
given: the download then happens without a reference digest and a warning says so. The
security floor (``min_version``) always applies. Ollama is never downloaded by local-ai, so
its override only sets the expected version (floor still enforced). See
:func:`resolve_override`.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from importlib import resources
from pathlib import Path
from typing import Any

from local_ai_infra.core.errors import ConfigError

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_ASSET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def parse_version(text: str) -> tuple[int, int, int]:
    """Parse ``1.2.3``, ``v1.2``, ``0.40.22-rc0`` or ``ollama version is 0.40.22``.

    Raises :class:`ValueError` when no version number is found.
    """
    for token in text.strip().split():
        match = _VERSION.match(token)
        if match:
            major, minor, patch = (int(g) if g else 0 for g in match.groups())
            return (major, minor, patch)
    raise ValueError(f"no version number in {text!r}")


def version_at_least(version: str, minimum: str) -> bool:
    return parse_version(version) >= parse_version(minimum)


@dataclass(frozen=True)
class AssetFile:
    name: str
    sha256: str
    size: int | None = None

    @property
    def verified(self) -> bool:
        return bool(self.sha256)


@dataclass(frozen=True)
class LlamaCppAsset:
    arch: str
    backend: str
    files: tuple[AssetFile, ...]


@dataclass(frozen=True)
class LlamaCppAlternate:
    """Another release of llama.cpp with its integrity data (``[[llama_cpp.alternates]]``)."""

    version: str
    build: str
    commit: str = ""
    assets: tuple[LlamaCppAsset, ...] = ()


@dataclass(frozen=True)
class LlamaCppPin:
    version: str
    build: str
    min_version: str
    download_url: str
    archive_root: str
    server_binary: str
    commit: str = ""
    assets: tuple[LlamaCppAsset, ...] = ()
    alternates: tuple[LlamaCppAlternate, ...] = ()

    def asset_for(self, arch: str, backend: str) -> LlamaCppAsset | None:
        for asset in self.assets:
            if asset.arch == arch and asset.backend == backend:
                return asset
        return None

    def url(self, asset: AssetFile) -> str:
        return self.download_url.format(build=self.build, asset=asset.name)

    @property
    def root_dir(self) -> str:
        return self.archive_root.format(build=self.build)


@dataclass(frozen=True)
class VllmAlternate:
    """Another vLLM image version pinned by digest (``[[vllm.alternates]]``)."""

    version: str
    digest: str


@dataclass(frozen=True)
class VllmPin:
    version: str
    min_version: str
    image: str
    digest: str
    container_port: int = 8000
    alternates: tuple[VllmAlternate, ...] = ()

    @property
    def reference(self) -> str:
        """Image reference: by digest when pinned, else by tag (unverified)."""
        return f"{self.image}@{self.digest}" if self.digest else f"{self.image}:v{self.version}"


@dataclass(frozen=True)
class OllamaPin:
    version: str
    min_version: str


@dataclass(frozen=True)
class RuntimeVersions:
    llama_cpp: LlamaCppPin
    vllm: VllmPin
    ollama: OllamaPin
    source: Path | None = field(default=None, compare=False)


def default_versions_path() -> Path:
    source = Path(__file__).resolve().parents[3] / "config" / "runtime-versions.toml"
    if source.exists():
        return source
    return Path(
        str(resources.files("local_ai_infra") / "_data" / "config" / "runtime-versions.toml")
    )


def _req(table: dict[str, Any], key: str, where: str) -> Any:
    if key not in table:
        raise ConfigError(f"runtime-versions: missing '{where}.{key}'")
    return table[key]


def _str(table: dict[str, Any], key: str, where: str, default: str | None = None) -> str:
    value = table.get(key, default) if default is not None else _req(table, key, where)
    if not isinstance(value, str):
        raise ConfigError(f"runtime-versions: '{where}.{key}' must be a string")
    return value


def _check_version(value: str, where: str) -> str:
    try:
        parse_version(value)
    except ValueError as exc:
        raise ConfigError(f"runtime-versions: '{where}' is not a version: {value!r}") from exc
    return value


def _asset_file(raw: dict[str, Any], where: str) -> AssetFile:
    name = _str(raw, "name", where)
    sha = _str(raw, "sha256", where, "").lower()
    if not _ASSET_NAME.match(name):
        raise ConfigError(f"runtime-versions: invalid asset name {name!r} in {where}")
    if sha and not _SHA256.match(sha):
        raise ConfigError(f"runtime-versions: invalid sha256 for {name} ({where})")
    size = raw.get("size")
    if size is not None and (not isinstance(size, int) or size <= 0):
        raise ConfigError(f"runtime-versions: invalid size for {name} ({where})")
    return AssetFile(name, sha, size)


_BUILD = re.compile(r"^b\d{1,7}$")


def _build(value: str, where: str) -> str:
    if not _BUILD.match(value):
        raise ConfigError(f"runtime-versions: '{where}.build' must look like b12345: {value!r}")
    return value


def _assets(raw_assets: Any, where_prefix: str) -> tuple[LlamaCppAsset, ...]:
    if not isinstance(raw_assets, list):
        raise ConfigError(f"runtime-versions: '{where_prefix}' must be an array of tables")
    assets: list[LlamaCppAsset] = []
    for index, raw in enumerate(raw_assets):
        where = f"{where_prefix}[{index}]"
        files = tuple(_asset_file(f, where) for f in _req(raw, "files", where))
        if not files:
            raise ConfigError(f"runtime-versions: {where}.files is empty")
        assets.append(LlamaCppAsset(_str(raw, "arch", where), _str(raw, "backend", where), files))
    return tuple(assets)


def parse_versions(data: dict[str, Any], source: Path | None = None) -> RuntimeVersions:
    """Validate the decoded TOML document."""
    llama = data.get("llama_cpp")
    vllm = data.get("vllm")
    ollama = data.get("ollama")
    if not isinstance(llama, dict) or not isinstance(vllm, dict) or not isinstance(ollama, dict):
        raise ConfigError("runtime-versions: [llama_cpp], [vllm] and [ollama] are required")
    assets = _assets(llama.get("assets", []), "llama_cpp.assets")
    alternates: list[LlamaCppAlternate] = []
    for index, raw in enumerate(llama.get("alternates", [])):
        where = f"llama_cpp.alternates[{index}]"
        alternates.append(
            LlamaCppAlternate(
                version=_check_version(_str(raw, "version", where), f"{where}.version"),
                build=_build(_str(raw, "build", where), where),
                commit=_str(raw, "commit", where, ""),
                assets=_assets(_req(raw, "assets", where), f"{where}.assets"),
            )
        )
    download_url = _str(llama, "download_url", "llama_cpp")
    if not download_url.startswith("https://"):
        raise ConfigError("runtime-versions: llama_cpp.download_url must use https")
    llama_pin = LlamaCppPin(
        version=_check_version(_str(llama, "version", "llama_cpp"), "llama_cpp.version"),
        build=_str(llama, "build", "llama_cpp"),
        min_version=_check_version(_str(llama, "min_version", "llama_cpp"), "llama_cpp.min"),
        download_url=download_url,
        archive_root=_str(llama, "archive_root", "llama_cpp"),
        server_binary=_str(llama, "server_binary", "llama_cpp"),
        commit=_str(llama, "commit", "llama_cpp", ""),
        assets=assets,
        alternates=tuple(alternates),
    )
    digest = _str(vllm, "digest", "vllm", "").lower()
    if digest and not _DIGEST.match(digest):
        raise ConfigError("runtime-versions: vllm.digest must be 'sha256:<64 hex>'")
    port = vllm.get("container_port", 8000)
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError("runtime-versions: vllm.container_port must be a port number")
    vllm_alternates: list[VllmAlternate] = []
    for index, raw in enumerate(vllm.get("alternates", [])):
        where = f"vllm.alternates[{index}]"
        alt_digest = _str(raw, "digest", where).lower()
        if not _DIGEST.match(alt_digest):
            raise ConfigError(f"runtime-versions: {where}.digest must be 'sha256:<64 hex>'")
        vllm_alternates.append(
            VllmAlternate(_check_version(_str(raw, "version", where), where), alt_digest)
        )
    vllm_pin = VllmPin(
        version=_check_version(_str(vllm, "version", "vllm"), "vllm.version"),
        min_version=_check_version(_str(vllm, "min_version", "vllm"), "vllm.min_version"),
        image=_str(vllm, "image", "vllm"),
        digest=digest,
        container_port=port,
        alternates=tuple(vllm_alternates),
    )
    ollama_pin = OllamaPin(
        version=_check_version(_str(ollama, "version", "ollama"), "ollama.version"),
        min_version=_check_version(_str(ollama, "min_version", "ollama"), "ollama.min_version"),
    )
    return RuntimeVersions(llama_pin, vllm_pin, ollama_pin, source)


def load_versions(path: Path | None = None) -> RuntimeVersions:
    target = path or default_versions_path()
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"runtime version pins not found: {target}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{target}: invalid TOML: {exc}") from exc
    versions = parse_versions(data, target)
    if path is None:  # pins written by a component update (components.pins of config.yaml)
        from local_ai_infra.components.pins import overlay_runtime_versions  # noqa: PLC0415

        versions = overlay_runtime_versions(versions)
    return versions


# --------------------------------------------------------------------------------------------
# runtimes.<name>.version override (integration finding I-2)
# --------------------------------------------------------------------------------------------

_UNVERIFIED_HINT = (
    "add an [[{key}.alternates]] entry with its integrity data (llama.cpp: build + asset "
    "sha256 from the GitHub releases API 'assets[].digest'; vLLM: image digest) to "
    "config/runtime-versions.toml, remove runtimes.{key}.version to use the tested pin, or "
    "re-run with --allow-unverified-download (not recommended)"
)


def _same_version(a: str, b: str) -> bool:
    return a.strip().lstrip("v") == b.strip().lstrip("v")


def _check_floor(key: str, requested: str, minimum: str) -> None:
    try:
        ok = version_at_least(requested, minimum)
    except ValueError as exc:
        raise ConfigError(f"runtimes.{key}.version={requested!r} is not a version") from exc
    if not ok:
        raise ConfigError(
            f"runtimes.{key}.version={requested} is below the security minimum {minimum}",
            hint="the minimum comes from docs/research/ai-security.md; choose a newer version",
        )


def resolve_override(
    versions: RuntimeVersions,
    key: str,
    requested: str | None,
    *,
    allow_unverified: bool = False,
    warn: Callable[[str], None] | None = None,
) -> RuntimeVersions:
    """Apply ``runtimes.<key>.version`` to the pins (``key``: llama_cpp, vllm or ollama).

    Returns ``versions`` unchanged when no override is set or it equals the pin. Raises
    :class:`ConfigError` when the requested version has no integrity data in the pin file
    and ``allow_unverified`` is false, or when it is below the security floor.
    """
    if requested is None or not requested.strip():
        return versions
    requested = requested.strip()
    say = warn or (lambda _message: None)
    if key == "llama_cpp":
        llama = _llama_override(versions.llama_cpp, requested, allow_unverified, say)
        return versions if llama is versions.llama_cpp else replace(versions, llama_cpp=llama)
    if key == "vllm":
        vllm = _vllm_override(versions.vllm, requested, allow_unverified, say)
        return versions if vllm is versions.vllm else replace(versions, vllm=vllm)
    if key == "ollama":
        pin = versions.ollama
        if _same_version(requested, pin.version):
            return versions
        _check_floor(key, requested, pin.min_version)
        say(f"runtimes.ollama.version={requested} overrides the tested version {pin.version}")
        return replace(versions, ollama=replace(pin, version=requested.lstrip("v")))
    raise ConfigError(f"unknown runtime settings key {key!r}")


def _llama_override(
    pin: LlamaCppPin, requested: str, allow_unverified: bool, say: Callable[[str], None]
) -> LlamaCppPin:
    if _same_version(requested, pin.version) or requested == pin.build:
        return pin
    alternate = next(
        (a for a in pin.alternates if _same_version(requested, a.version) or requested == a.build),
        None,
    )
    if alternate is not None:
        _check_floor("llama_cpp", alternate.version, pin.min_version)
        unverified = [f.name for a in alternate.assets for f in a.files if not f.verified]
        if unverified and not allow_unverified:
            raise ConfigError(
                f"runtimes.llama_cpp.version={requested}: no sha256 pinned for "
                f"{', '.join(unverified)}",
                hint=_UNVERIFIED_HINT.format(key="llama_cpp"),
            )
        if unverified:
            say(f"UNVERIFIED: llama.cpp {alternate.version} assets without sha256: "
                f"{', '.join(unverified)} (--allow-unverified-download)")  # fmt: skip
        say(f"runtimes.llama_cpp.version={requested} overrides the pin {pin.version} "
            f"(build {alternate.build}, integrity data from the pin file)")  # fmt: skip
        return replace(
            pin,
            version=alternate.version,
            build=alternate.build,
            commit=alternate.commit,
            assets=alternate.assets,
        )
    if not allow_unverified:
        raise ConfigError(
            f"runtimes.llama_cpp.version={requested} has no integrity data in "
            "config/runtime-versions.toml",
            hint=_UNVERIFIED_HINT.format(key="llama_cpp"),
        )
    if not _BUILD.match(requested):
        raise ConfigError(
            f"runtimes.llama_cpp.version={requested}: an unverified override must name a "
            "release build tag (b12345): semver releases carry no binary assets",
            hint=_UNVERIFIED_HINT.format(key="llama_cpp"),
        )
    # Same asset layout as the pinned build, names re-derived, NO digests.
    assets = tuple(
        LlamaCppAsset(
            a.arch,
            a.backend,
            tuple(AssetFile(f.name.replace(pin.build, requested), "") for f in a.files),
        )
        for a in pin.assets
    )
    say(
        f"UNVERIFIED OVERRIDE: llama.cpp build {requested} instead of the pin {pin.version} "
        f"({pin.build}) will be downloaded WITHOUT a reference sha256 "
        "(--allow-unverified-download); the security floor cannot be checked for a build tag"
    )
    return replace(pin, version=requested, build=requested, commit="", assets=assets)


def _vllm_override(
    pin: VllmPin, requested: str, allow_unverified: bool, say: Callable[[str], None]
) -> VllmPin:
    if _same_version(requested, pin.version):
        return pin
    _check_floor("vllm", requested, pin.min_version)
    version = requested.lstrip("v")
    alternate = next((a for a in pin.alternates if _same_version(requested, a.version)), None)
    if alternate is not None:
        say(f"runtimes.vllm.version={requested} overrides the pin {pin.version} "
            f"(image digest {alternate.digest[:19]}... from the pin file)")  # fmt: skip
        return replace(pin, version=version, digest=alternate.digest)
    if not allow_unverified:
        raise ConfigError(
            f"runtimes.vllm.version={requested} has no image digest in "
            "config/runtime-versions.toml",
            hint=_UNVERIFIED_HINT.format(key="vllm"),
        )
    say(
        f"UNVERIFIED OVERRIDE: vLLM image {pin.image}:v{version} will be pulled by TAG, without "
        "a digest (--allow-unverified-download)"
    )
    return replace(pin, version=version, digest="")
