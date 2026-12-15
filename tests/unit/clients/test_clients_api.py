"""Stable API consumed by the web console: list_clients / get_client / Endpoint."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from clients_fakes import MODEL, SECRET

from local_ai_infra.clients import CATEGORIES, Endpoint, get_client, list_clients
from local_ai_infra.clients.base import Api, ClientAdapter, SupportLevel, TokenRef

ENDPOINT = Endpoint.from_url("https://127.0.0.1:8443")
TOKEN = TokenRef(Path("/home/u/.config/local-ai/token"))
CLIENTS = list_clients()


@pytest.mark.parametrize("client", CLIENTS, ids=[c.name for c in CLIENTS])
def test_every_client_exposes_the_console_contract(client: ClientAdapter) -> None:
    assert client.category in CATEGORIES
    assert client.homepage.startswith("https://")
    assert client.sources
    assert all(src.startswith("https://") for src in client.sources)
    assert isinstance(client.support_level, SupportLevel)
    assert isinstance(client.required_api, Api)
    steps = client.setup_steps(ENDPOINT, MODEL)
    assert steps
    assert all(isinstance(step, str) and step for step in steps)
    files = client.render(ENDPOINT, MODEL, TOKEN)
    if client.supported and not files:
        assert any("No settings file possible" in s for s in steps)
    for generated in files:
        assert SECRET not in generated.content
    assert isinstance(client.env(ENDPOINT, MODEL), dict)


def test_setup_steps_are_pure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for client in CLIENTS:
        client.setup_steps(ENDPOINT, MODEL)
        client.render(ENDPOINT, MODEL, TOKEN)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["chatgpt", "gemini-app", "cursor", "windsurf", "gemini-cli"])
def test_products_that_cannot_use_the_local_model(name: str) -> None:
    client = get_client(name)
    assert client.support_level is SupportLevel.NOT_SUPPORTED
    assert client.render(ENDPOINT, MODEL, TOKEN) == []
    assert client.setup_steps(ENDPOINT, MODEL)[0].startswith("**Not supported.**")


@pytest.mark.parametrize("name", ["chatgpt", "gemini-app", "gemini-cli"])
def test_mcp_is_tools_only(name: str) -> None:
    client = get_client(name)
    assert client.mcp_support is SupportLevel.NATIVE
    text = " ".join([client.explain(), *client.limitations, *client.manual_steps])
    assert "TOOLS" in text


def test_zed_provider_and_key_env() -> None:
    zed = get_client("zed")
    files = zed.render(ENDPOINT, MODEL, TOKEN)
    settings = next(f for f in files if f.relpath.name == "settings.json")
    provider = json.loads(settings.content)["language_models"]["openai_compatible"]["local-ai"]
    assert provider["api_url"] == ENDPOINT.openai_base
    assert zed.token_env == ("LOCAL_AI_API_KEY",)  # Zed: <PROVIDER_ID>_API_KEY
    assert any(f.relpath.name == "zed-local" for f in files)


def test_vscode_copilot_custom_endpoint_snippet() -> None:
    files = get_client("copilot").render(ENDPOINT, MODEL, TOKEN)
    doc = json.loads(files[0].content)
    assert doc[0]["vendor"] == "customendpoint"
    assert doc[0]["apiKey"].startswith("${input:")
    assert doc[0]["models"][0]["url"] == f"{ENDPOINT.openai_base}/chat/completions"


def test_ui_only_products_explain_missing_settings_file() -> None:
    steps = get_client("jetbrains-ai").setup_steps(ENDPOINT, MODEL)
    assert any(s.startswith("No settings file possible") for s in steps)
    assert any("Providers & API keys" in s for s in steps)
