"""A process that may not read root's registry of managed files still writes its stores."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError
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


def test_shared_store_rewritten_after_a_service_write(app_ctx: AppContext) -> None:
    """The console rewrote catalog.json ("Refresh catalog") without updating root's registry;
    the next install refused it as "modified since" and rolled back. Shared stores
    (inherit_owner) skip that check; hand-editable configuration keeps it."""
    store = app_ctx.paths.state / "catalog" / "catalog.json"
    config = app_ctx.paths.etc / "config.yaml"
    for path in (store, config):
        path.parent.mkdir(parents=True, exist_ok=True)
        with app_ctx.transaction("first") as tx:
            tx.write_file(path, b"v1", inherit_owner=path == store)
        path.write_bytes(b"written by a service")  # registry not updated
    with app_ctx.transaction("second") as tx:
        assert tx.write_file(store, b"v2", inherit_owner=True)
    assert store.read_bytes() == b"v2"
    with pytest.raises(ConflictError), app_ctx.transaction("third") as tx:
        tx.write_file(config, b"v2")
    assert config.read_bytes() == b"written by a service"
