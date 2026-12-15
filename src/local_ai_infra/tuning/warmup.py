"""Page-cache warm-up: read model files once, sequentially (read-only, no root needed).

A ``vmtouch``-like convenience: after a reboot, the first model load reads multi-GiB files
from disk; reading them ahead of the first request moves that cost out of the request
path. Nothing is written and nothing is locked: the kernel may evict the pages again under
memory pressure.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

WEIGHT_SUFFIXES = (".gguf", ".safetensors", ".bin")
CHUNK = 8 * 1024 * 1024


@dataclass(frozen=True)
class WarmupResult:
    files: int
    bytes_read: int
    seconds: float

    def to_dict(self) -> dict[str, float | int]:
        return {"files": self.files, "bytes_read": self.bytes_read, "seconds": self.seconds}


def weight_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in WEIGHT_SUFFIXES
    )


def warm_page_cache(paths: Iterable[Path], *, max_bytes: int | None = None) -> WarmupResult:
    """Read each file sequentially; stop after ``max_bytes`` (e.g. the free RAM)."""
    start = time.monotonic()
    total = 0
    count = 0
    for path in paths:
        if max_bytes is not None and total >= max_bytes:
            break
        with path.open("rb", buffering=0) as handle:
            while chunk := handle.read(CHUNK):
                total += len(chunk)
                if max_bytes is not None and total >= max_bytes:
                    break
        count += 1
    return WarmupResult(count, total, round(time.monotonic() - start, 3))
