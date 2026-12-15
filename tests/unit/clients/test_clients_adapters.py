"""Every adapter renders valid, secret-free configuration with correct file modes."""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml
from clients_fakes import MODEL, SECRET
from tests.conftest import FakeRunner

from local_ai_infra.clients.adapters import ALL_ADAPTERS
from local_ai_infra.clients.base import (
    SMOKE_PROMPT,
    Api,
    ClientAdapter,
    Endpoint,
    FileFormat,
    Scope,
    SupportLevel,
    TokenRef,
)
from local_ai_infra.clients.registry import get_adapter, names
from local_ai_infra.core.errors import UsageError

SUPPORTED = [cls for cls in ALL_ADAPTERS if cls().supported]
WRAPPED = [cls for cls in SUPPORTED if cls().wrapper_relpath is not None]
# No verified config key selects the default model for these: picked in the client/UI.
MODEL_CHOSEN_IN_CLIENT = {"crush", "open-webui"}
IDS = [cls.name for cls in ALL_ADAPTERS]


def parse(fmt: FileFormat, content: str) -> object:
    if fmt is FileFormat.JSON:
        return json.loads(content)
    if fmt is FileFormat.YAML:
        return yaml.safe_load(content)
    if fmt is FileFormat.TOML:
        return tomllib.loads(content)
    return content


@pytest.mark.parametrize("cls", ALL_ADAPTERS, ids=IDS)
@pytest.mark.parametrize("scope", list(Scope))
def test_rendered_files_are_valid_and_secret_free(
    cls: type[ClientAdapter], scope: Scope, endpoint: Endpoint, token_ref: TokenRef
) -> None:
    adapter = cls()
    files = adapter.render(endpoint, MODEL, token_ref, scope=scope)
    if not adapter.supported:
        assert files == []
        return
    for generated in files:
        assert not generated.relpath.is_absolute()
        assert ".." not in generated.relpath.parts
        assert SECRET not in generated.content
        parse(generated.fmt, generated.content)  # raises if invalid
        if generated.fmt is FileFormat.SHELL:
            assert generated.mode == 0o700
            assert generated.content.startswith("#!/bin/sh\n")
            assert str(token_ref.path) in generated.content
        else:
            assert generated.mode == 0o600
            # every config names the endpoint it targets
            assert endpoint.base_url in generated.content


@pytest.mark.parametrize("cls", SUPPORTED, ids=[c.name for c in SUPPORTED])
def test_model_and_endpoint_reach_the_client(
    cls: type[ClientAdapter], endpoint: Endpoint, token_ref: TokenRef
) -> None:
    adapter = cls()
    text = "\n".join(f.content for f in adapter.render(endpoint, MODEL, token_ref))
    text += "\n".join(adapter.env_lines(endpoint, MODEL, token_ref))
    argv = adapter.smoke_argv(SMOKE_PROMPT, MODEL) or []
    if adapter.manual_steps and not text.strip():
        return  # UI-configured client (Cline): manual steps only
    if adapter.name not in MODEL_CHOSEN_IN_CLIENT:
        assert MODEL in text or MODEL in argv
    assert endpoint.base_url in text or adapter.name == "cline"


@pytest.mark.parametrize("cls", WRAPPED, ids=[c.name for c in WRAPPED])
def test_wrapper_scripts_are_valid_shell(
    cls: type[ClientAdapter], endpoint: Endpoint, token_ref: TokenRef, tmp_path: Path
) -> None:
    sh = shutil.which("sh")
    wrapper = cls().wrapper(endpoint, MODEL, token_ref)
    assert wrapper is not None
    if sh is None:
        pytest.skip("sh not available")
    script = tmp_path / "w.sh"
    script.write_text(wrapper.content)
    subprocess.run([sh, "-n", str(script)], check=True)  # syntax only, never executed


def test_wrapper_injects_token_from_file_at_run_time(
    endpoint: Endpoint, token_ref: TokenRef
) -> None:
    wrapper = get_adapter("claude-code").wrapper(endpoint, MODEL, token_ref)
    assert wrapper is not None
    assert 'ANTHROPIC_AUTH_TOKEN="$local_ai_token"' in wrapper.content
    assert "unset ANTHROPIC_API_KEY" in wrapper.content  # cloud key never sent locally
    assert wrapper.content.rstrip().endswith('exec claude "$@"')


def test_claude_code_env_follows_research(endpoint: Endpoint) -> None:
    env = get_adapter("claude").env(endpoint, MODEL)
    assert env["ANTHROPIC_BASE_URL"] == "https://127.0.0.1:8443"  # no /v1 for Anthropic
    for alias in ("OPUS", "SONNET", "HAIKU"):
        assert env[f"ANTHROPIC_DEFAULT_{alias}_MODEL"] == MODEL
    assert env["CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS"] == "1"
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "32768"


def test_claude_code_user_scope_never_touches_settings_json(
    endpoint: Endpoint, token_ref: TokenRef
) -> None:
    files = get_adapter("claude-code").render(endpoint, MODEL, token_ref, scope=Scope.USER)
    assert [str(f.relpath) for f in files] == [".local/bin/claude-local"]
    project = get_adapter("claude-code").render(endpoint, MODEL, token_ref, scope=Scope.PROJECT)
    settings = [f for f in project if f.relpath.name == "settings.local.json"]
    assert json.loads(settings[0].content)["env"]["ANTHROPIC_MODEL"] == MODEL
    assert "ANTHROPIC_AUTH_TOKEN" not in settings[0].content


def test_codex_requires_responses_api(endpoint: Endpoint, token_ref: TokenRef) -> None:
    adapter = get_adapter("codex")
    assert adapter.required_api is Api.OPENAI_RESPONSES
    assert adapter.support[Api.OPENAI_CHAT] is SupportLevel.NOT_SUPPORTED
    config = tomllib.loads(adapter.render(endpoint, MODEL, token_ref)[0].content)
    provider = config["model_providers"][config["model_provider"]]
    assert provider["wire_api"] == "responses"
    assert provider["base_url"] == "https://127.0.0.1:8443/v1"
    assert provider["env_key"] == "LOCAL_AI_API_KEY"
    assert config["model_provider"] not in ("openai", "ollama", "lmstudio")  # reserved IDs


def test_opencode_v2_schema(endpoint: Endpoint, token_ref: TokenRef) -> None:
    doc = json.loads(get_adapter("opencode").render(endpoint, MODEL, token_ref)[0].content)
    provider = doc["providers"]["local-ai"]
    assert provider["package"] == "@opencode/ai/providers/openai-compatible"
    assert provider["settings"]["baseURL"] == endpoint.openai_base
    assert provider["env"] == ["LOCAL_AI_API_KEY"]
    assert provider["models"][MODEL]["capabilities"]["tools"] is True


def test_kilo_uses_env_reference_for_the_key(endpoint: Endpoint, token_ref: TokenRef) -> None:
    files = get_adapter("kilo").render(endpoint, MODEL, token_ref, scope=Scope.PROJECT)
    assert str(files[0].relpath) == ".config/kilo/kilo.jsonc"  # global only: {env:} ignored
    doc = json.loads(files[0].content)
    options = doc["provider"]["openai-compatible"]["options"]
    assert options["apiKey"] == "{env:LOCAL_AI_API_KEY}"
    assert doc["model"] == f"openai-compatible/{MODEL}"


def test_goose_custom_provider_fields(endpoint: Endpoint, token_ref: TokenRef) -> None:
    doc = json.loads(get_adapter("goose").render(endpoint, MODEL, token_ref)[0].content)
    assert doc["engine"] == "openai"
    assert doc["base_url"] == "https://127.0.0.1:8443/v1/chat/completions"
    assert doc["api_key_env"] == "LOCAL_AI_API_KEY"


def test_continue_and_qwen_and_librechat(endpoint: Endpoint, token_ref: TokenRef) -> None:
    cont = yaml.safe_load(get_adapter("cn").render(endpoint, MODEL, token_ref)[0].content)
    assert cont["models"][0]["apiBase"] == endpoint.openai_base
    assert "apiKey" not in cont["models"][0]  # no verified secret reference: never a token
    qwen = json.loads(get_adapter("qwen").render(endpoint, MODEL, token_ref)[0].content)
    assert qwen["modelProviders"]["openai"][0]["envKey"] == "LOCAL_AI_API_KEY"
    libre = yaml.safe_load(get_adapter("librechat").render(endpoint, MODEL, token_ref)[0].content)
    assert libre["endpoints"]["custom"][0]["baseURL"] == endpoint.openai_base


def test_gemini_cli_is_not_supported(endpoint: Endpoint, token_ref: TokenRef) -> None:
    adapter = get_adapter("gemini")
    assert adapter.support_level is SupportLevel.NOT_SUPPORTED
    assert all(level is SupportLevel.NOT_SUPPORTED for level in adapter.support.values())
    assert adapter.render(endpoint, MODEL, token_ref) == []
    assert adapter.smoke_argv(SMOKE_PROMPT, MODEL) is None
    assert adapter.wrapper_relpath is None
    assert "GOOGLE_GEMINI_BASE_URL" in adapter.explain()


def test_env_lines_reference_token_file_never_value(
    endpoint: Endpoint, token_ref: TokenRef
) -> None:
    for cls in SUPPORTED:
        lines = cls().env_lines(endpoint, MODEL, token_ref)
        assert all(SECRET not in line for line in lines)
        for var in cls.token_env:
            assert f'export {var}="$(cat {token_ref.path})"' in lines


@pytest.mark.parametrize(
    ("name", "argv0", "flag"),
    [
        ("claude-code", "claude", "-p"),
        ("opencode", "opencode", "run"),
        ("aider", "aider", "--message"),
        ("codex", "codex", "exec"),
        ("qwen-code", "qwen", "-p"),
        ("goose", "goose", "-t"),
        ("crush", "crush", "run"),
        ("continue", "cn", "-p"),
        ("kilo", "kilo", "run"),
        ("cline", "cline", "-y"),
    ],
)
def test_smoke_argv_uses_documented_non_interactive_mode(name: str, argv0: str, flag: str) -> None:
    argv = get_adapter(name).smoke_argv(SMOKE_PROMPT, MODEL)
    assert argv is not None
    assert argv[0] == argv0
    assert flag in argv
    assert SMOKE_PROMPT in argv


def test_detect_uses_which_and_version(console: object) -> None:
    runner = FakeRunner(console)  # type: ignore[arg-type]
    runner.available = {"claude"}
    runner.script[("claude", "--version")] = (0, "2.1.347 (Claude Code)\n", "")
    found = get_adapter("claude").detect(runner)
    assert found.installed
    assert found.version == "2.1.347 (Claude Code)"
    assert runner.calls == [("claude", "--version")]
    assert not get_adapter("codex").detect(runner).installed


def test_registry_aliases_and_errors() -> None:
    assert len(names()) == len(set(names())) == 21
    assert get_adapter("CN").name == "continue"
    with pytest.raises(UsageError, match="archived"):
        get_adapter("roo-code")
    with pytest.raises(UsageError, match="unknown client"):
        get_adapter("nope")


def test_endpoint_normalization() -> None:
    ep = Endpoint.from_url("http://10.0.0.5:8443/v1/")
    assert ep.base_url == "http://10.0.0.5:8443"
    assert ep.openai_base == "http://10.0.0.5:8443/v1"
    assert not ep.is_https
    with pytest.raises(ValueError, match="http"):
        Endpoint.from_url("ftp://x")
