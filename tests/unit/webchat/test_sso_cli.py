"""`local-ai chat sso ...` through CliRunner (LOCAL_AI_ROOT in tmp, fake IdP transport)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import typer
from typer.testing import CliRunner

pytest.importorskip("argon2")
pytest.importorskip("cryptography")

from local_ai_infra.cli import chat_sso
from local_ai_infra.cli.main import main as main_callback
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.core.paths import Paths
from local_ai_infra.webchat import sso as sso_module
from local_ai_infra.webchat.sso_config import load_sso_settings, sso_settings_file
from local_ai_infra.webchat.users import ChatUserStore, ExternalProfile
from tests.unit.webchat.chatkit import PASSWORD
from tests.unit.webchat.fake_idp import (
    CLIENT_SECRET,
    ISSUER,
    SYNC_ID,
    SYNC_SECRET,
    FakeIdp,
)


def run(*args: str) -> Any:
    root = typer.Typer()
    root.callback()(main_callback)
    root.add_typer(chat_sso.app, name="sso")
    return CliRunner().invoke(root, list(args))


@pytest.fixture
def idp(monkeypatch: pytest.MonkeyPatch) -> FakeIdp:
    fake = FakeIdp()
    fake.add_user("ada")
    original = sso_module.http_client

    def patched(settings: Any, paths: Any = None, transport: Any = None) -> httpx.Client:
        return original(settings, paths, transport or fake.transport())

    monkeypatch.setattr(sso_module, "http_client", patched)
    return fake


@pytest.fixture
def secret_files(tmp_path: Path) -> tuple[Path, Path]:
    client, sync = tmp_path / "client", tmp_path / "sync"
    client.write_text(CLIENT_SECRET + "\n")
    sync.write_text(SYNC_SECRET + "\n")
    return client, sync


def configure(secret_files: tuple[Path, Path], *extra: str) -> Any:
    return run(
        "--yes",
        "sso",
        "set",
        "enabled=true",
        f"issuer={ISSUER}",
        "client_id=local-ai-chat",
        "group_mapping={staff: [chat-users]}",
        "--client-secret-file",
        str(secret_files[0]),
        *extra,
    )


def test_set_status_and_secrets(fake_root: Path, secret_files: tuple[Path, Path]) -> None:
    result = configure(secret_files, "sync.realm=acme", "scopes=[openid, email]")
    assert result.exit_code == 0, result.output
    paths = Paths(fake_root)
    settings = load_sso_settings(paths)
    assert settings.enabled
    assert settings.sync.realm == "acme"
    assert settings.scopes == ("openid", "email")
    secret = fake_root / "etc/local-ai/secrets/chat-sso-client-secret"
    assert secret.read_text().strip() == CLIENT_SECRET
    assert CLIENT_SECRET not in result.output
    assert CLIENT_SECRET not in sso_settings_file(paths).read_text()
    status = run("--json", "sso", "status")
    assert status.exit_code == 0, status.output
    data = json.loads(status.stdout)
    assert data["client_secret_set"]
    assert data["settings"]["issuer"] == ISSUER
    assert CLIENT_SECRET not in status.stdout
    unset = run("--yes", "sso", "set", "--unset", "sync.realm")
    assert unset.exit_code == 0, unset.output
    assert load_sso_settings(paths).sync.realm == ""


def test_set_rejects_invalid(fake_root: Path, secret_files: tuple[Path, Path]) -> None:
    result = run("--yes", "sso", "set", "enabled=true", "issuer=http://idp.example.org")
    assert result.exit_code == ExitCode.CONFIG, result.output
    assert not sso_settings_file(Paths(fake_root)).exists()
    assert run("--yes", "sso", "set", "novalue").exit_code == ExitCode.USAGE


def test_discovery_test(fake_root: Path, secret_files: tuple[Path, Path], idp: FakeIdp) -> None:
    configure(secret_files)
    result = run("--json", "sso", "test")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["token_endpoint"].endswith("/token")
    idp.discovery_extra = {"issuer": "https://evil"}
    assert run("sso", "test").exit_code == ExitCode.VERIFY


def test_sync_link_unlink_preview(
    fake_root: Path,
    secret_files: tuple[Path, Path],
    idp: FakeIdp,
    tmp_path: Path,
    app_ctx: AppContext,
) -> None:
    configure(
        secret_files,
        "provisioning=jit+pull",
        "sync.adapter=keycloak",
        f"sync.client_id={SYNC_ID}",
        "--sync-secret-file",
        str(secret_files[1]),
    )
    store = ChatUserStore(Paths(fake_root))
    with app_ctx.transaction("t") as tx:
        store.sso_upsert(
            tx, ExternalProfile(ISSUER, "0000-ada", "ada", "ada@corp.example", "Ada", "L", (), ())
        )
        store.create(
            tx,
            "bob",
            PASSWORD,
            email="bob@example.org",
            first_name="Bob",
            last_name="B",
            actor="admin",
        )
    idp.users["0000-ada"].enabled = False
    result = run("--json", "sso", "sync")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["changes"][0]["change"] == "disabled"
    user = store.get("ada")
    assert user is not None
    assert user.disabled
    link = run("--yes", "sso", "link", "bob", "--subject", "0000-bob")
    assert link.exit_code == 0, link.output
    bob = store.get("bob")
    assert bob is not None
    assert bob.external_id == f"{ISSUER}#0000-bob"
    assert run("--yes", "sso", "unlink", "bob").exit_code == 0
    sample = tmp_path / "claims.json"
    sample.write_text(
        json.dumps(
            {
                "sub": "x",
                "email": "x@corp.example",
                "email_verified": True,
                "groups": ["/staff"],
                "preferred_username": "X",
            }
        )
    )
    preview = run("--json", "sso", "preview", str(sample))
    assert preview.exit_code == 0, preview.output
    assert json.loads(preview.stdout)["groups"] == ["chat-users"]
