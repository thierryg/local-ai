"""``local-ai backup``: create, list, verify, restore (fake root, FakeRunner, no root)."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import backup as backup_cli
from local_ai_infra.core.console import Console, Verbosity
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    AbortedError,
    ExitCode,
    IntegrityError,
    PrecheckError,
    UsageError,
)
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.runner import CommandResult
from local_ai_infra.services import backup
from local_ai_infra.services.backup import CreateOptions, create_backup, restore_backup
from local_ai_infra.services.rollback import rollback_operation
from tests.conftest import FakeRunner

FILES = {
    "etc/local-ai/config.yaml": ("runtimes:\n  default: llama.cpp\n", 0o640),
    "etc/local-ai/tokens/api.token": ("lai_secretsecretsecretsecret\n", 0o600),
    "etc/local-ai/llama.cpp/models.ini": ("[tiny]\nmodel = /x.gguf\n", 0o640),
    "etc/local-ai/monitoring/grafana/provisioning/datasources/local-ai.yml": ("ds: 1\n", 0o644),
    "var/lib/local-ai/models.lock": ('{"version": 1, "models": []}\n', 0o644),
    "var/lib/local-ai/managed-files.json": ("{}\n", 0o640),
    "var/lib/local-ai/journal/20261215T000000Z-abcdef.json": ("{}\n", 0o640),
    "var/lib/local-ai/models/org/repo/sha/w.gguf": ("GGUF-weights", 0o644),
    "var/lib/local-ai/models/.incomplete/org/repo/sha/w.gguf.part": ("part", 0o644),
    "var/lib/local-ai/loki/chunks/c1": ("loki", 0o640),
    "var/lib/local-ai/runtime-cache/llama.cpp/k": ("cache", 0o640),
    "var/cache/local-ai/downloads/x.tar.gz": ("dl", 0o644),
    "etc/systemd/system/local-ai-llama.service": ("[Service]\nExecStart=/x\n", 0o644),
    "etc/systemd/system/sshd.service": ("[Service]\n", 0o644),
    "etc/systemd/system/ollama.service.d/50-local-ai.conf": ("[Service]\n", 0o644),
    "etc/systemd/system/ollama.service.d/override.conf": ("[Service]\n", 0o644),
}


@pytest.fixture
def ctx(app_ctx: AppContext) -> AppContext:
    root = app_ctx.paths.root
    for rel, (text, mode) in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.chmod(path, mode)
    app_ctx.assume_yes = True
    return app_ctx


def members(archive: Path) -> list[str]:
    with tarfile.open(archive, "r:gz") as tar:
        return tar.getnames()


def manifest_of(archive: Path) -> dict[str, Any]:
    with tarfile.open(archive, "r:gz") as tar:
        handle = tar.extractfile(backup.MANIFEST)
        assert handle is not None
        data: dict[str, Any] = json.loads(handle.read())
        return data


def make(ctx: AppContext, **kwargs: Any) -> Path:
    kwargs.setdefault("exclude_secrets", True)
    report = create_backup(ctx, CreateOptions(**kwargs))
    assert report.path is not None
    return Path(report.path)


def rewrite(
    src: Path, dst: Path, mutate: Callable[[tarfile.TarInfo, bytes | None], bytes | None]
) -> None:
    """Copy ``src`` member by member; ``mutate`` may change regular file contents."""
    with tarfile.open(src, "r:gz") as tin, tarfile.open(dst, "w:gz") as tout:
        for member in tin:
            data = None
            if member.isreg():
                handle = tin.extractfile(member)
                assert handle is not None
                data = mutate(member, handle.read())
                assert data is not None
                member.size = len(data)
            tout.addfile(member, io.BytesIO(data) if data is not None else None)


def raw_archive(path: Path, manifest_files: list[dict[str, Any]], extra: list[Any]) -> None:
    manifest = {"format": 1, "files": manifest_files}
    with tarfile.open(path, "w:gz") as tar:
        data = json.dumps(manifest).encode()
        info = tarfile.TarInfo(backup.MANIFEST)
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        for info, payload in extra:
            tar.addfile(info, io.BytesIO(payload) if payload is not None else None)


# -- classification -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "category"),
    [
        ("etc/local-ai/config.yaml", "config"),
        ("etc/local-ai/tokens/api.token", "tokens"),
        ("etc/local-ai/caddy/tls/key.pem", "tokens"),
        ("etc/local-ai/web/admins.json", "tokens"),
        ("etc/local-ai/caddy/Caddyfile", "web"),
        ("etc/local-ai/web.yaml", "web"),
        ("etc/local-ai/llama.cpp/models.ini", "runtime"),
        ("etc/systemd/system/local-ai-vllm-tiny.service", "runtime"),
        ("etc/systemd/system/ollama.service.d/50-local-ai.conf", "runtime"),
        ("etc/systemd/system/local-ai-grafana.service", "monitoring"),
        ("etc/systemd/system/local-ai-web.service", "web"),
        ("etc/local-ai/monitoring/prometheus/prometheus.yml", "monitoring"),
        ("var/lib/local-ai/models.lock", "state"),
        ("var/lib/local-ai/models/org/r/s/w.gguf", "models"),
    ],
)
def test_category_of(rel: str, category: str) -> None:
    assert backup.category_of(rel) == category


# -- create ----------------------------------------------------------------------------------


def test_create_scope_manifest_and_mode(ctx: AppContext) -> None:
    archive = make(ctx)
    assert archive.parent == ctx.paths.backups / "archives"
    assert backup.ARCHIVE_RE.match(archive.name)
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    names = members(archive)
    assert names[0] == "MANIFEST.json"
    assert "etc/local-ai/config.yaml" in names
    assert "etc/local-ai/llama.cpp/models.ini" in names
    assert "etc/local-ai/monitoring/grafana/provisioning/datasources/local-ai.yml" in names
    assert "var/lib/local-ai/models.lock" in names
    assert "etc/systemd/system/local-ai-llama.service" in names
    assert "etc/systemd/system/ollama.service.d/50-local-ai.conf" in names
    for absent in (
        "etc/local-ai/tokens/api.token",  # --exclude-secrets
        "etc/systemd/system/sshd.service",
        "etc/systemd/system/ollama.service.d/override.conf",
        "var/lib/local-ai/models/org/repo/sha/w.gguf",
        "var/lib/local-ai/loki/chunks/c1",
        "var/lib/local-ai/runtime-cache/llama.cpp/k",
        "var/cache/local-ai/downloads/x.tar.gz",
    ):
        assert absent not in names
    manifest = manifest_of(archive)
    assert manifest["format"] == 1
    assert manifest["secrets_included"] is False
    assert manifest["encrypted"] == "none"
    entry = next(f for f in manifest["files"] if f["path"] == "etc/local-ai/config.yaml")
    assert entry["mode"] == "0o640"
    assert entry["size"] == len(FILES["etc/local-ai/config.yaml"][0])
    assert len(entry["sha256"]) == 64
    assert {f["path"] for f in manifest["files"]} == set(names[1:])


def test_plaintext_secrets_refused_then_allowed(ctx: AppContext) -> None:
    with pytest.raises(UsageError, match="plaintext archive containing secrets"):
        create_backup(ctx, CreateOptions())
    archive = make(ctx, exclude_secrets=False, plaintext_secrets=True)
    assert "etc/local-ai/tokens/api.token" in members(archive)
    assert manifest_of(archive)["secrets_included"] is True


def test_include_models_skips_partial_downloads(ctx: AppContext) -> None:
    names = members(make(ctx, include_models=True))
    assert "var/lib/local-ai/models/org/repo/sha/w.gguf" in names
    assert not any(".incomplete" in n for n in names)


def test_symlink_inside_scope_kept_escaping_skipped(ctx: AppContext) -> None:
    etc = ctx.paths.root / "etc/local-ai"
    (etc / "current.yaml").symlink_to("config.yaml")
    (etc / "evil").symlink_to("/etc/shadow")
    archive = make(ctx)
    names = members(archive)
    assert "etc/local-ai/current.yaml" in names
    assert "etc/local-ai/evil" not in names
    backup.verify_archive(ctx, archive)


def test_output_inside_scope_refused(ctx: AppContext) -> None:
    with pytest.raises(UsageError, match="inside the backed-up tree"):
        make(ctx, output=ctx.paths.etc / "bk")


def test_age_encryption_argv_and_missing_tool(
    ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipient = "age1qyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqs3290gq"
    with pytest.raises(PrecheckError, match="age is not installed"):
        make(ctx, exclude_secrets=False, encrypt_to=recipient)
    fake_runner.available.add("age")
    original = fake_runner.run

    def run(argv: Any, **kwargs: Any) -> CommandResult:
        args = [str(a) for a in argv]
        if args[0] == "age":
            shutil.copyfile(args[args.index("-o") + 1 + 1], args[args.index("-o") + 1])
        return original(argv, **kwargs)

    monkeypatch.setattr(fake_runner, "run", run)
    archive = make(ctx, exclude_secrets=False, encrypt_to=recipient)
    assert archive.name.endswith(".tar.gz.age")
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    call = next(c for c in fake_runner.calls if c[0] == "age")
    assert call[:3] == ("age", "-r", recipient)
    assert not list(archive.parent.glob(".local-ai-backup-*"))  # plaintext temp removed
    with pytest.raises(UsageError, match="identity"):
        backup.verify_archive(ctx, archive)
    with pytest.raises(UsageError, match="invalid age recipient"):
        make(ctx, encrypt_to="-o /etc/passwd")


def test_dry_run_writes_nothing(ctx: AppContext) -> None:
    ctx.dry_run = True
    ctx.cmd.dry_run = True
    report = create_backup(ctx, CreateOptions(exclude_secrets=True))
    assert report.dry_run
    assert report.path is None
    assert report.files > 0
    assert not (ctx.paths.backups / "archives").exists()


def test_retention_removes_oldest_matching_only(ctx: AppContext) -> None:
    out = ctx.paths.backups / "archives"
    out.mkdir(parents=True)
    old = [out / f"local-ai-backup-2026010{i}T000000Z.tar.gz" for i in range(1, 4)]
    for path in old:
        path.write_bytes(b"x")
    unrelated = out / "notes.txt"
    unrelated.write_text("keep me")
    report = create_backup(ctx, CreateOptions(exclude_secrets=True, keep=2))
    assert report.removed_by_retention == [str(old[0]), str(old[1])]
    assert old[2].exists()
    assert unrelated.exists()
    assert Path(str(report.path)).exists()
    assert [a.name for a in backup.list_archives(ctx)][-1] == Path(str(report.path)).name


# -- verify ----------------------------------------------------------------------------------


def test_verify_ok_and_tampered(ctx: AppContext, tmp_path: Path) -> None:
    archive = make(ctx)
    assert backup.verify_archive(ctx, archive).ok
    tampered = tmp_path / "local-ai-backup-20260101T000000Z.tar.gz"

    def change(member: tarfile.TarInfo, data: bytes | None) -> bytes | None:
        return b"evil: true\n" if member.name.endswith("config.yaml") else data

    rewrite(archive, tampered, change)
    with pytest.raises(IntegrityError, match="problem"):
        backup.verify_archive(ctx, tampered)


@pytest.mark.parametrize(
    ("name", "kind", "link"),
    [
        ("../evil", tarfile.REGTYPE, ""),
        ("/etc/local-ai/evil", tarfile.REGTYPE, ""),
        ("etc/local-ai/link", tarfile.SYMTYPE, "/etc/shadow"),
        ("etc/local-ai/link", tarfile.SYMTYPE, "../../../etc/shadow"),
        ("etc/local-ai/hard", tarfile.LNKTYPE, "etc/local-ai/config.yaml"),
        ("etc/local-ai/fifo", tarfile.FIFOTYPE, ""),
        ("home/user/.bashrc", tarfile.REGTYPE, ""),
    ],
)
def test_verify_refuses_unsafe_members(
    ctx: AppContext, tmp_path: Path, name: str, kind: bytes, link: str
) -> None:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    payload = b"x" if kind == tarfile.REGTYPE else None
    info.size = len(payload or b"")
    entry = {"path": name, "type": "file", "size": 1, "sha256": "0" * 64}
    archive = tmp_path / "local-ai-backup-20260101T000000Z.tar.gz"
    raw_archive(archive, [entry], [(info, payload)])
    with pytest.raises(IntegrityError):
        backup.verify_archive(ctx, archive)
    with pytest.raises(IntegrityError):
        restore_backup(ctx, archive)


def test_verify_refuses_unlisted_member(ctx: AppContext, tmp_path: Path) -> None:
    info = tarfile.TarInfo("etc/local-ai/extra.yaml")
    info.size = 1
    archive = tmp_path / "local-ai-backup-20260101T000000Z.tar.gz"
    raw_archive(archive, [], [(info, b"x")])
    with pytest.raises(IntegrityError):
        backup.verify_archive(ctx, archive)


# -- restore ---------------------------------------------------------------------------------


def test_restore_round_trip_and_rollback(ctx: AppContext) -> None:
    archive = make(ctx)
    config = ctx.paths.config_file
    original = config.read_text()
    config.write_text("edited: true\n")
    ini = ctx.paths.etc / "llama.cpp/models.ini"
    ini.unlink()
    report = restore_backup(ctx, archive)
    assert config.read_text() == original
    assert stat.S_IMODE(config.stat().st_mode) == 0o640
    assert ini.exists()
    assert "etc/local-ai/config.yaml" in report.replaced
    assert "etc/local-ai/llama.cpp/models.ini" in report.created
    assert report.op_id is not None
    journal = ctx.paths.journal / f"{report.op_id}.json"
    assert json.loads(journal.read_text())["name"] == "backup-restore"
    # The edited file was kept as a backup; local-ai rollback undoes the restore.
    rollback_operation(ctx, report.op_id)
    assert config.read_text() == "edited: true\n"
    assert not ini.exists()


def test_restore_nothing_to_do(ctx: AppContext) -> None:
    report = restore_backup(ctx, make(ctx))
    assert report.op_id is None
    assert not report.created
    assert not report.replaced


def test_restore_only_filter(ctx: AppContext) -> None:
    archive = make(ctx)
    ctx.paths.config_file.write_text("edited: true\n")
    ini = ctx.paths.etc / "llama.cpp/models.ini"
    ini.write_text("[other]\n")
    restore_backup(ctx, archive, only=("runtime",))
    assert ini.read_text() == FILES["etc/local-ai/llama.cpp/models.ini"][0]
    assert ctx.paths.config_file.read_text() == "edited: true\n"
    with pytest.raises(UsageError, match="unknown --only"):
        restore_backup(ctx, archive, only=("everything",))


def test_restore_dry_run_changes_nothing(ctx: AppContext) -> None:
    archive = make(ctx)
    ctx.paths.config_file.write_text("edited: true\n")
    ctx.dry_run = True
    ctx.cmd.dry_run = True
    restore_backup(ctx, archive)
    assert ctx.paths.config_file.read_text() == "edited: true\n"
    assert not ctx.paths.journal.joinpath("x").exists()


def test_restore_tokens_needs_critical_confirmation(
    ctx: AppContext, console_stream: io.StringIO
) -> None:
    archive = make(ctx, exclude_secrets=False, plaintext_secrets=True)
    token = ctx.paths.etc / "tokens/api.token"
    token.unlink()
    ctx.assume_yes = False
    with pytest.raises(AbortedError):
        restore_backup(ctx, archive, only=("tokens",))
    assert not token.exists()
    ctx.assume_yes = True
    restore_backup(ctx, archive, only=("tokens",))
    assert token.exists()
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    assert "critical confirmation given by --yes" in console_stream.getvalue()


def test_restore_unit_triggers_daemon_reload(ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.available.add("systemctl")
    archive = make(ctx)
    (ctx.paths.systemd_units / "local-ai-llama.service").write_text("[Service]\nedited\n")
    report = restore_backup(ctx, archive)
    assert ("systemctl", "daemon-reload") in fake_runner.calls
    assert any("restart" in h for h in report.hints)


def test_restore_refuses_directory_in_place_of_file(ctx: AppContext) -> None:
    archive = make(ctx)
    config = ctx.paths.config_file
    config.unlink()
    config.mkdir()
    with pytest.raises(UsageError, match="not a regular file"):
        restore_backup(ctx, archive)


# -- CLI -------------------------------------------------------------------------------------


@pytest.fixture
def cli(ctx: AppContext, fake_runner: FakeRunner) -> Callable[..., Any]:
    root = typer.Typer()

    @root.callback()
    def main(typer_ctx: typer.Context) -> None:
        typer_ctx.obj = AppContext(
            console=Console(verbosity=Verbosity.NORMAL, stream=io.StringIO()),
            paths=Paths(ctx.paths.root),
            runner=fake_runner,
            interactive=False,
            assume_yes=True,
        )

    root.add_typer(backup_cli.app, name="backup")
    runner = CliRunner()

    def invoke(*args: str) -> Any:
        return runner.invoke(root, list(args))

    return invoke


def test_cli_create_list_verify(cli: Callable[..., Any], tmp_path: Path) -> None:
    result = cli("backup", "create", "--exclude-secrets", "--json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["files"] > 0
    assert data["encrypted"] == "none"
    listed = json.loads(cli("backup", "list", "--json").stdout)
    assert [a["path"] for a in listed["archives"]] == [data["path"]]
    assert cli("backup", "verify", data["path"]).exit_code == 0
    refused = cli("backup", "create", "--json")
    assert refused.exit_code == ExitCode.USAGE
    bad = tmp_path / "local-ai-backup-20260101T000000Z.tar.gz"
    rewrite(Path(data["path"]), bad, lambda m, d: b"x" if m.name.endswith(".yaml") else d)
    assert cli("backup", "verify", str(bad)).exit_code == ExitCode.INTEGRITY


def test_cli_restore_dry_run(cli: Callable[..., Any], ctx: AppContext) -> None:
    path = json.loads(cli("backup", "create", "--exclude-secrets", "--json").stdout)["path"]
    ctx.paths.config_file.write_text("edited: true\n")
    result = cli("backup", "restore", path, "--dry-run", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["dry_run"] is True
    assert ctx.paths.config_file.read_text() == "edited: true\n"
