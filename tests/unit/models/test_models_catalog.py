"""Seed catalog, data model validation, persistence and license classes."""

from __future__ import annotations

import json

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.models import load_catalog
from local_ai_infra.models.catalog import Catalog, catalog_path, license_info, load_seed
from local_ai_infra.models.licenses import (
    NEEDS_REVIEW,
    NON_COMMERCIAL,
    PERMISSIVE,
    RESTRICTED_THRESHOLD,
    classify_license,
    resolve_license_url,
)
from local_ai_infra.models.schema import FACT_FIELDS, PROVENANCE_LABELS, CatalogEntry

REQUIRED_CATEGORIES = {"llm", "reasoning", "code", "vision", "audio", "embedding", "reranker"}


def test_seed_is_representative_and_fully_labeled() -> None:
    entries = load_seed()
    assert 30 <= len(entries) <= 40
    assert {e.category for e in entries} >= REQUIRED_CATEGORIES
    for entry in entries:
        assert entry.retrieved_at == "2026-12-15T00:00:00Z"
        for name in FACT_FIELDS:
            label = entry.provenance[name]
            assert label in PROVENANCE_LABELS
            if getattr(entry, name) is None:
                assert label == "unverified", (entry.id, name)
        assert entry.sha is None  # seeds never pin: a refresh must resolve the full SHA
        if entry.seed_sha is not None:
            assert len(entry.seed_sha) == 12


def test_seed_copies_research_facts() -> None:
    by_id = {e.id: e for e in load_seed()}
    llama = by_id["llama-3.1-8b-instruct"]
    assert llama.parameters == 8_030_000_000
    assert llama.provenance["context_length"] == "official-card"
    assert llama.gated == "manual"
    assert by_id["gpt-oss-20b"].active_parameters == 3_600_000_000
    assert by_id["qwen3-8b-gguf"].source.ollama == "qwen3:8b"
    assert by_id["qwen3-8b-gguf"].license is None  # unknown in the research: not invented


def test_fact_without_provenance_is_rejected() -> None:
    with pytest.raises(ValueError, match="no provenance"):
        CatalogEntry.model_validate(
            {
                "id": "x",
                "name": "x",
                "organization": "o",
                "category": "llm",
                "source": {"hf_repo": "o/x"},
                "parameters": 1,
                "retrieved_at": "2026-12-15T00:00:00Z",
            }
        )


def test_unsafe_repo_paths_and_sources_are_rejected() -> None:
    base = {
        "id": "x",
        "name": "x",
        "organization": "o",
        "category": "llm",
        "retrieved_at": "2026-12-15T00:00:00Z",
    }
    with pytest.raises(ValueError, match="invalid Hugging Face"):
        CatalogEntry.model_validate({**base, "source": {"hf_repo": "../etc"}})
    with pytest.raises(ValueError, match="hf_repo and/or"):
        CatalogEntry.model_validate({**base, "source": {}})
    with pytest.raises(ValueError, match="unsafe repository path"):
        CatalogEntry.model_validate(
            {
                **base,
                "source": {"hf_repo": "o/x"},
                "files": [{"path": "../../etc/passwd", "size": 1}],
                "provenance": {"files": "official-api"},
            }
        )


def test_load_catalog_falls_back_to_seed(app_ctx: AppContext) -> None:
    catalog = load_catalog(app_ctx)
    assert catalog.from_seed
    assert "qwen3.5-9b" in catalog
    assert catalog.get("Qwen/Qwen3.5-9B").id == "qwen3.5-9b"  # lookup by source reference
    with pytest.raises(UsageError):
        catalog.get("does-not-exist")


def test_catalog_round_trip_through_transaction(app_ctx: AppContext) -> None:
    catalog = load_catalog(app_ctx)
    entry = catalog.get("phi-4-mini-instruct")
    catalog.put(entry.model_copy(update={"notes": ["edited"]}))
    with app_ctx.transaction("t") as tx:
        catalog.save(tx, catalog_path(app_ctx.paths))
    db = catalog_path(app_ctx.paths)
    assert db.stat().st_mode & 0o777 == 0o640
    reloaded = load_catalog(app_ctx)
    assert not reloaded.from_seed
    assert reloaded.get("phi-4-mini-instruct").notes == ["edited"]
    assert len(reloaded) == len(catalog)


def test_catalog_merges_new_seed_entries(app_ctx: AppContext) -> None:
    seed = load_seed()
    partial = Catalog(seed[:3])
    with app_ctx.transaction("t") as tx:
        partial.save(tx, catalog_path(app_ctx.paths))
    assert len(load_catalog(app_ctx)) == len(seed)


def test_corrupt_catalog_is_a_config_error(app_ctx: AppContext) -> None:
    db = catalog_path(app_ctx.paths)
    db.parent.mkdir(parents=True)
    db.write_text(json.dumps({"schema": 99}))
    with pytest.raises(ConfigError, match="schema"):
        load_catalog(app_ctx)


@pytest.mark.parametrize(
    ("tag", "name", "repo", "expected"),
    [
        ("apache-2.0", None, None, PERMISSIVE),
        ("llama3.1", None, None, RESTRICTED_THRESHOLD),
        ("other", "llama4", None, RESTRICTED_THRESHOLD),
        ("other", None, None, NEEDS_REVIEW),
        (None, None, None, NEEDS_REVIEW),
        ("cc-by-nc-4.0", None, None, NON_COMMERCIAL),
        ("other", "mnpl", None, NON_COMMERCIAL),
        ("other", None, "mistralai/Devstral-2-123B-Instruct-2512", RESTRICTED_THRESHOLD),
        ("mit", None, "deepseek-ai/DeepSeek-R1-Distill-Llama-8B", RESTRICTED_THRESHOLD),
    ],
)
def test_license_classes(
    tag: str | None, name: str | None, repo: str | None, expected: str
) -> None:
    assert classify_license(tag, name, repo=repo).license_class == expected


def test_license_flags_and_acceptance() -> None:
    info = classify_license("apache-2.0", gated="auto", has_base_model=True)
    assert "gated" in info.flags
    assert "inherits_base_model" in info.flags
    assert not info.needs_acceptance
    assert classify_license("agpl-3.0").needs_acceptance  # network copyleft


def test_license_url_resolution() -> None:
    assert resolve_license_url("o/r", "LICENSE", "https://huggingface.co/") == (
        "https://huggingface.co/o/r/blob/main/LICENSE"
    )
    assert resolve_license_url("o/r", "https://x.test/l", "https://h") == "https://x.test/l"
    assert resolve_license_url("o/r", None, "https://h") is None


def test_seed_license_classes() -> None:
    by_id = {e.id: e for e in load_seed()}
    assert license_info(by_id["jina-reranker-v3"]).license_class == NON_COMMERCIAL
    assert license_info(by_id["qwen3.5-9b"]).license_class == PERMISSIVE
