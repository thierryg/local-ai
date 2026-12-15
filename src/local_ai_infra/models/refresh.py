"""Refresh the catalog from the Internet (decision D-08, docs/research/models.md §1.5).

For every entry:

* Hugging Face: ``GET /api/models/<repo>?expand[]=...`` (sha, dates, gated, cardData,
  safetensors/gguf totals, pipeline_tag, tags), then ``GET /api/models/<repo>/tree/<sha>
  ?recursive=true`` (sizes + ``lfs.oid`` SHA-256), then ``config.json`` at the pinned SHA
  (attention geometry for the estimator, ``auto_map`` detection).
* Ollama: ``GET https://registry.ollama.ai/v2/library/<name>/manifests/<tag>`` (Docker
  manifest v2) for the manifest digest and layer sizes. There is no Ollama library API
  (models.md §1.2): names come from the curated catalog only.

Refreshed facts are labeled ``official-api`` with a new ``retrieved_at``. Values the seed
took from a model card (``official-card``, e.g. advertised context or MoE parameter
counts) are kept because API values can mislead (models.md §1.1, §3.8). A failure on one
entry never fails the others: the previous facts are kept and the failure is reported.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import ValidationError

from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import LocalAIError, NetworkError
from local_ai_infra.models.catalog import Catalog
from local_ai_infra.models.estimator import quant_from_filename
from local_ai_infra.models.http import HttpClient, raise_for_status
from local_ai_infra.models.licenses import resolve_license_url
from local_ai_infra.models.policy import config_has_auto_map
from local_ai_infra.models.schema import (
    HF_REPO_RE,
    OCI_DIGEST_RE,
    SHA_RE,
    Architecture,
    CatalogEntry,
    OllamaLayer,
    OllamaManifest,
    RepoFile,
    Source,
    utc_now,
)

# Verified 2026-12-15 (models.md §1.1 "Selective fields", §1.5 step 2)
HF_EXPAND: tuple[str, ...] = (
    "sha",
    "createdAt",
    "lastModified",
    "gated",
    "cardData",
    "safetensors",
    "gguf",
    "pipeline_tag",
    "tags",
    "config",
    "baseModels",
)
# Verified 2026-12-15 (models.md §1.2)
OLLAMA_REGISTRY = "https://registry.ollama.ai"
OLLAMA_MANIFEST_ACCEPT = "application/vnd.docker.distribution.manifest.v2+json"
MAX_TREE_PAGES = 50

PIPELINE_MODALITIES: Mapping[str, list[str]] = {
    "text-generation": ["text"],
    "text2text-generation": ["text"],
    "image-text-to-text": ["text", "image"],
    "video-text-to-text": ["text", "image", "video"],
    "automatic-speech-recognition": ["audio"],
    "text-to-speech": ["text"],
    "feature-extraction": ["text"],
    "sentence-similarity": ["text"],
    "text-ranking": ["text"],
    "text-classification": ["text"],
}
PIPELINE_CATEGORY: Mapping[str, str] = {
    "text-generation": "llm",
    "image-text-to-text": "vision",
    "video-text-to-text": "vision",
    "automatic-speech-recognition": "audio",
    "text-to-speech": "audio",
    "feature-extraction": "embedding",
    "sentence-similarity": "embedding",
    "text-ranking": "reranker",
    "text-to-image": "image",
}
_ARCH_KEYS = tuple(Architecture.model_fields)
_NESTED_CONFIGS = ("text_config", "llm_config", "language_config")


# -- API adapters ------------------------------------------------------------------------
class HubApi:
    """Hugging Face Hub REST endpoints used by the catalog."""

    def __init__(self, client: HttpClient, endpoint: str) -> None:
        self.client = client
        self.endpoint = endpoint.rstrip("/")

    def model_info(self, repo: str, revision: str | None = None) -> dict[str, Any]:
        url = f"{self.endpoint}/api/models/{repo}"
        if revision:
            url += f"/revision/{revision}"
        data = self.client.get_json(url, params={"expand[]": list(HF_EXPAND)})
        if not isinstance(data, dict):
            raise NetworkError(f"unexpected response for {repo}: not a JSON object")
        return data

    def tree(self, repo: str, sha: str) -> list[dict[str, Any]]:
        url: str | None = f"{self.endpoint}/api/models/{repo}/tree/{sha}"
        params: dict[str, str | list[str]] | None = {"recursive": "true"}
        items: list[dict[str, Any]] = []
        for _ in range(MAX_TREE_PAGES):
            if url is None:
                break
            response = self.client.request("GET", url, params=params)
            raise_for_status(response)
            page = response.json()
            if not isinstance(page, list):
                raise NetworkError(f"unexpected tree response for {repo}")
            items.extend(i for i in page if isinstance(i, dict))
            url = response.links.get("next", {}).get("url")
            params = None
        return items

    def config(self, repo: str, sha: str) -> dict[str, Any] | None:
        response = self.client.request("GET", f"{self.endpoint}/{repo}/resolve/{sha}/config.json")
        if response.status_code == 404:
            return None
        raise_for_status(response)
        try:
            data = response.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def search(
        self, query: str, *, limit: int = 20, gguf_only: bool = True
    ) -> list[dict[str, Any]]:
        params: dict[str, str | list[str]] = {
            "search": query,
            "sort": "downloads",
            "direction": "-1",
            "limit": str(limit),
        }
        if gguf_only:
            params["filter"] = "gguf"
        data = self.client.get_json(f"{self.endpoint}/api/models", params=params)
        if not isinstance(data, list):
            raise NetworkError("unexpected search response: not a JSON list")
        return [d for d in data if isinstance(d, dict)]


class OllamaRegistry:
    """Read-only access to Ollama registry manifests (Docker distribution v2)."""

    def __init__(self, client: HttpClient, base: str = OLLAMA_REGISTRY) -> None:
        self.client = client
        self.base = base.rstrip("/")

    def manifest(self, reference: str) -> OllamaManifest:
        name, _, tag = reference.partition(":")
        path = name if "/" in name else f"library/{name}"
        url = f"{self.base}/v2/{path}/manifests/{tag}"
        response = self.client.request("GET", url, headers={"Accept": OLLAMA_MANIFEST_ACCEPT})
        raise_for_status(response)
        digest = response.headers.get("Docker-Content-Digest") or (
            "sha256:" + hashlib.sha256(response.content).hexdigest()
        )
        if not OCI_DIGEST_RE.match(digest):
            raise NetworkError(f"invalid manifest digest from registry for {reference}")
        try:
            data = response.json()
            layers = [
                OllamaLayer(
                    media_type=layer["mediaType"], digest=layer["digest"], size=layer["size"]
                )
                for layer in data.get("layers", [])
            ]
        except (ValueError, KeyError, TypeError, AttributeError, ValidationError) as exc:
            raise NetworkError(f"malformed Ollama manifest for {reference}: {exc}") from exc
        return OllamaManifest(digest=digest, layers=layers)


# -- conversion ---------------------------------------------------------------------------
def parse_architecture(config: Mapping[str, Any]) -> Architecture:
    """Extract attention/MoE geometry, descending into nested text configs."""
    source: Mapping[str, Any] = config
    if "num_hidden_layers" not in config:
        for key in _NESTED_CONFIGS:
            nested = config.get(key)
            if isinstance(nested, dict) and "num_hidden_layers" in nested:
                source = nested
                break
    values: dict[str, Any] = {}
    for key in _ARCH_KEYS:
        if key == "has_auto_map":
            continue
        value = source.get(key, config.get(key))
        if key == "num_experts" and value is None:
            value = source.get("n_routed_experts") or source.get("num_local_experts")
        if value is None:
            continue
        if key == "layer_types":
            if isinstance(value, list) and all(isinstance(v, str) for v in value):
                values[key] = value
        elif key in ("model_type", "hybrid_override_pattern"):
            if isinstance(value, str):
                values[key] = value
        elif isinstance(value, int) and not isinstance(value, bool):
            values[key] = value
    values["has_auto_map"] = config_has_auto_map(dict(config))
    return Architecture(**values)


def files_from_tree(items: Iterable[Mapping[str, Any]]) -> list[RepoFile]:
    files: list[RepoFile] = []
    for item in items:
        if item.get("type", "file") != "file":
            continue
        lfs = item.get("lfs") if isinstance(item.get("lfs"), dict) else None
        sha256 = lfs.get("oid") if lfs else None
        size = (lfs.get("size") if lfs else None) or item.get("size") or 0
        try:
            files.append(
                RepoFile(
                    path=str(item["path"]), size=int(size), sha256=sha256, blob_oid=item.get("oid")
                )
            )
        except (KeyError, ValueError, ValidationError):
            continue  # unsafe or malformed path: never downloadable
    return files


def formats_from_files(files: Iterable[RepoFile]) -> list[str]:
    found: list[str] = []
    for f in files:
        name = f.path.lower()
        fmt = None
        if name.endswith(".gguf"):
            fmt = "gguf"
        elif name.endswith(".safetensors"):
            fmt = "safetensors"
        elif name.endswith(".onnx"):
            fmt = "onnx"
        elif name.endswith((".bin", ".pt", ".pth", ".ckpt", ".pkl")):
            fmt = "pickle"
        if fmt and fmt not in found:
            found.append(fmt)
    return found


def runtimes_for(formats: Iterable[str], has_ollama: bool) -> list[str] | None:
    runtimes: list[str] = []
    fmts = set(formats)
    if "gguf" in fmts:
        runtimes.append("llama.cpp")
    if "safetensors" in fmts:
        runtimes.append("vllm")
    if has_ollama or "gguf" in fmts:
        runtimes.append("ollama")
    return runtimes or None


def _gguf_quants(files: Iterable[RepoFile]) -> list[str]:
    found: list[str] = []
    for f in files:
        if f.path.endswith(".gguf") and "mmproj" not in f.path.lower():
            q = quant_from_filename(f.path)
            if q and q not in found:
                found.append(q)
    return found


def _dtype_label(dtype: str) -> str:
    upper = dtype.upper()
    return "FP8" if upper.startswith(("F8", "FP8")) else upper


def _iso(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value.replace(".000Z", "Z")
    return None


class _EntryUpdate:
    """Accumulates API facts for one entry; card-sourced values are never overwritten."""

    def __init__(self, entry: CatalogEntry) -> None:
        self.entry = entry
        self.data = entry.model_dump()
        self.prov: dict[str, str] = dict(entry.provenance)
        self.notes = [n for n in entry.notes if not n.startswith("refresh:")]

    def set(
        self, name: str, value: Any, label: str = "official-api", *, force: bool = False
    ) -> None:
        if value is None and not force:
            return
        current = self.data.get(name)
        if not force and self.prov.get(name) == "official-card" and current is not None:
            if value != current:
                self.notes.append(f"refresh: API {name}={value} differs from card value {current}")
            return
        self.data[name] = value
        self.prov[name] = label

    def revision(self, info: Mapping[str, Any]) -> None:
        sha = info.get("sha")
        if not isinstance(sha, str) or not SHA_RE.match(sha):
            raise NetworkError(f"{self.entry.source.hf_repo}: API returned no valid commit sha")
        self.set("sha", sha)
        history = [h for h in self.entry.sha_history if h != sha] + [sha]
        self.data["sha_history"] = history[-20:]
        self.set("created_at", _iso(info.get("createdAt")))
        self.set("last_modified", _iso(info.get("lastModified")))
        if info.get("gated") in (False, "auto", "manual"):
            self.set("gated", info["gated"])
        if info.get("_id"):
            self.data["source"] = Source(
                hf_repo=self.entry.source.hf_repo,
                hf_object_id=str(info["_id"]),
                ollama=self.entry.source.ollama,
            ).model_dump()

    def license(self, info: Mapping[str, Any], endpoint: str) -> None:
        card_raw = info.get("cardData")
        card: dict[str, Any] = card_raw if isinstance(card_raw, dict) else {}
        tags = [t for t in info.get("tags", []) if isinstance(t, str)]
        self.data["tags"] = tags
        tag = card.get("license") or next(
            (t.split(":", 1)[1] for t in tags if t.startswith("license:")), None
        )
        if isinstance(tag, list):
            tag = tag[0] if tag else None
        # License fields are always overwritten: a vanished value must not hide a change.
        self.set("license", tag if isinstance(tag, str) else None, force=True)
        name = card.get("license_name")
        self.set("license_name", name if isinstance(name, str) else None, force=True)
        link = card.get("license_link")
        repo = self.entry.source.hf_repo
        url = resolve_license_url(repo, link if isinstance(link, str) else None, endpoint)
        self.set("license_url", url)

    def counts(self, info: Mapping[str, Any]) -> dict[str, Any] | None:
        pipeline = info.get("pipeline_tag")
        if isinstance(pipeline, str) and pipeline in PIPELINE_MODALITIES:
            self.set("modalities", PIPELINE_MODALITIES[pipeline])
        if not self.entry.curated and self.entry.category == "other" and isinstance(pipeline, str):
            self.data["category"] = category_from_pipeline(pipeline)
        gguf_raw, st_raw = info.get("gguf"), info.get("safetensors")
        gguf: dict[str, Any] | None = gguf_raw if isinstance(gguf_raw, dict) else None
        safetensors: dict[str, Any] | None = st_raw if isinstance(st_raw, dict) else None
        if gguf and isinstance(gguf.get("total"), int):
            self.set("parameters", gguf["total"])
        elif safetensors and isinstance(safetensors.get("total"), int):
            self.set("parameters", safetensors["total"])
        if gguf and isinstance(gguf.get("context_length"), int):
            self.set("context_length", gguf["context_length"])
        return safetensors

    def files(self, tree: list[dict[str, Any]], safetensors: dict[str, Any] | None) -> None:
        files = files_from_tree(tree)
        if not files:
            return
        self.set("files", [f.model_dump() for f in files])
        formats = formats_from_files(files)
        if formats:
            self.set("formats", formats)
            has_ollama = self.entry.source.ollama is not None
            self.set("runtimes", runtimes_for(formats, has_ollama), "estimated")
        weights = sum(f.size for f in files if f.path.endswith((".gguf", ".safetensors")))
        self.set("repo_weights_bytes", weights or None)
        quants = _gguf_quants(files)
        if not quants and safetensors and isinstance(safetensors.get("parameters"), dict):
            quants = list(dict.fromkeys(_dtype_label(k) for k in safetensors["parameters"]))
        if quants:
            self.set("quantizations", quants)

    def config(self, config: Mapping[str, Any] | None, *, has_gguf_context: bool) -> None:
        if config is None:
            return
        arch = parse_architecture(config)
        self.set("architecture", arch.model_dump())
        if arch.max_position_embeddings and not has_gguf_context:
            self.set("context_length", arch.max_position_embeddings)

    def base_config(self, base: str, sha: str, config: Mapping[str, Any]) -> None:
        """Geometry of the base model (GGUF conversions ship no config.json): estimated.

        ``auto_map`` of the base is ignored: GGUF runtimes never execute repository code.
        """
        arch = parse_architecture(config).model_copy(update={"has_auto_map": False})
        self.set("architecture", arch.model_dump(), "estimated")
        self.notes.append(f"refresh: architecture taken from base model {base}@{sha[:12]}")

    def build(self, now: str) -> CatalogEntry:
        self.data["notes"] = self.notes
        self.data["provenance"] = self.prov
        self.data["retrieved_at"] = now
        return CatalogEntry.model_validate(self.data)


def apply_hf_info(
    entry: CatalogEntry,
    info: Mapping[str, Any],
    tree: list[dict[str, Any]],
    config: Mapping[str, Any] | None,
    *,
    endpoint: str,
    now: str,
    base: tuple[str, str, Mapping[str, Any]] | None = None,
) -> CatalogEntry:
    """Return ``entry`` updated with API facts (``official-api``).

    ``base`` = (repo, sha, config) of the base model, used when ``config`` is None.
    """
    update = _EntryUpdate(entry)
    update.revision(info)
    update.license(info, endpoint)
    safetensors = update.counts(info)
    update.files(tree, safetensors)
    gguf = info.get("gguf")
    update.config(config, has_gguf_context=isinstance(gguf, dict) and "context_length" in gguf)
    if config is None and base is not None:
        update.base_config(*base)
    return update.build(now)


def apply_ollama_manifest(entry: CatalogEntry, manifest: OllamaManifest, now: str) -> CatalogEntry:
    data = entry.model_dump()
    data["ollama_manifest"] = manifest.model_dump()
    data["provenance"] = {**entry.provenance, "ollama_manifest": "official-api"}
    if entry.source.hf_repo is None:
        data["retrieved_at"] = now
        if not entry.formats:
            data["formats"] = ["gguf"]
            data["provenance"]["formats"] = "official-api"
        layer = manifest.model_layer
        if layer is not None:
            data["repo_weights_bytes"] = layer.size
            data["provenance"]["repo_weights_bytes"] = "official-api"
    return CatalogEntry.model_validate(data)


# -- diff -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Change:
    entry_id: str
    kind: str  # "new-entry" | "new-revision" | "license" | "gated" | "size" | "ollama-digest"
    old: Any
    new: Any
    warning: bool = False

    def describe(self) -> str:
        old = "-" if self.old is None else self.old
        return f"{self.entry_id}: {self.kind}: {old} -> {self.new}"


SEED_SIZE_TOLERANCE = 0.01
"""Seed sizes are rounded to 10 MB (models.md §4): smaller differences are not changes."""


def diff_entries(old: CatalogEntry | None, new: CatalogEntry) -> list[Change]:
    """Operator-relevant differences. Values first learned from the API (unknown in the
    seed) are reported but only a change of a *known* license or gating is a warning."""
    if old is None:
        return [Change(new.id, "new-entry", None, new.display_source)]
    changes: list[Change] = []
    seed_only = old.sha is None
    if new.sha and old.sha != new.sha:
        same_as_seed = seed_only and old.seed_sha is not None and new.sha.startswith(old.seed_sha)
        if not same_as_seed:
            changes.append(Change(new.id, "new-revision", old.sha or old.seed_sha, new.sha))
    if (old.license, old.license_name) != (new.license, new.license_name):
        before = _lic(old.license, old.license_name)
        after = _lic(new.license, new.license_name)
        known = old.license is not None or old.license_name is not None
        changes.append(Change(new.id, "license", before, after, warning=known))
    if old.gated != new.gated:
        changes.append(Change(new.id, "gated", old.gated, new.gated, warning=old.gated is not None))
    if new.repo_weights_bytes and old.repo_weights_bytes != new.repo_weights_bytes:
        previous = old.repo_weights_bytes
        rounded = (
            seed_only
            and previous is not None
            and abs(previous - new.repo_weights_bytes) <= SEED_SIZE_TOLERANCE * previous
        )
        if not rounded:
            changes.append(Change(new.id, "size", previous, new.repo_weights_bytes))
    old_digest = old.ollama_manifest.digest if old.ollama_manifest else None
    new_digest = new.ollama_manifest.digest if new.ollama_manifest else None
    if new_digest and old_digest != new_digest:
        changes.append(Change(new.id, "ollama-digest", old_digest, new_digest))
    return changes


def _lic(tag: str | None, name: str | None) -> str:
    return f"{tag or 'none'}" + (f" ({name})" if name else "")


# -- refresher --------------------------------------------------------------------------------
@dataclass
class RefreshReport:
    catalog: Catalog
    refreshed: list[str] = field(default_factory=list)
    failures: dict[str, str] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)

    @property
    def all_failed(self) -> bool:
        return bool(self.failures) and not self.refreshed

    def to_json(self) -> dict[str, Any]:
        return {
            "refreshed": self.refreshed,
            "failures": self.failures,
            "changes": [
                {"id": c.entry_id, "kind": c.kind, "old": c.old, "new": c.new, "warning": c.warning}
                for c in self.changes
            ],
        }


class CatalogRefresher:
    """Fetch live metadata for catalog entries; tolerant of partial failures."""

    def __init__(
        self,
        console: Console,
        client: HttpClient,
        *,
        hf_endpoint: str,
        ollama_registry: str = OLLAMA_REGISTRY,
        clock: Any = utc_now,
    ) -> None:
        self.console = console
        self.hub = HubApi(client, hf_endpoint)
        self.ollama = OllamaRegistry(client, ollama_registry)
        self.endpoint = hf_endpoint
        self._clock = clock

    def refresh_entry(
        self,
        entry: CatalogEntry,
        *,
        revision: str | None = None,
        hf: bool = True,
        ollama: bool = True,
    ) -> CatalogEntry:
        """Fetch live facts for one entry (``hf``/``ollama`` select the sources queried)."""
        now = self._clock()
        updated = entry
        if hf and entry.source.hf_repo:
            repo = entry.source.hf_repo
            info = self.hub.model_info(repo, revision)
            sha = str(info.get("sha", ""))
            if not SHA_RE.match(sha):
                raise NetworkError(f"{repo}: API returned no valid commit sha")
            tree = self.hub.tree(repo, sha)
            config = None
            if any(i.get("path") == "config.json" for i in tree):
                try:
                    config = self.hub.config(repo, sha)
                except NetworkError as exc:
                    self.console.verbose(f"{repo}: config.json unavailable ({exc.message})")
            base = None if config is not None else self._base_config(repo, info)
            updated = apply_hf_info(
                updated, info, tree, config, endpoint=self.endpoint, now=now, base=base
            )
        if ollama and entry.source.ollama:
            manifest = self.ollama.manifest(entry.source.ollama)
            updated = apply_ollama_manifest(updated, manifest, now)
        return updated

    def _base_config(
        self, repo: str, info: Mapping[str, Any]
    ) -> tuple[str, str, dict[str, Any]] | None:
        """config.json of the single declared base model, pinned to its current SHA."""
        card = info.get("cardData")
        base = card.get("base_model") if isinstance(card, dict) else None
        if isinstance(base, list) and len(base) == 1:
            base = base[0]
        if not isinstance(base, str) or not HF_REPO_RE.match(base) or base == repo:
            return None
        try:
            base_sha = str(self.hub.model_info(base).get("sha", ""))
            if not SHA_RE.match(base_sha):
                return None
            config = self.hub.config(base, base_sha)
        except NetworkError as exc:
            self.console.verbose(f"{repo}: base model {base} config unavailable ({exc.message})")
            return None
        return (base, base_sha, config) if config is not None else None

    def refresh(self, catalog: Catalog, ids: Iterable[str] | None = None) -> RefreshReport:
        result = catalog.copy()
        report = RefreshReport(result)
        targets = [catalog.get(i) for i in ids] if ids else list(catalog)
        with self.console.progress() as bar:
            task = bar.add_task("refreshing catalog", total=len(targets))
            for entry in targets:
                bar.update(task, description=f"refreshing {entry.id}")
                try:
                    updated = self.refresh_entry(entry)
                except (LocalAIError, httpx.HTTPError, ValidationError, ValueError) as exc:
                    message = exc.message if isinstance(exc, LocalAIError) else str(exc)
                    report.failures[entry.id] = message
                    self.console.warn(f"refresh failed for {entry.id}: {message}")
                else:
                    report.refreshed.append(entry.id)
                    report.changes.extend(diff_entries(entry, updated))
                    result.put(updated)
                bar.advance(task)
        result.generated_at = self._clock()
        result.from_seed = False
        return report

    def search(
        self, query: str, *, limit: int = 20, gguf_only: bool = True, catalog: Catalog | None = None
    ) -> list[SearchResult]:
        rows = self.hub.search(query, limit=limit, gguf_only=gguf_only)
        curated_repos = {e.source.hf_repo for e in catalog or [] if e.curated}
        results = []
        for row in rows:
            repo = row.get("id") or row.get("modelId")
            if not isinstance(repo, str):
                continue
            tags = [t for t in row.get("tags", []) if isinstance(t, str)]
            license_tag = next((t.split(":", 1)[1] for t in tags if t.startswith("license:")), None)
            results.append(
                SearchResult(
                    repo=repo,
                    downloads=int(row.get("downloads") or 0),
                    likes=int(row.get("likes") or 0),
                    pipeline_tag=row.get("pipeline_tag")
                    if isinstance(row.get("pipeline_tag"), str)
                    else None,
                    created_at=_iso(row.get("createdAt")),
                    license=license_tag,
                    curated=repo in curated_repos,
                )
            )
        return results


@dataclass(frozen=True)
class SearchResult:
    repo: str
    downloads: int
    likes: int
    pipeline_tag: str | None
    created_at: str | None
    license: str | None
    curated: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "downloads": self.downloads,
            "likes": self.likes,
            "pipeline_tag": self.pipeline_tag,
            "created_at": self.created_at,
            "license": self.license,
            "curated": self.curated,
            "note": None if self.curated else "not curated",
        }


_SLUG_RE = re.compile(r"[^a-z0-9._-]+")


def adhoc_entry(repo: str, now: str | None = None) -> CatalogEntry:
    """Uncurated catalog entry for an arbitrary HF repo (``hf:<org>/<repo>``)."""
    slug = _SLUG_RE.sub("-", repo.lower().replace("/", "--")).strip("-")[:80]
    return CatalogEntry(
        id=slug,
        name=repo.split("/", 1)[1],
        organization=repo.split("/", 1)[0],
        category="other",
        source=Source(hf_repo=repo),
        curated=False,
        notes=["not curated: discovered outside the maintained catalog"],
        retrieved_at=now or utc_now(),
    )


def category_from_pipeline(pipeline: str | None) -> str:
    return PIPELINE_CATEGORY.get(pipeline or "", "other")


__all__ = [
    "CatalogRefresher",
    "Change",
    "HubApi",
    "OllamaRegistry",
    "RefreshReport",
    "SearchResult",
    "adhoc_entry",
    "apply_hf_info",
    "diff_entries",
    "parse_architecture",
    "quant_from_filename",
]
