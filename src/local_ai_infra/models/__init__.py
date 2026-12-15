"""Model catalog, refresh, memory estimation and verified model store.

Public API used by the installer (names are stable)::

    from local_ai_infra.models import (
        Catalog, load_catalog, refresh_catalog, install_model, estimate_memory,
        select_models_interactively,
    )

See ``docs/models/catalog.md``.
"""

from __future__ import annotations

from local_ai_infra.core.context import AppContext
from local_ai_infra.models.catalog import Catalog
from local_ai_infra.models.catalog import load_catalog as _load_catalog
from local_ai_infra.models.estimator import Estimate, Fit, check_fit, estimate_memory
from local_ai_infra.models.refresh import CatalogRefresher, RefreshReport
from local_ai_infra.models.schema import CatalogEntry
from local_ai_infra.models.selection import select_models_interactively
from local_ai_infra.models.service import (
    install_model,
    refresh_catalog,
    remove_model,
    update_model,
    verify_models,
)
from local_ai_infra.settings.models import ModelSelection


def load_catalog(ctx: AppContext) -> Catalog:
    """Local catalog database (``/var/lib/local-ai/catalog/catalog.json``), or the seed."""
    return _load_catalog(ctx.paths)


__all__ = [
    "Catalog",
    "CatalogEntry",
    "CatalogRefresher",
    "Estimate",
    "Fit",
    "ModelSelection",
    "RefreshReport",
    "check_fit",
    "estimate_memory",
    "install_model",
    "load_catalog",
    "refresh_catalog",
    "remove_model",
    "select_models_interactively",
    "update_model",
    "verify_models",
]
