"""A process that may not read root's registry of managed files still writes its stores."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import ManagedFiles


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_unreadable_registry_is_skipped(tmp_path: Path) -> None:
    """The console runs as local-ai; managed-files.json is 0640 root:root (PermissionError
    made the playground and benchmarks pages answer 500)."""
    paths = Paths(tmp_path)
    registry = ManagedFiles(paths)
    target = tmp_path / "etc" / "x.json"
    registry.record(target, "abc")
    assert registry.digest(target) == "abc"
    reg_file = paths.state / "managed-files.json"
    reg_file.chmod(0o000)
    try:
        assert registry.readable() is False
        assert registry.load() == {}
        registry.record(target, "def")  # silently skipped, no PermissionError
    finally:
        reg_file.chmod(0o640)
    assert registry.digest(target) == "abc"  # root's registry untouched
