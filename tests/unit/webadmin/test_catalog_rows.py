"""Catalog rows of the Models page built from the real ``Catalog`` (not demo dictionaries)."""

from __future__ import annotations

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.models import load_catalog
from local_ai_infra.webadmin import services
from local_ai_infra.webadmin.services import ModelsAdapter


@pytest.fixture
def adapter(app_ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> ModelsAdapter:
    # 32 GiB RAM, no GPU: deterministic fit verdicts.
    monkeypatch.setattr(services, "host_capacity", lambda ctx: (0, 32 * 1024**3))
    return ModelsAdapter(app_ctx)


def test_every_seed_entry_is_listed(adapter: ModelsAdapter, app_ctx: AppContext) -> None:
    """A real host listed no entry: the Catalog object was turned into its str()."""
    rows = adapter.catalog()
    assert len(rows) == len(load_catalog(app_ctx)) > 30
    by_id = {r["id"]: r for r in rows}
    qwen = next(r for r in rows if r["organization"] == "Qwen (Alibaba)")
    assert qwen["country"] == "CN"
    assert qwen["country_name"] == "China"
    assert all(r["name"] for r in rows)
    assert any(r["fit"]["verdict"] in ("fits", "partial", "does-not-fit") for r in by_id.values())


def test_search_by_name_and_organization(adapter: ModelsAdapter) -> None:
    mistral = adapter.catalog("mistral ai")
    assert mistral
    assert {r["country"] for r in mistral} == {"FR"}
    assert adapter.catalog("no-such-model-xyz") == []
