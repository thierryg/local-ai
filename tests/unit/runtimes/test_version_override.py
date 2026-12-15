"""``runtimes.<name>.version`` as an explicit override of the pin (integration finding I-2)."""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, IntegrityError
from local_ai_infra.runtimes import get_runtime
from local_ai_infra.runtimes.llamacpp import LlamaCpp
from local_ai_infra.runtimes.versions import (
    RuntimeVersions,
    default_versions_path,
    parse_versions,
    resolve_override,
)
from local_ai_infra.settings import Settings

SHA = "a" * 64
DIGEST = "sha256:" + "b" * 64


def _raw() -> dict[str, Any]:
    return tomllib.loads(default_versions_path().read_text(encoding="utf-8"))


def _pins(*, llama_alt: bool = True, vllm_alt: bool = True, alt_sha: str = SHA) -> RuntimeVersions:
    data = copy.deepcopy(_raw())
    if llama_alt:
        data["llama_cpp"]["alternates"] = [
            {
                "version": "1.1.0",
                "build": "b12900",
                "commit": "c" * 40,
                "assets": [
                    {
                        "arch": "x86_64",
                        "backend": "cpu",
                        "files": [
                            {"name": "llama-b12900-bin-ubuntu-x64.tar.gz", "sha256": alt_sha}
                        ],
                    }
                ],
            }
        ]
    if vllm_alt:
        data["vllm"]["alternates"] = [{"version": "0.36.0", "digest": DIGEST}]
    return parse_versions(data)


def _settings(**runtimes: Any) -> Settings:
    return Settings.model_validate({"runtimes": runtimes})


def test_no_override_keeps_pins() -> None:
    pins = _pins()
    assert resolve_override(pins, "llama_cpp", None) is pins
    assert resolve_override(pins, "llama_cpp", pins.llama_cpp.version) is pins
    assert resolve_override(pins, "vllm", "v" + pins.vllm.version) is pins


def test_llama_override_with_integrity_data_is_honored() -> None:
    warnings: list[str] = []
    pins = resolve_override(_pins(), "llama_cpp", "1.1.0", warn=warnings.append)
    assert pins.llama_cpp.version == "1.1.0"
    assert pins.llama_cpp.build == "b12900"
    asset = pins.llama_cpp.asset_for("x86_64", "cpu")
    assert asset is not None
    assert asset.files[0].sha256 == SHA
    assert any("overrides the pin" in w for w in warnings)
    # The build tag selects the same alternate.
    assert resolve_override(_pins(), "llama_cpp", "b12900").llama_cpp.version == "1.1.0"


def test_llama_override_without_integrity_data_is_refused() -> None:
    with pytest.raises(ConfigError, match="no integrity data") as err:
        resolve_override(_pins(llama_alt=False), "llama_cpp", "b13000")
    assert err.value.hint
    assert "--allow-unverified-download" in err.value.hint


def test_llama_alternate_without_sha_needs_the_flag() -> None:
    with pytest.raises(ConfigError, match="no sha256 pinned"):
        resolve_override(_pins(alt_sha=""), "llama_cpp", "1.1.0")
    warnings: list[str] = []
    pins = resolve_override(
        _pins(alt_sha=""), "llama_cpp", "1.1.0", allow_unverified=True, warn=warnings.append
    )
    assert pins.llama_cpp.build == "b12900"
    assert any(w.startswith("UNVERIFIED") for w in warnings)


def test_llama_unverified_build_override_is_loud_and_has_no_digest() -> None:
    warnings: list[str] = []
    pins = resolve_override(
        _pins(llama_alt=False), "llama_cpp", "b13000", allow_unverified=True, warn=warnings.append
    )
    assert pins.llama_cpp.build == "b13000"
    asset = pins.llama_cpp.asset_for("x86_64", "cpu")
    assert asset is not None
    assert asset.files[0].name == "llama-b13000-bin-ubuntu-x64.tar.gz"
    assert not asset.files[0].verified
    assert any("UNVERIFIED OVERRIDE" in w for w in warnings)


def test_llama_unverified_semver_override_is_refused() -> None:
    with pytest.raises(ConfigError, match="build tag"):
        resolve_override(_pins(llama_alt=False), "llama_cpp", "1.2.0", allow_unverified=True)


def test_override_below_security_floor_is_refused() -> None:
    with pytest.raises(ConfigError, match="security minimum"):
        resolve_override(_pins(), "vllm", "0.20.0", allow_unverified=True)
    with pytest.raises(ConfigError, match="security minimum"):
        resolve_override(_pins(), "ollama", "0.30.0")


def test_vllm_override_with_digest_and_unverified_tag() -> None:
    pins = resolve_override(_pins(), "vllm", "0.36.0")
    assert pins.vllm.reference == f"docker.io/vllm/vllm-openai@{DIGEST}"
    with pytest.raises(ConfigError, match="no image digest"):
        resolve_override(_pins(vllm_alt=False), "vllm", "0.36.0")
    loud: list[str] = []
    tagged = resolve_override(
        _pins(vllm_alt=False), "vllm", "0.36.0", allow_unverified=True, warn=loud.append
    )
    assert tagged.vllm.reference == "docker.io/vllm/vllm-openai:v0.36.0"
    assert loud
    assert "UNVERIFIED" in loud[0]


def test_ollama_override_sets_expected_version() -> None:
    pins = resolve_override(_pins(), "ollama", "0.41.0")
    assert pins.ollama.version == "0.41.0"


def test_alternate_with_bad_digest_rejected_by_parser() -> None:
    data = copy.deepcopy(_raw())
    data["vllm"]["alternates"] = [{"version": "0.36.0", "digest": "latest"}]
    with pytest.raises(ConfigError, match="digest"):
        parse_versions(data)
    data = copy.deepcopy(_raw())
    data["llama_cpp"]["alternates"] = [{"version": "1.1.0", "build": "x", "assets": []}]
    with pytest.raises(ConfigError, match="b12345"):
        parse_versions(data)


def test_runtime_applies_override_from_settings() -> None:
    runtime = get_runtime("llama.cpp", _pins())
    runtime.apply_version_override(_settings(llama_cpp={"enabled": True, "version": "1.1.0"}))
    assert runtime.pinned_version == "1.1.0"
    refused = get_runtime("llama.cpp", _pins(llama_alt=False))
    with pytest.raises(ConfigError):
        refused.apply_version_override(_settings(llama_cpp={"enabled": True, "version": "b13000"}))


def test_unverified_override_still_blocked_at_download_without_flag(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch, fake_root: Path
) -> None:
    """Even if pins were overridden unverified, install() refuses without the runtime flag."""
    runtime = LlamaCpp(_pins(llama_alt=False))
    runtime.apply_version_override(
        _settings(llama_cpp={"enabled": True, "version": "b13000", "backend": "cpu"}),
        allow_unverified=True,
    )
    asset = runtime.asset(ctx, "cpu")
    with pytest.raises(IntegrityError):
        runtime._check_integrity_policy(asset)
    runtime.allow_unverified_download = True
    runtime._check_integrity_policy(asset)  # explicit opt-in: allowed
