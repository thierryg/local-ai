"""`local-ai chat users ...` and the groups app through CliRunner, LOCAL_AI_ROOT in tmp."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import chat_users
from local_ai_infra.cli.main import main as main_callback
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.core.paths import Paths
from local_ai_infra.notify import chat as notify_chat
from local_ai_infra.notify.mailer import MailError
from local_ai_infra.webadmin.stores import TokenStore
from local_ai_infra.webchat.users import ChatUserStore

TEMP = "cli temporary passphrase 1"


def root_app() -> typer.Typer:
    """The real global options + the chat users / groups apps (as `local-ai chat` mounts them)."""
    root = typer.Typer()
    root.callback()(main_callback)
    root.add_typer(chat_users.app, name="users")
    root.add_typer(chat_users.groups_app, name="groups")
    return root


def run(*args: str, stdin: str | None = None) -> Any:
    return CliRunner().invoke(root_app(), list(args), input=stdin)


@pytest.fixture
def pw_file(tmp_path: Path) -> Path:
    path = tmp_path / "pw"
    path.write_text(TEMP + "\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def mails(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str | None]]:
    sent: list[tuple[str, str, str | None]] = []

    def capture(kind: str) -> Any:
        def send(_ctx: Any, user: Any, secret: str | None = None) -> None:
            sent.append((kind, user.username, secret))

        return send

    monkeypatch.setattr(notify_chat, "send_invitation", capture("invitation"))
    monkeypatch.setattr(notify_chat, "send_password_reset", capture("password-reset"))
    monkeypatch.setattr(notify_chat, "send_mfa_reset", capture("mfa-reset"))
    return sent


def add(name: str, *extra: str) -> Any:
    return run("--yes", "users", "add", name, "--email", f"{name}@example.org",
               "--first-name", name.title(), "--last-name", "Doe", *extra)  # fmt: skip


def store(root: Path) -> ChatUserStore:
    return ChatUserStore(Paths(root))


def test_add_list_and_json(fake_root: Path, pw_file: Path) -> None:
    result = add("alice", "--password-file", str(pw_file), "--models", "qwen*", "--group", "nope")
    assert result.exit_code == ExitCode.USAGE  # unknown group
    result = add("alice", "--password-file", str(pw_file), "--models", "qwen*")
    assert result.exit_code == 0, result.output
    user = store(fake_root).get("alice")
    assert user is not None
    assert user.must_change_password
    assert user.allowed_models == ["qwen*"]
    assert TEMP not in result.output
    listing = run("--json", "users", "list")
    assert listing.exit_code == 0, listing.output
    data = json.loads(listing.stdout)
    assert data["users"][0]["username"] == "alice"
    assert data["users"][0]["effective_models"] == ["qwen*"]
    assert "password_hash" not in listing.stdout
    dup = add("alice", "--password-file", str(pw_file))
    assert dup.exit_code == ExitCode.CONFLICT


def test_generated_password_printed_once(fake_root: Path) -> None:
    result = add("bob", "--generate", "--all-models")
    assert result.exit_code == 0, result.output
    secret = result.stdout.strip().splitlines()[-1]
    assert store(fake_root).authenticate("bob", secret) is not None
    user = store(fake_root).get("bob")
    assert user is not None
    assert user.allowed_models is None
    log = "\n".join(
        p.read_text() for p in (fake_root / "var/log/local-ai").rglob("*") if p.is_file()
    )
    assert secret not in log


def test_no_password_source_non_interactive(fake_root: Path) -> None:
    result = run("users", "add", "carol", "--email", "c@example.org")
    assert result.exit_code == ExitCode.ABORTED
    assert store(fake_root).get("carol") is None
    both = add("carol", "--generate", "--invite")
    assert both.exit_code == ExitCode.USAGE


def test_invite_send_reset_and_print_link(fake_root: Path, pw_file: Path, mails: list[Any]) -> None:
    result = add("dave", "--invite")
    assert result.exit_code == 0, result.output
    user = store(fake_root).get("dave")
    assert user is not None
    assert not user.has_password
    assert mails[-1][:2] == ("invitation", "dave")
    printed = run("users", "invite", "dave", "--print-link")
    assert printed.exit_code == 0, printed.output
    assert "/_auth/link/" in printed.stdout
    assert run("users", "send-reset", "dave").exit_code == 0  # a reset link also sets a first one
    assert mails[-1][:2] == ("password-reset", "dave")
    add("erin", "--password-file", str(pw_file))
    assert run("users", "send-reset", "erin").exit_code == 0
    assert mails[-1][:2] == ("password-reset", "erin")
    assert run("users", "invite", "erin").exit_code == ExitCode.USAGE


def test_failed_invitation_mail_is_an_error(
    fake_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_a: Any, **_k: Any) -> None:
        raise MailError("SMTP is not configured/enabled")

    monkeypatch.setattr(notify_chat, "send_invitation", fail)
    result = add("frank", "--invite")
    assert result.exit_code == ExitCode.NETWORK
    assert "SMTP is not configured" in result.output
    assert store(fake_root).get("frank") is not None  # account kept; resend with --print-link


def test_lifecycle_and_tokens(fake_root: Path, pw_file: Path, mails: list[Any]) -> None:
    add("gina", "--password-file", str(pw_file))
    assert run("users", "disable", "gina").exit_code == 0
    gina = store(fake_root).get("gina")
    assert gina is not None
    assert gina.disabled
    created = run("users", "token-create", "gina", "--label", "laptop")
    assert created.exit_code == ExitCode.USAGE  # disabled users get no token
    assert run("users", "enable", "gina").exit_code == 0
    created = run("users", "token-create", "gina", "--label", "laptop", "--days", "3")
    assert created.exit_code == 0, created.output
    secret = created.stdout.strip().splitlines()[-1]
    assert secret.startswith("lai_")
    listing = run("--json", "users", "tokens", "gina")
    tokens = json.loads(listing.stdout)["tokens"]
    assert tokens[0]["client"] == "user:gina/laptop"
    assert secret not in listing.stdout
    assert run("users", "set-models", "gina", "llama3*").exit_code == 0
    assert run("users", "set-models", "gina").exit_code != 0
    new = fake_root / "pw2"
    new.write_text("another cli passphrase 2\n")
    assert run("users", "passwd", "gina", "--password-file", str(new)).exit_code == 0
    assert store(fake_root).authenticate("gina", "another cli passphrase 2") is not None
    assert run("--yes", "users", "reset-mfa", "gina").exit_code == 0
    assert mails[-1][:2] == ("mfa-reset", "gina")
    assert run("users", "token-revoke", "gina", "tok_nope").exit_code != 0
    revoked = run("users", "token-revoke", "gina", tokens[0]["id"])
    assert revoked.exit_code == 0, revoked.output
    run("users", "token-create", "gina", "--label", "phone")
    deleted = run("--json", "--yes", "users", "delete", "gina")
    assert deleted.exit_code == 0, deleted.output
    assert json.loads(deleted.stdout)["tokens_revoked"] == 1
    assert not any(r.active for r in TokenStore(Paths(fake_root)).load())
    assert run("users", "delete", "gina", "--yes").exit_code == ExitCode.USAGE


def test_groups(fake_root: Path, pw_file: Path) -> None:
    result = run("groups", "add", "devs", "--description", "Developers", "-m", "qwen*",
                 "--mfa-required")  # fmt: skip
    assert result.exit_code == 0, result.output
    add("hugo", "--password-file", str(pw_file), "--group", "devs", "--all-models")
    data = json.loads(run("--json", "users", "list").stdout)
    assert data["users"][0]["effective_models"] == ["qwen*"]
    listing = json.loads(run("--json", "groups", "list").stdout)
    assert listing["groups"][0]["members"] == ["hugo"]
    assert run("groups", "update", "devs", "--all-models").exit_code == 0
    assert store(fake_root).load_groups()["devs"].allowed_models is None
    assert run("users", "set-groups", "hugo").exit_code == 0
    assert run("--yes", "groups", "delete", "devs").exit_code == 0
    assert "devs" not in store(fake_root).load_groups()
    assert run("--yes", "groups", "delete", "devs").exit_code != 0


def test_dry_run_writes_nothing(fake_root: Path) -> None:
    result = run("users", "add", "ivan", "--email", "i@example.org", "--generate", "--dry-run")
    assert result.exit_code == 0, result.output
    assert store(fake_root).get("ivan") is None
    assert not (fake_root / "etc/local-ai/chat").exists()
