"""File allowlist, pickle detection by magic bytes, remote code detection."""

from __future__ import annotations

import io
import pickle
import zipfile

import pytest

from local_ai_infra.models.policy import (
    Decision,
    classify_path,
    config_has_auto_map,
    config_json_has_auto_map,
    is_excepted,
    review_paths,
    sniff_format,
)
from tests.unit.models.conftest import gguf_bytes, safetensors_bytes


@pytest.mark.parametrize(
    ("path", "decision"),
    [
        ("model-00001-of-00004.safetensors", Decision.ALLOW),
        ("model.safetensors.index.json", Decision.ALLOW),
        ("Qwen3-8B-Q4_K_M.gguf", Decision.ALLOW),
        ("tokenizer.json", Decision.ALLOW),
        ("tokenizer.model", Decision.ALLOW),
        ("config.json", Decision.ALLOW),
        ("1_Pooling/config.json", Decision.ALLOW),
        ("LICENSE", Decision.ALLOW),
        ("README.md", Decision.ALLOW),
        ("merges.txt", Decision.ALLOW),
        ("pytorch_model.bin", Decision.PICKLE),
        ("original/consolidated.00.pth", Decision.PICKLE),
        ("weights.ckpt", Decision.PICKLE),
        ("arrays.npz", Decision.PICKLE),
        ("modeling_custom.py", Decision.REMOTE_CODE),
        ("onnx/model.onnx", Decision.SKIP),
        ("images/banner.png", Decision.SKIP),
    ],
)
def test_classify_path(path: str, decision: str) -> None:
    assert classify_path(path) == decision


def test_review_groups_paths() -> None:
    report = review_paths(["a.safetensors", "b.bin", "c.py", "d.png"])
    assert report.allowed == ("a.safetensors",)
    assert report.pickle == ("b.bin",)
    assert report.remote_code == ("c.py",)
    assert report.skipped == ("d.png",)


@pytest.mark.parametrize("protocol", [2, 3, 4, 5])
def test_pickle_detected_by_magic_bytes(protocol: int) -> None:
    assert sniff_format(pickle.dumps({"a": 1}, protocol=protocol)[:16]) == "pickle"


def test_other_magic_bytes() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("archive/data.pkl", b"x")
    assert sniff_format(buffer.getvalue()[:16]) == "zip"
    assert sniff_format(b"7z\xbc\xaf\x27\x1c\x00\x04") == "7z"
    assert sniff_format(gguf_bytes()[:16]) == "gguf"
    assert sniff_format(safetensors_bytes()[:16]) == "safetensors"
    assert sniff_format(b'{"a": 1}') == "other"


def test_auto_map_detection() -> None:
    assert config_has_auto_map({"auto_map": {"AutoModel": "x.Y"}})
    assert config_has_auto_map({"llm_config": {"auto_map": {}}})
    assert not config_has_auto_map({"model_type": "llama"})
    assert config_json_has_auto_map(b'{"auto_map": {}}')
    assert not config_json_has_auto_map(b"not json")


def test_exceptions_need_the_exact_repo_and_sha() -> None:
    allow = ["o/r@" + "a" * 40]
    assert is_excepted(allow, "o/r", "a" * 40)
    assert not is_excepted(allow, "o/r", "b" * 40)
    assert not is_excepted(["o/r@main"], "o/r", "a" * 40)
