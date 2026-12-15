from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any

import pytest

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.runtimes.versions import (
    default_versions_path,
    load_versions,
    parse_version,
    parse_versions,
    version_at_least,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.1.1", (1, 1, 1)),
        ("v1.2", (1, 2, 0)),
        ("0.40.22-rc0", (0, 40, 22)),
        ("ollama version is 0.6.2", (0, 6, 2)),
        ("3", (3, 0, 0)),
    ],
)
def test_parse_version(text: str, expected: tuple[int, int, int]) -> None:
    assert parse_version(text) == expected


def test_parse_version_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="no version"):
        parse_version("unknown")


def test_version_at_least() -> None:
    assert version_at_least("0.40.22", "0.35.0")
    assert version_at_least("0.35.0", "0.35.0")
    assert not version_at_least("0.6.2", "0.35.0")
    assert version_at_least("1.10.0", "1.9.9")


def test_packaged_pins_are_valid_and_verified() -> None:
    pins = load_versions()
    assert pins.llama_cpp.version == "1.1.1"
    assert pins.llama_cpp.build == "b12977"
    assert version_at_least(pins.ollama.min_version, "0.35.0")
    assert version_at_least(pins.vllm.min_version, "0.35.0")
    cpu = pins.llama_cpp.asset_for("x86_64", "cpu")
    assert cpu is not None
    assert all(len(f.sha256) == 64 for f in cpu.files)
    cuda = pins.llama_cpp.asset_for("x86_64", "cuda")
    assert cuda is not None
    assert len(cuda.files) == 2
    assert pins.vllm.reference.startswith("docker.io/vllm/vllm-openai@sha256:")
    assert pins.llama_cpp.url(cpu.files[0]).startswith(
        "https://github.com/ggml-org/llama.cpp/releases/download/b12977/"
    )


def _data() -> dict[str, Any]:
    return tomllib.loads(default_versions_path().read_text(encoding="utf-8"))


def test_invalid_sha256_is_rejected() -> None:
    data = copy.deepcopy(_data())
    data["llama_cpp"]["assets"][0]["files"][0]["sha256"] = "abc"
    with pytest.raises(ConfigError, match="invalid sha256"):
        parse_versions(data)


def test_empty_sha256_means_unverified() -> None:
    data = copy.deepcopy(_data())
    data["llama_cpp"]["assets"][0]["files"][0]["sha256"] = ""
    pins = parse_versions(data)
    assert not pins.llama_cpp.assets[0].files[0].verified


def test_http_download_url_rejected() -> None:
    data = copy.deepcopy(_data())
    data["llama_cpp"]["download_url"] = "http://example.invalid/{asset}"
    with pytest.raises(ConfigError, match="https"):
        parse_versions(data)


def test_bad_vllm_digest() -> None:
    data = copy.deepcopy(_data())
    data["vllm"]["digest"] = "latest"
    with pytest.raises(ConfigError, match="digest"):
        parse_versions(data)


def test_missing_section(tmp_path: Path) -> None:
    path = tmp_path / "v.toml"
    path.write_text("[llama_cpp]\nversion='1'\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="required"):
        load_versions(path)


def test_invalid_toml(tmp_path: Path) -> None:
    path = tmp_path / "v.toml"
    path.write_text("[[[", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_versions(path)
