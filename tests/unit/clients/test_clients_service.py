"""ClientService: plan/apply/unconfigure under a temporary HOME, smoke tests via FakeRunner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from clients_fakes import MODEL, SECRET
from tests.conftest import FakeRunner

from local_ai_infra.clients.base import Endpoint, Scope, TokenRef
from local_ai_infra.clients.probe import Status
from local_ai_infra.clients.registry import get_adapter
from local_ai_infra.clients.service import (
    ClientService,
    UserPaths,
    default_token_file,
    endpoint_from_settings,
)
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, PrecheckError, UnsupportedError, UsageError
from local_ai_infra.settings import Settings


@pytest.fixture
def service(app_ctx: AppContext, home: Path) -> ClientService:
    return ClientService(app_ctx, home=home, environ={})


def configure(
    service: ClientService, name: str, *, scope: Scope = Scope.USER, project: Path | None = None
) -> list[Path]:
    adapter = get_adapter(name)
    planned = service.plan(service.render(adapter, MODEL, scope=scope), project)
    service.apply(adapter, planned)
    return [p.path for p in planned]


def test_user_paths_keep_state_in_home(home: Path) -> None:
    paths = UserPaths(Path("/"), home)
    assert paths.state == home / ".local/state/local-ai"
    assert paths.backups.is_relative_to(home)
    assert paths.journal.is_relative_to(home)


ANY_V4 = "0.0.0.0"  # noqa: S104 - a config value; nothing binds in this test


def test_endpoint_from_settings() -> None:
    assert endpoint_from_settings(Settings()).base_url == "https://127.0.0.1:8443"
    settings = Settings.model_validate(
        {"server": {"bind_address": ANY_V4, "tls": False, "allow_lan": True}}
    )
    assert endpoint_from_settings(settings).base_url == "http://127.0.0.1:8443"
    v6 = Settings.model_validate({"server": {"bind_address": "fd00::1"}})
    assert endpoint_from_settings(v6).base_url == "https://[fd00::1]:8443"
    custom = Settings.model_validate({"clients": {"base_url": "https://ai.lan/v1"}})
    assert endpoint_from_settings(custom).openai_base == "https://ai.lan/v1"


def test_default_token_file(home: Path) -> None:
    assert default_token_file(home, {}) == home / ".config/local-ai/token"
    assert default_token_file(home, {"LOCAL_AI_TOKEN_FILE": "/x/t"}) == Path("/x/t")


def test_configure_creates_files_with_modes_and_state(service: ClientService, home: Path) -> None:
    paths = configure(service, "codex")
    config, wrapper = home / ".codex/config.toml", home / ".local/bin/codex-local"
    assert set(paths) == {config, wrapper}
    assert config.stat().st_mode & 0o777 == 0o600
    assert wrapper.stat().st_mode & 0o777 == 0o700
    assert SECRET not in config.read_text() + wrapper.read_text()
    state = json.loads(service.state_file(get_adapter("codex")).read_text())
    assert state["files"][str(config)]["existed"] is False
    # nothing written outside HOME (LOCAL_AI_ROOT untouched by user operations)
    assert not (service.ctx.paths.state / "managed-files.json").exists()


def test_merge_into_existing_config_keeps_keys_and_backup(
    service: ClientService, home: Path
) -> None:
    target = home / ".config/opencode/opencode.json"
    target.parent.mkdir(parents=True)
    original = json.dumps({"theme": "tokyonight", "providers": {"ollama": {"x": 1}}})
    target.write_text(original)
    configure(service, "opencode")
    merged = json.loads(target.read_text())
    assert merged["theme"] == "tokyonight"
    assert merged["providers"]["ollama"] == {"x": 1}
    assert merged["providers"]["local-ai"]["settings"]["baseURL"].endswith("/v1")
    backups = list((home / ".local/state/local-ai/backups").rglob("opencode.json"))
    assert len(backups) == 1
    assert backups[0].read_text() == original


def test_unmergeable_existing_config_is_a_conflict(service: ClientService, home: Path) -> None:
    target = home / ".config/kilo/kilo.jsonc"
    target.parent.mkdir(parents=True)
    target.write_text('{\n  // my comment\n  "model": "x"\n}\n')
    with pytest.raises(ConflictError, match="cannot merge"):
        configure(service, "kilo")
    assert "my comment" in target.read_text()  # untouched


def test_force_replaces_unmergeable_file_with_backup(
    app_ctx: AppContext, service: ClientService, home: Path
) -> None:
    target = home / ".config/kilo/kilo.jsonc"
    target.parent.mkdir(parents=True)
    target.write_text("{ // comment\n}\n")
    app_ctx.force = True
    configure(service, "kilo")
    assert json.loads(target.read_text())["model"] == f"openai-compatible/{MODEL}"
    assert list((home / ".local/state/local-ai/backups").rglob("kilo.jsonc"))


def test_foreign_owned_file_is_never_overwritten(service: ClientService, home: Path) -> None:
    wrapper = home / ".local/bin/claude-local"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("#!/bin/sh\necho mine\n")
    with pytest.raises(ConflictError, match="refusing to overwrite"):
        configure(service, "claude-code")
    assert "mine" in wrapper.read_text()


def test_reconfigure_own_files_is_allowed_and_idempotent(
    service: ClientService, home: Path
) -> None:
    configure(service, "goose")
    adapter = get_adapter("goose")
    planned = service.plan(service.render(adapter, MODEL))
    assert {p.action for p in planned} == {"unchanged"}
    planned = service.plan(service.render(adapter, "other-model"))
    assert {p.action for p in planned} == {"update"}
    service.apply(adapter, planned)
    assert "other-model" in (home / ".config/goose/custom_providers/local_ai.json").read_text()


def test_unconfigure_restores_original_and_removes_created(
    service: ClientService, home: Path, tmp_path: Path
) -> None:
    project = tmp_path / "proj"
    settings = project / ".claude/settings.local.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"permissions": {"allow": ["Read"]}}\n')
    settings.chmod(0o644)
    configure(service, "claude-code", scope=Scope.PROJECT, project=project)
    assert "ANTHROPIC_BASE_URL" in settings.read_text()
    # reconfigure must not lose the ORIGINAL backup
    adapter = get_adapter("claude-code")
    service.apply(
        adapter, service.plan(service.render(adapter, "m2", scope=Scope.PROJECT), project)
    )
    done = service.unconfigure(adapter)
    assert settings.read_text() == '{"permissions": {"allow": ["Read"]}}\n'
    assert settings.stat().st_mode & 0o777 == 0o644
    assert not (home / ".local/bin/claude-local").exists()
    assert any(d.startswith("restored") for d in done)
    assert not service.state_file(adapter).exists()
    assert service.unconfigure(adapter) == []


def test_unconfigure_refuses_edited_files(service: ClientService, home: Path) -> None:
    configure(service, "aider")
    wrapper = home / ".local/bin/aider-local"
    wrapper.write_text(wrapper.read_text() + "# edited\n")
    with pytest.raises(ConflictError, match="edited"):
        service.unconfigure(get_adapter("aider"))
    assert wrapper.exists()


def test_dry_run_writes_nothing(app_ctx: AppContext, service: ClientService, home: Path) -> None:
    app_ctx.dry_run = True
    configure(service, "qwen-code")
    assert not (home / ".qwen").exists()
    assert not (home / ".local").exists()


def test_unsupported_client_refuses(service: ClientService) -> None:
    with pytest.raises(UnsupportedError, match="NOT SUPPORTED"):
        service.render(get_adapter("gemini-cli"), MODEL)


def test_project_scope_falls_back_to_user_when_undocumented(service: ClientService) -> None:
    files = service.render(get_adapter("codex"), MODEL, scope=Scope.PROJECT)
    assert all(f.base.value == "home" for f in files)


def test_resolve_model(service: ClientService) -> None:
    assert service.resolve_model("x") == "x"
    with pytest.raises(UsageError, match="no model"):
        service.resolve_model(None)


# -- smoke tests -----------------------------------------------------------------------
def smoke(service: ClientService, name: str, token_ref: TokenRef, endpoint: Endpoint):  # type: ignore[no-untyped-def]
    return service.smoke_test(
        get_adapter(name),
        MODEL,
        prompt="Reply with exactly: LOCAL-AI-OK",
        endpoint=endpoint,
        token_ref=token_ref,
    )


def test_smoke_pass_injects_token_as_secret_env(
    service: ClientService,
    fake_runner: FakeRunner,
    token_ref: TokenRef,
    endpoint: Endpoint,
    home: Path,
) -> None:
    fake_runner.available = {"claude"}
    fake_runner.script[("claude", "-p")] = (0, "LOCAL-AI-OK\n", "")
    captured: dict[str, object] = {}
    original = fake_runner.run

    def spy(argv, **kwargs):  # type: ignore[no-untyped-def]
        captured.update(kwargs)
        return original(argv, **kwargs)

    fake_runner.run = spy  # type: ignore[method-assign]
    result = smoke(service, "claude-code", token_ref, endpoint)
    assert result.status is Status.PASS
    assert result.argv[:2] == ["claude", "-p"]
    assert captured["secret_env"] == {"ANTHROPIC_AUTH_TOKEN": SECRET}
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["HOME"] == str(home)
    assert env["ANTHROPIC_API_KEY"] == ""  # cloud key neutralized
    assert SECRET not in json.dumps(env)
    assert captured["mutating"] is False


def test_smoke_fail_and_skip(
    service: ClientService, fake_runner: FakeRunner, token_ref: TokenRef, endpoint: Endpoint
) -> None:
    assert smoke(service, "codex", token_ref, endpoint).status is Status.SKIP  # not installed
    fake_runner.available = {"codex", "qwen"}
    fake_runner.script[("codex", "exec")] = (0, "something else", "")
    assert smoke(service, "codex", token_ref, endpoint).status is Status.FAIL
    fake_runner.script[("qwen", "-p")] = (1, "", "401 Unauthorized")
    failed = smoke(service, "qwen-code", token_ref, endpoint)
    assert failed.status is Status.FAIL
    assert "exit 1" in failed.detail
    assert smoke(service, "gemini-cli", token_ref, endpoint).status is Status.SKIP
    assert smoke(service, "open-webui", token_ref, endpoint).status is Status.SKIP


def test_smoke_requires_readable_token(
    service: ClientService, fake_runner: FakeRunner, endpoint: Endpoint, home: Path
) -> None:
    fake_runner.available = {"aider"}
    with pytest.raises(PrecheckError, match="token file"):
        smoke(service, "aider", TokenRef(home / "missing"), endpoint)
