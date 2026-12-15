"""Model-file security policy (decision D-09, docs/research/ai-security.md §7.1-§7.2).

* Only an **allowlist** of file types is downloaded: weights in ``*.safetensors`` / ``*.gguf``,
  tokenizer and config JSON, ``tokenizer.model`` (SentencePiece), ``*.txt`` / ``*.md`` and
  license files.
* Pickle-bearing files (``*.bin``, ``*.pt``, ``*.pth``, ``*.ckpt``, ``*.pkl``, ``*.joblib``,
  ``*.npy``, ``*.npz``) are refused unless ``security.allow_pickle`` lists ``repo@sha``.
  Extensions are only hints: the first bytes of every downloaded file are sniffed, and a
  pickle / zip / 7z payload is refused without that exception whatever its name.
* ``*.py`` files and ``config.json`` ``auto_map`` (``trust_remote_code``) are refused unless
  ``security.allow_remote_code`` lists ``repo@sha``.
"""

from __future__ import annotations

import fnmatch
import json
import struct
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

ALLOWED_PATTERNS: tuple[str, ...] = (
    "*.gguf",
    "*.safetensors",
    "*.safetensors.index.json",
    "config.json",
    "generation_config.json",
    "preprocessor_config.json",
    "processor_config.json",
    "chat_template.json",
    "chat_template.jinja",
    "special_tokens_map.json",
    "added_tokens.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
    "tokenizer.model",
    "params.json",
    "tekken.json",
    "modules.json",
    "sentence_bert_config.json",
    "config_sentence_transformers.json",
    "*.txt",
    "*.md",
    "LICENSE*",
    "LICENCE*",
    "NOTICE*",
    "USE_POLICY*",
)
PICKLE_PATTERNS: tuple[str, ...] = (
    "*.bin",
    "*.pt",
    "*.pth",
    "*.ckpt",
    "*.pkl",
    "*.pickle",
    "*.joblib",
    "*.npy",
    "*.npz",
    "*.zip",
    "*.7z",
)
REMOTE_CODE_PATTERNS: tuple[str, ...] = ("*.py", "*.pyc", "*.so")


class Decision:
    ALLOW = "allow"
    SKIP = "skip"
    """Not on the allowlist (images, ONNX, ...): silently not downloaded."""
    PICKLE = "pickle"
    REMOTE_CODE = "remote-code"


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def classify_path(path: str) -> str:
    """Return the :class:`Decision` for a repository path (basename-based)."""
    name = PurePosixPath(path).name
    if _matches(name, REMOTE_CODE_PATTERNS):
        return Decision.REMOTE_CODE
    if _matches(name, PICKLE_PATTERNS):
        return Decision.PICKLE
    if _matches(name, ALLOWED_PATTERNS):
        return Decision.ALLOW
    if name.endswith(".json") and ("config" in name or "tokenizer" in name):
        return Decision.ALLOW
    return Decision.SKIP


def exception_key(repo: str, sha: str) -> str:
    return f"{repo}@{sha}"


def is_excepted(allowlist: Iterable[str], repo: str, sha: str) -> bool:
    """``repo@sha`` exceptions; the SHA must be the full commit id (no branch names)."""
    return exception_key(repo, sha) in set(allowlist)


# -- magic bytes ------------------------------------------------------------------------
SNIFF_BYTES = 16


def sniff_format(head: bytes) -> str:
    """Identify a payload from its first bytes.

    Returns ``pickle`` (protocol 2-5 header ``0x80 0x02..0x05``), ``zip`` (PyTorch zip
    checkpoints embed ``data.pkl``), ``7z``, ``gguf``, ``safetensors`` (8-byte little-endian
    header length followed by ``{``), or ``other``.
    """
    if len(head) >= 2 and head[0] == 0x80 and 2 <= head[1] <= 5:
        return "pickle"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if head.startswith(b"GGUF"):
        return "gguf"
    if len(head) >= 9:
        (length,) = struct.unpack("<Q", head[:8])
        if 2 <= length <= 100 * 1024 * 1024 and head[8:9] == b"{":
            return "safetensors"
    return "other"


DANGEROUS_FORMATS = frozenset({"pickle", "zip", "7z"})


def config_has_auto_map(config: dict[str, object]) -> bool:
    """``auto_map`` anywhere in the top level or nested text/vision configs."""
    if "auto_map" in config:
        return True
    return any(isinstance(v, dict) and "auto_map" in v for v in config.values())


def config_json_has_auto_map(data: bytes) -> bool:
    try:
        parsed = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(parsed, dict) and config_has_auto_map(parsed)


@dataclass(frozen=True)
class PolicyReport:
    allowed: tuple[str, ...]
    skipped: tuple[str, ...]
    pickle: tuple[str, ...]
    remote_code: tuple[str, ...]


def review_paths(paths: Iterable[str]) -> PolicyReport:
    groups: dict[str, list[str]] = {
        Decision.ALLOW: [],
        Decision.SKIP: [],
        Decision.PICKLE: [],
        Decision.REMOTE_CODE: [],
    }
    for path in paths:
        groups[classify_path(path)].append(path)
    return PolicyReport(
        tuple(groups[Decision.ALLOW]),
        tuple(groups[Decision.SKIP]),
        tuple(groups[Decision.PICKLE]),
        tuple(groups[Decision.REMOTE_CODE]),
    )
