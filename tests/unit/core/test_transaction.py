from __future__ import annotations

import json
import signal
from pathlib import Path

import pytest

from local_ai_infra.core import transaction as tx_module
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ApplyError,
    CommandError,
    ConflictError,
    InterruptedOperation,
    RollbackError,
)
from tests.conftest import FakeRunner


def test_create_then_idempotent(app_ctx: AppContext, fake_root: Path) -> None:
    target = fake_root / "etc/local-ai/config.yaml"
    with app_ctx.transaction("t") as tx:
        assert tx.write_file(target, b"a: 1\n", mode=0o640)
    assert target.read_bytes() == b"a: 1\n"
    assert (target.stat().st_mode & 0o777) == 0o640
    with app_ctx.transaction("t") as tx:
        assert not tx.write_file(target, b"a: 1\n", mode=0o640)
        assert tx.actions == []


def test_refuses_unmanaged_file_without_force(app_ctx: AppContext, fake_root: Path) -> None:
    target = fake_root / "etc/thing.conf"
    target.parent.mkdir(parents=True)
    target.write_text("operator content\n")
    with pytest.raises(ConflictError), app_ctx.transaction("t") as tx:
        tx.write_file(target, b"ours\n")
    assert target.read_text() == "operator content\n"


def test_refuses_file_modified_after_we_wrote_it(app_ctx: AppContext, fake_root: Path) -> None:
    target = fake_root / "etc/thing.conf"
    with app_ctx.transaction("t") as tx:
        tx.write_file(target, b"v1\n")
    target.write_text("edited by operator\n")
    with pytest.raises(ConflictError), app_ctx.transaction("t") as tx:
        tx.write_file(target, b"v2\n")


def test_force_overwrites_with_backup(app_ctx: AppContext, fake_root: Path) -> None:
    target = fake_root / "etc/thing.conf"
    target.parent.mkdir(parents=True)
    target.write_text("operator\n")
    app_ctx.force = True
    with app_ctx.transaction("t") as tx:
        tx.write_file(target, b"ours\n")
        op = tx.op_id
    backup = fake_root / "var/backups/local-ai" / op / "etc/thing.conf"
    assert backup.read_text() == "operator\n"
    assert (backup.stat().st_mode & 0o777) == 0o600


def test_rollback_restores_everything(
    app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner
) -> None:
    app_ctx.force = True
    existing = fake_root / "etc/existing.conf"
    existing.parent.mkdir(parents=True)
    existing.write_text("original\n")
    created = fake_root / "etc/local-ai/new.conf"
    newdir = fake_root / "var/lib/local-ai/models/x"
    with pytest.raises(ApplyError), app_ctx.transaction("t") as tx:  # noqa: PT012 - the raise must happen inside the transaction
        tx.write_file(existing, b"changed\n")
        tx.write_file(created, b"new\n")
        tx.mkdir(newdir, mode=0o750)
        tx.run(["systemctl", "enable", "x"], undo=["systemctl", "disable", "x"])
        raise ApplyError("boom")
    assert existing.read_text() == "original\n"
    assert not created.exists()
    assert not newdir.exists()
    assert fake_runner.calls[-1] == ("systemctl", "disable", "x")
    journal = json.loads(next((fake_root / "var/lib/local-ai/journal").glob("*.json")).read_text())
    assert journal["status"] == "rolled-back"
    assert len(journal["actions"]) == 4


def test_failed_command_triggers_rollback(
    app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner
) -> None:
    fake_runner.script[("false",)] = (1, "", "nope")
    target = fake_root / "etc/a.conf"
    with pytest.raises(CommandError), app_ctx.transaction("t") as tx:  # noqa: PT012 - the raise must happen inside the transaction
        tx.write_file(target, b"x\n")
        tx.run(["false"])
    assert not target.exists()


def test_signal_interrupts_and_rolls_back(app_ctx: AppContext, fake_root: Path) -> None:
    target = fake_root / "etc/a.conf"
    with pytest.raises(InterruptedOperation), app_ctx.transaction("t") as tx:  # noqa: PT012 - the raise must happen inside the transaction
        tx.write_file(target, b"x\n")
        signal.raise_signal(signal.SIGTERM)
    assert not target.exists()
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


def test_failed_undo_raises_rollback_error(
    app_ctx: AppContext, fake_root: Path, fake_runner: FakeRunner
) -> None:
    fake_runner.script[("undo-me",)] = (1, "", "cannot undo")
    with pytest.raises(RollbackError), app_ctx.transaction("t") as tx:  # noqa: PT012 - the raise must happen inside the transaction
        tx.run(["do-it"], undo=["undo-me"])
        raise ApplyError("boom")


def test_no_rollback_keeps_changes(app_ctx: AppContext, fake_root: Path) -> None:
    app_ctx.rollback = False
    target = fake_root / "etc/a.conf"
    with pytest.raises(ApplyError), app_ctx.transaction("t") as tx:  # noqa: PT012 - the raise must happen inside the transaction
        tx.write_file(target, b"x\n")
        raise ApplyError("boom")
    assert target.exists()


def test_dry_run_changes_nothing(app_ctx: AppContext, fake_root: Path) -> None:
    app_ctx.dry_run = True
    app_ctx.cmd.dry_run = True
    target = fake_root / "etc/a.conf"
    with app_ctx.transaction("t") as tx:
        assert tx.write_file(target, b"x\n")
        tx.mkdir(fake_root / "var/x")
        tx.run(["systemctl", "start", "x"])
    assert not target.exists()
    assert not (fake_root / "var/x").exists()
    assert not (fake_root / "var/lib/local-ai/journal").exists()


def test_rewrite_keeps_owner_when_root(
    app_ctx: AppContext, fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A root CLI rewrite must not steal a file the services own (atomic write = new inode)."""
    target = fake_root / "etc/local-ai/chat/users.json"
    with app_ctx.transaction("t") as tx:
        tx.mkdir(target.parent)
        tx.write_file(target, b"{}\n", mode=0o640)
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(tx_module, "_owner_of", lambda _p: (4242, 4343))
    monkeypatch.setattr(tx_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(tx_module.os, "chown", lambda _p, u, g: calls.append((u, g)))
    with app_ctx.transaction("t") as tx:
        tx.write_file(target, b'{"users": []}\n', mode=0o640)
    assert calls == [(4242, 4343)]
    calls.clear()
    monkeypatch.setattr(tx_module.os, "geteuid", lambda: 1000)
    with app_ctx.transaction("t") as tx:
        tx.write_file(target, b'{"users": [1]}\n', mode=0o640)
    assert calls == []  # not root: never chown


def test_mkdir_tolerates_concurrent_creation(app_ctx: AppContext, fake_root: Path) -> None:
    target = fake_root / "etc/local-ai/tokens"
    original = Path.mkdir

    def racing_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        original(self, parents=True, exist_ok=True)  # another process won the race
        original(self, *args, **kwargs)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "mkdir", racing_mkdir)
        with app_ctx.transaction("t") as tx:
            tx.mkdir(target, mode=0o750)
    assert target.is_dir()


def test_new_file_inherits_directory_owner_only_when_asked(
    app_ctx: AppContext, fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(tx_module, "_owner_of", lambda _p: (4242, 4343))
    monkeypatch.setattr(tx_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(tx_module.os, "chown", lambda _p, u, g: calls.append((u, g)))
    base = fake_root / "etc/local-ai/chat"
    with app_ctx.transaction("t") as tx:
        tx.mkdir(base)
        tx.write_file(base / "root-owned.token", b"x\n", mode=0o600)
    assert calls == []
    with app_ctx.transaction("t") as tx:
        tx.write_file(base / "mfa.json", b"{}\n", mode=0o600, inherit_owner=True)
    assert calls == [(4242, 4343)]
