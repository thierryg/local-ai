"""Model store layout and ``models.lock`` (Repository pattern, decision D-09).

Layout::

    /var/lib/local-ai/models/<org>/<repo>/<sha>/<path>         installed files (read-only use)
    /var/lib/local-ai/models/.incomplete/<org>/<repo>/<sha>/<path>.part   resumable downloads
    /var/lib/local-ai/models/.trash/<op-id>/                    removal staging (rollback)
    /var/lib/local-ai/models.lock                               JSON lock file

``.part`` files live on the same filesystem as the store, so the final ``rename()`` is atomic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction

LOCK_VERSION = 1


class LockedFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class LockEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source: Literal["hf", "ollama", "local"]
    repo: str
    """HF repo id, Ollama ``name:tag``, or ``local/<name>`` (``models import``)."""
    sha: str
    """HF commit SHA, Ollama manifest digest, or the content digest of a local import."""
    files: list[LockedFile] = Field(default_factory=list)
    license: str | None = None
    license_class: str | None = None
    license_accepted_at: str | None = None
    quantization: str | None = None
    installed_at: str
    active: bool = True
    store_path: str | None = None
    base_model: str | None = None
    """Local imports: the model it was fine-tuned from (informational)."""


class ModelLock:
    """``models.lock``: what is installed, pinned to exact revisions and file hashes."""

    def __init__(self, path: Path, entries: list[LockEntry] | None = None) -> None:
        self.path = path
        self.entries: list[LockEntry] = entries or []

    @classmethod
    def load(cls, paths: Paths) -> ModelLock:
        path = paths.models_lock
        if not path.exists():
            return cls(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("version") != LOCK_VERSION:
                raise ConfigError(f"{path}: unsupported lock version {data.get('version')}")
            entries = [LockEntry.model_validate(e) for e in data.get("models", [])]
        except (OSError, ValueError, AttributeError, ValidationError) as exc:
            raise ConfigError(
                f"cannot read {path}: {exc}",
                hint="restore it from /var/backups/local-ai/<op-id>/ or re-install the models",
            ) from exc
        return cls(path, entries)

    def find(self, model_id: str, sha: str | None = None) -> list[LockEntry]:
        return [
            e
            for e in self.entries
            if model_id in (e.id, e.repo) and (sha is None or e.sha.startswith(sha))
        ]

    def active(self, model_id: str) -> LockEntry | None:
        matches = self.find(model_id)
        return next((e for e in matches if e.active), matches[0] if matches else None)

    def upsert(self, entry: LockEntry) -> None:
        self.entries = [e for e in self.entries if not (e.id == entry.id and e.sha == entry.sha)]
        if entry.active:
            for other in self.entries:
                if other.id == entry.id:
                    other.active = False
        self.entries.append(entry)

    def remove(self, model_id: str, sha: str) -> None:
        self.entries = [e for e in self.entries if not (e.id == model_id and e.sha == sha)]
        remaining = self.find(model_id)
        if remaining and not any(e.active for e in remaining):
            remaining[-1].active = True

    def to_bytes(self) -> bytes:
        data = {
            "version": LOCK_VERSION,
            "models": [
                _entry_json(e) for e in sorted(self.entries, key=lambda e: (e.id, e.installed_at))
            ],
        }
        return json.dumps(data, indent=2, sort_keys=True).encode() + b"\n"

    def save(self, tx: Transaction) -> bool:
        return tx.write_file(self.path, self.to_bytes(), mode=0o644)


def _entry_json(entry: LockEntry) -> dict[str, object]:
    data = entry.model_dump(mode="json")
    if data.get("base_model") is None:
        data.pop("base_model", None)  # lock files written before the field stay identical
    return data


def store_dir(paths: Paths, repo: str, sha: str) -> Path:
    org, name = repo.split("/", 1)
    return paths.models / org / name / sha


def part_path(paths: Paths, repo: str, sha: str, rel: str) -> Path:
    org, name = repo.split("/", 1)
    return paths.models / ".incomplete" / org / name / sha / f"{rel}.part"


def trash_dir(paths: Paths, op_id: str) -> Path:
    return paths.models / ".trash" / op_id
