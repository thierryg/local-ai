"""Model catalog: seed data plus the local catalog database (Repository pattern).

* ``config/catalog/seed.yaml`` holds **bootstrap data only** (docs/research/models.md §4):
  every value carries its provenance label and the research retrieval time. It is never
  authoritative; ``local-ai models refresh`` replaces the facts with API values.
* The local database is ``/var/lib/local-ai/catalog/catalog.json``, written through a
  transaction (atomic, backed up, journaled). Seed entries missing from it (for example
  after an upgrade that adds entries) are merged in on load.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.models.licenses import LicenseInfo, classify_license
from local_ai_infra.models.schema import CatalogEntry, utc_now

CATALOG_SCHEMA = 1


def seed_path() -> Path:
    """Location of the packaged seed catalog (source tree or installed wheel)."""
    source = Path(__file__).resolve().parents[3] / "config" / "catalog" / "seed.yaml"
    if source.exists():
        return source
    return Path(
        str(resources.files("local_ai_infra") / "_data" / "config" / "catalog" / "seed.yaml")
    )


def catalog_path(paths: Paths) -> Path:
    return paths.state / "catalog" / "catalog.json"


def _parse_entries(raw: Iterable[Any], origin: str) -> list[CatalogEntry]:
    entries: list[CatalogEntry] = []
    seen: set[str] = set()
    problems: list[str] = []
    for index, item in enumerate(raw):
        try:
            entry = CatalogEntry.model_validate(item)
        except ValidationError as exc:
            ident = item.get("id", f"#{index}") if isinstance(item, dict) else f"#{index}"
            details = "; ".join(
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
            )
            problems.append(f"{ident}: {details}")
            continue
        if entry.id in seen:
            problems.append(f"{entry.id}: duplicate id")
        seen.add(entry.id)
        entries.append(entry)
    if problems:
        raise ConfigError(f"{origin}: invalid catalog entries: " + " | ".join(problems))
    return entries


def load_seed(path: Path | None = None) -> list[CatalogEntry]:
    path = path or seed_path()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read seed catalog {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ConfigError(f"{path}: expected a mapping with an 'entries' list")
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ConfigError(f"{path}: 'defaults' must be a mapping")
    merged: list[Any] = []
    for item in data["entries"]:
        if not isinstance(item, dict):
            merged.append(item)
            continue
        entry = {**{k: v for k, v in defaults.items() if k != "provenance"}, **item}
        entry["provenance"] = {**defaults.get("provenance", {}), **item.get("provenance", {})}
        merged.append(entry)
    return _parse_entries(merged, str(path))


class Catalog:
    """In-memory catalog with lookup, filtering and persistence."""

    def __init__(
        self,
        entries: Iterable[CatalogEntry],
        *,
        generated_at: str | None = None,
        from_seed: bool = False,
    ) -> None:
        self._entries: dict[str, CatalogEntry] = {}
        for entry in entries:
            self._entries[entry.id] = entry
        self.generated_at = generated_at
        self.from_seed = from_seed

    # -- queries -----------------------------------------------------------------------
    def __iter__(self) -> Iterator[CatalogEntry]:
        return iter(sorted(self._entries.values(), key=lambda e: (e.category, e.id)))

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, entry_id: object) -> bool:
        return entry_id in self._entries

    def ids(self) -> list[str]:
        return sorted(self._entries)

    def get(self, entry_id: str) -> CatalogEntry:
        entry = self._entries.get(entry_id)
        if entry is not None:
            return entry
        for candidate in self._entries.values():  # also accept the source reference
            if entry_id in (candidate.source.hf_repo, candidate.source.ollama):
                return candidate
        raise UsageError(
            f"unknown model id: {entry_id}",
            hint="list ids with 'local-ai models list', or discover with 'local-ai models search'",
        )

    def find(self, entry_id: str) -> CatalogEntry | None:
        try:
            return self.get(entry_id)
        except UsageError:
            return None

    def filter(
        self, *, category: str | None = None, curated: bool | None = None
    ) -> list[CatalogEntry]:
        return [
            e
            for e in self
            if (category is None or e.category == category)
            and (curated is None or e.curated == curated)
        ]

    def put(self, entry: CatalogEntry) -> None:
        self._entries[entry.id] = entry

    def copy(self) -> Catalog:
        return Catalog(
            (e.model_copy(deep=True) for e in self._entries.values()),
            generated_at=self.generated_at,
            from_seed=self.from_seed,
        )

    # -- persistence -------------------------------------------------------------------
    def to_json(self) -> dict[str, Any]:
        return {
            "schema": CATALOG_SCHEMA,
            "generated_at": self.generated_at or utc_now(),
            "entries": [e.to_json() for e in self],
        }

    def save(self, tx: Transaction, path: Path) -> bool:
        """Write the catalog database through the transaction (atomic, backed up)."""
        tx.mkdir(path.parent, mode=0o750)
        data = json.dumps(self.to_json(), indent=2, sort_keys=True).encode() + b"\n"
        # inherit_owner: root:<service group> from the directory (the console reads it).
        return tx.write_file(path, data, mode=0o640, inherit_owner=True)


def load_catalog(paths: Paths, *, seed: Path | None = None) -> Catalog:
    """Load the local catalog database, falling back to (and completed by) the seed."""
    seed_entries = load_seed(seed)
    db = catalog_path(paths)
    if not db.exists():
        return Catalog(seed_entries, from_seed=True)
    try:
        data = json.loads(db.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(
            f"cannot read catalog database {db}: {exc}",
            hint="remove the file to fall back to the seed, then run 'local-ai models refresh'",
        ) from exc
    if not isinstance(data, dict) or data.get("schema") != CATALOG_SCHEMA:
        found = data.get("schema") if isinstance(data, dict) else "?"
        raise ConfigError(
            f"{db}: unsupported catalog schema {found}",
            hint="run 'local-ai models refresh' to rebuild it",
        )
    catalog = Catalog(
        _parse_entries(data.get("entries", []), str(db)), generated_at=data.get("generated_at")
    )
    for entry in seed_entries:
        if entry.id not in catalog:
            catalog.put(entry)
    return catalog


def license_info(entry: CatalogEntry) -> LicenseInfo:
    has_base = any(t.startswith("base_model:") for t in entry.tags)
    return classify_license(
        entry.license,
        entry.license_name,
        repo=entry.source.hf_repo,
        gated=entry.gated,
        has_base_model=has_base,
    )
