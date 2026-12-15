"""Merging generated configuration into existing user files."""

from __future__ import annotations

import json
import tomllib
from pathlib import PurePosixPath

import pytest
import yaml
from clients_fakes import MODEL

from local_ai_infra.clients.base import Endpoint, FileFormat, GeneratedFile, MergeMode, TokenRef
from local_ai_infra.clients.merge import (
    MergeError,
    deep_merge,
    merge_codex_toml,
    merge_text,
    unified_diff,
)
from local_ai_infra.clients.registry import get_adapter


def test_deep_merge_preserves_unrelated_keys_and_matches_list_items() -> None:
    existing = {
        "theme": "dark",
        "providers": {"other": {"x": 1}, "local-ai": {"old": True, "keep": 1}},
        "models": [{"name": "a", "v": 1}, {"name": "local-ai/m", "v": 1}],
    }
    ours = {
        "providers": {"local-ai": {"old": False}},
        "models": [{"name": "local-ai/m", "v": 2}, {"name": "new", "v": 3}],
    }
    merged = deep_merge(existing, ours)
    assert merged["theme"] == "dark"
    assert merged["providers"]["other"] == {"x": 1}
    assert merged["providers"]["local-ai"] == {"old": False, "keep": 1}
    assert merged["models"] == [
        {"name": "a", "v": 1},
        {"name": "local-ai/m", "v": 2},
        {"name": "new", "v": 3},
    ]


def test_preserve_keys_keep_existing_top_level_values() -> None:
    merged = deep_merge({"name": "mine", "schema": "v1"}, {"name": "local-ai", "x": 1}, ("name",))
    assert merged == {"name": "mine", "schema": "v1", "x": 1}


def test_merge_json_opencode(endpoint: Endpoint, token_ref: TokenRef) -> None:
    generated = get_adapter("opencode").render(endpoint, MODEL, token_ref)[0]
    existing = json.dumps({"$schema": "custom", "theme": "x", "providers": {"ollama": {}}})
    merged = json.loads(merge_text(generated, existing))
    assert merged["$schema"] == "custom"  # preserved
    assert merged["theme"] == "x"
    assert set(merged["providers"]) == {"ollama", "local-ai"}


def test_merge_yaml_continue(endpoint: Endpoint, token_ref: TokenRef) -> None:
    generated = get_adapter("continue").render(endpoint, MODEL, token_ref)[0]
    existing = (
        "name: Mine\nversion: 1.2.3\nschema: v1\nmodels:\n  - name: gpt\n    provider: openai\n"
    )
    merged = yaml.safe_load(merge_text(generated, existing))
    assert merged["name"] == "Mine"
    assert [m["name"] for m in merged["models"]] == ["gpt", f"local-ai/{MODEL}"]


@pytest.mark.parametrize("bad", ["{ // comment\n}", "[1, 2]", "{not json"])
def test_unmergeable_json_raises(bad: str, endpoint: Endpoint, token_ref: TokenRef) -> None:
    generated = get_adapter("kilo").render(endpoint, MODEL, token_ref)[0]
    with pytest.raises(MergeError):
        merge_text(generated, bad)


def test_replace_mode_is_not_mergeable() -> None:
    generated = GeneratedFile(PurePosixPath("x"), "a", FileFormat.SHELL)
    assert generated.merge is MergeMode.REPLACE
    with pytest.raises(MergeError):
        merge_text(generated, "b")


CODEX_EXISTING = """\
# my codex config
model = "gpt-5"
model_provider = "openai"
approval_policy = "on-request"

[mcp_servers.docs]
command = "docs-server"

[model_providers.local_ai]
name = "stale"
base_url = "http://old/v1"

[model_providers.local_ai.http_headers]
X = "1"

[model_providers.mine]
name = "Mine"
base_url = "http://mine/v1"
"""


def test_merge_codex_toml_preserves_everything_else(
    endpoint: Endpoint, token_ref: TokenRef
) -> None:
    ours = get_adapter("codex").render(endpoint, MODEL, token_ref)[0].content
    merged_text = merge_codex_toml(CODEX_EXISTING, ours)
    merged = tomllib.loads(merged_text)
    assert merged["model"] == MODEL
    assert merged["model_provider"] == "local_ai"
    assert merged["approval_policy"] == "on-request"
    assert merged["mcp_servers"]["docs"]["command"] == "docs-server"
    assert merged["model_providers"]["mine"]["name"] == "Mine"
    assert merged["model_providers"]["local_ai"]["wire_api"] == "responses"
    assert "http_headers" not in merged["model_providers"]["local_ai"]
    assert "# my codex config" in merged_text
    # idempotent: merging again changes nothing
    assert merge_codex_toml(merged_text, ours) == merged_text


def test_merge_codex_rejects_invalid_toml(endpoint: Endpoint, token_ref: TokenRef) -> None:
    ours = get_adapter("codex").render(endpoint, MODEL, token_ref)[0].content
    with pytest.raises(MergeError):
        merge_codex_toml("model = = 1", ours)


def test_unified_diff() -> None:
    assert "+b" in unified_diff("a\n", "b\n", "f")
    assert "/dev/null" in unified_diff(None, "b\n", "f")
