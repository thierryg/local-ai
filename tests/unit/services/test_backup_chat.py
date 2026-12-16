"""Backup/restore of the web chat: scope, secrets, live SQLite snapshot, third-party front-end
quiesce (stop during the archive, start again even on failure), coupled restore of chat users
and API tokens (personal tokens belong to chat users)."""

from __future__ import annotations

import io
import sqlite3
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ApplyError
from local_ai_infra.services import backup
from local_ai_infra.services.backup import CreateOptions, create_backup, restore_backup
from tests.conftest import FakeRunner

USERS = "etc/local-ai/chat/users.json"
TOKENS = "etc/local-ai/tokens/api-tokens.json"
HISTORY = "var/lib/local-ai/chat/history.db"
UNITS = ("local-ai-librechat.service", "local-ai-librechat-mongodb.service")


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def ctx(app_ctx: AppContext) -> AppContext:
    root = app_ctx.paths.root
    _write(root, "etc/local-ai/config.yaml", "runtimes:\n  default: llama.cpp\n")
    _write(root, USERS, '{"version": 1, "users": {"alice": {}}}\n')
    _write(root, TOKENS, '{"version": 1, "tokens": [{"client": "user:alice/cli"}]}\n')
    _write(root, "etc/local-ai/chat/session.key", "k" * 32)
    app_ctx.assume_yes = True
    return app_ctx


def _archive(ctx: AppContext, **kwargs: Any) -> Path:
    kwargs.setdefault("plaintext_secrets", True)
    report = create_backup(ctx, CreateOptions(**kwargs))
    assert report.path is not None
    return Path(report.path)


def _member(archive: Path, name: str) -> bytes:
    with tarfile.open(archive, "r:gz") as tar:
        handle = tar.extractfile(name)
        assert handle is not None
        return handle.read()


def _names(archive: Path) -> list[str]:
    with tarfile.open(archive, "r:gz") as tar:
        return tar.getnames()


@pytest.mark.parametrize(
    ("rel", "category", "secret"),
    [
        (USERS, "chat", True),
        ("etc/local-ai/chat/session.key", "tokens", True),
        ("etc/local-ai/tokens/chat-gateway.token", "tokens", True),
        (TOKENS, "tokens", True),
        (HISTORY, "chat", False),
        ("var/lib/local-ai/chat/librechat/mongo/WiredTiger", "chat", False),
        ("etc/systemd/system/local-ai-chat.service", "chat", False),
        ("etc/systemd/system/local-ai-openwebui.service", "chat", False),
        ("etc/systemd/system/local-ai-librechat-mongodb.service", "chat", False),
        ("etc/local-ai/caddy/conf.d/chat.caddy", "chat", False),
        ("etc/local-ai/chat/links.json", "tokens", True),
        ("etc/local-ai/chat/mfa.json", "tokens", True),
        ("etc/local-ai/web/admins-mfa.json", "tokens", True),
        ("etc/local-ai/secrets/smtp.password", "tokens", True),
        ("etc/local-ai/smtp.yaml", "config", False),
        ("etc/local-ai/security/nvd-api-key", "tokens", True),
        ("etc/local-ai/security/github-token", "tokens", True),
    ],
)
def test_chat_classification(rel: str, category: str, secret: bool) -> None:
    assert backup.category_of(rel) == category
    assert backup.is_secret(rel) is secret


def test_users_file_is_a_secret_for_exclude(ctx: AppContext) -> None:
    names = _names(_archive(ctx, exclude_secrets=True, plaintext_secrets=False))
    assert USERS not in names
    assert "etc/local-ai/config.yaml" in names


def test_live_sqlite_history_is_snapshotted(ctx: AppContext) -> None:
    """Rows still in the WAL (not checkpointed) are in the archive; side files are not."""
    path = ctx.paths.root / HISTORY
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, content TEXT)")
        db.executemany("INSERT INTO messages (content) VALUES (?)", [("hi",)] * 50)
        db.commit()
        assert Path(f"{path}-wal").stat().st_size > 0  # writer still open: data in the WAL
        archive = _archive(ctx)
    finally:
        db.close()
    names = _names(archive)
    assert HISTORY in names
    assert not [n for n in names if n.endswith(("-wal", "-shm"))]
    copy = ctx.paths.root.parent / "restored.db"
    copy.write_bytes(_member(archive, HISTORY))
    check = sqlite3.connect(copy)
    try:
        assert check.execute("SELECT count(*) FROM messages").fetchone() == (50,)
        assert check.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        check.close()
    with tarfile.open(archive, "r:gz") as tar:
        manifest = backup._read_manifest(tar, [])
    entry = next(f for f in manifest["files"] if f["path"] == HISTORY)
    assert entry["size"] == len(_member(archive, HISTORY))  # digest/size of the snapshot


def test_sqlite_without_wal_falls_back_to_a_copy(tmp_path: Path) -> None:
    source = tmp_path / "plain.db"
    source.write_bytes(b"not a database")
    target = tmp_path / "copy.db"
    backup._sqlite_snapshot(source, target)
    assert target.read_bytes() == b"not a database"
    Path(f"{source}-wal").write_bytes(b"x")
    with pytest.raises(ApplyError, match="cannot snapshot"):
        backup._sqlite_snapshot(source, tmp_path / "copy2.db")


# -- third-party front ends: stop while archiving -----------------------------------------------


@pytest.fixture
def librechat(ctx: AppContext, fake_runner: FakeRunner) -> FakeRunner:
    root = ctx.paths.root
    _write(root, "etc/local-ai/config.yaml", "chat:\n  enabled: true\n  frontend: librechat\n")
    ctx.__dict__.pop("settings", None)
    for unit in (*UNITS, "local-ai-chat.service"):
        _write(root, f"etc/systemd/system/{unit}", "[Service]\n")
    _write(root, "var/lib/local-ai/chat/librechat/mongo/WiredTiger", "wt")
    fake_runner.available.add("systemctl")
    fake_runner.script[("systemctl", "is-active")] = (0, "active\n", "")
    return fake_runner


def _no_deploy(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr(backup.importlib, "import_module", missing)


def test_third_party_units_stopped_then_started(
    ctx: AppContext, librechat: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_deploy(monkeypatch)  # fallback: the installed local-ai-chat-*.service units
    archive = _archive(ctx)
    calls = [c for c in librechat.calls if c[1] in ("stop", "start")]
    assert calls == [
        ("systemctl", "stop", UNITS[0]),
        ("systemctl", "stop", UNITS[1]),
        ("systemctl", "start", UNITS[1]),
        ("systemctl", "start", UNITS[0]),
    ]
    assert "var/lib/local-ai/chat/librechat/mongo/WiredTiger" in _names(archive)


def test_units_from_the_chat_plan(
    ctx: AppContext, librechat: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = SimpleNamespace(units=[UNITS[1]], data_dirs=["/srv/elsewhere"])
    fake = SimpleNamespace(plan_chat=lambda ctx, chat, web: plan)
    monkeypatch.setitem(sys.modules, "local_ai_infra.webchat.deploy", fake)
    assert backup.chat_units_to_stop(ctx) == [UNITS[1]]
    output: io.StringIO = ctx.console.rich.file  # type: ignore[assignment]
    assert "outside the backup scope" in output.getvalue()


def test_units_started_again_when_the_backup_fails(
    ctx: AppContext, librechat: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_deploy(monkeypatch)

    def broken(*args: Any) -> Path:
        raise ApplyError("disk full")

    monkeypatch.setattr(backup, "_write_archive", broken)
    with pytest.raises(ApplyError):
        _archive(ctx)
    assert ("systemctl", "start", UNITS[0]) in librechat.calls
    assert ("systemctl", "start", UNITS[1]) in librechat.calls


def test_inactive_units_and_builtin_are_not_touched(
    ctx: AppContext, librechat: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_deploy(monkeypatch)
    librechat.script[("systemctl", "is-active")] = (3, "inactive\n", "")
    _archive(ctx)
    assert not [c for c in librechat.calls if c[1] in ("stop", "start")]
    _write(ctx.paths.root, "etc/local-ai/config.yaml", "chat:\n  enabled: true\n")
    ctx.__dict__.pop("settings", None)
    assert backup.chat_units_to_stop(ctx) == []


def test_dry_run_only_announces_the_stop(
    ctx: AppContext, librechat: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_deploy(monkeypatch)
    ctx.dry_run = True
    librechat.dry_run = True
    report = create_backup(ctx, CreateOptions(plaintext_secrets=True))
    assert report.dry_run
    assert not [c for c in librechat.calls if c[1] in ("stop", "start")]
    output: io.StringIO = ctx.console.rich.file  # type: ignore[assignment]
    assert f"would stop {UNITS[0]}" in output.getvalue()


# -- restore: chat users and API tokens together -------------------------------------------------


@pytest.mark.parametrize("only", ["chat", "tokens"])
def test_restore_keeps_users_and_tokens_together(ctx: AppContext, only: str) -> None:
    archive = _archive(ctx)
    users, tokens = ctx.paths.root / USERS, ctx.paths.root / TOKENS
    original_users, original_tokens = users.read_text(), tokens.read_text()
    users.write_text('{"version": 1, "users": {}}\n')
    tokens.write_text('{"version": 1, "tokens": []}\n')
    report = restore_backup(ctx, archive, only=(only,))
    assert users.read_text() == original_users
    assert tokens.read_text() == original_tokens
    assert {USERS, TOKENS} <= set(report.replaced)


def test_restore_other_category_leaves_accounts_alone(ctx: AppContext) -> None:
    archive = _archive(ctx)
    users = ctx.paths.root / USERS
    users.write_text("{}\n")
    ctx.paths.config_file.write_text("edited: true\n")
    restore_backup(ctx, archive, only=("config",))
    assert users.read_text() == "{}\n"


def test_restore_modes_and_service_ownership(
    ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = ctx.paths.root
    _write(root, "etc/local-ai/chat/mfa.json", '{"mfa": {}}\n')
    _write(root, "etc/local-ai/secrets/smtp.password", "pw\n")
    _write(root, "etc/local-ai/security/nvd-api-key", "nvd\n")
    _write(root, "etc/local-ai/smtp.yaml", "smtp:\n  enabled: false\n")
    for rel, mode in ((USERS, 0o640), ("etc/local-ai/chat/mfa.json", 0o600)):
        (root / rel).chmod(mode)
    archive = _archive(ctx)
    nvd = "etc/local-ai/security/nvd-api-key"
    for rel in (USERS, "etc/local-ai/chat/mfa.json", "etc/local-ai/secrets/smtp.password", nvd):
        (root / rel).unlink()
    monkeypatch.setattr(backup, "_owner_applies", lambda ctx: True)
    restore_backup(ctx, archive)
    assert (root / USERS).stat().st_mode & 0o777 == 0o640  # read by the service group
    assert (root / "etc/local-ai/chat/mfa.json").stat().st_mode & 0o777 == 0o600
    assert (root / "etc/local-ai/secrets/smtp.password").stat().st_mode & 0o777 == 0o600
    chowned = {c[-1] for c in fake_runner.calls if c[0] == "chown"}
    assert str(root / USERS) in chowned
    assert str(root / "etc/local-ai/secrets/smtp.password") in chowned
    assert str(root / "etc/local-ai/smtp.yaml") not in chowned
    assert (root / nvd).stat().st_mode & 0o777 == 0o600
    assert str(root / nvd) in chowned


def test_cve_alert_state_restored_0640_service_owned(
    ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = ctx.paths.root
    state = _write(root, "var/lib/local-ai/security/cve-alerts.json", '{"sent": {}}\n')
    state.chmod(0o640)
    archive = _archive(ctx)
    assert _member(archive, "var/lib/local-ai/security/cve-alerts.json") == b'{"sent": {}}\n'
    assert backup.category_of("var/lib/local-ai/security/cve-alerts.json") == "state"
    assert not backup.is_secret("var/lib/local-ai/security/cve-alerts.json")
    state.unlink()
    monkeypatch.setattr(backup, "_owner_applies", lambda ctx: True)
    restore_backup(ctx, archive)
    assert state.read_text() == '{"sent": {}}\n'
    assert state.stat().st_mode & 0o777 == 0o640
    assert str(state) in {c[-1] for c in fake_runner.calls if c[0] == "chown"}
