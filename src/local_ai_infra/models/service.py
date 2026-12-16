"""Model operations used by the CLI and the installer.

Every mutating operation starts an operation log, runs inside ``ctx.transaction(...)`` and
honors ``--dry-run``. Downloads are pinned to a commit SHA, policy-checked (D-09), checked
against the free-disk threshold *before* any byte is fetched, verified against the API
hashes and recorded in ``models.lock``.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    AbortedError,
    ExitCode,
    IntegrityError,
    PrecheckError,
    ResourceError,
    UsageError,
)
from local_ai_infra.core.transaction import Transaction, sha256_file
from local_ai_infra.models.catalog import Catalog, catalog_path, license_info, load_catalog
from local_ai_infra.models.download import Downloader
from local_ai_infra.models.estimator import (
    default_gguf_quant,
    gguf_quants,
    human_bytes,
    quant_from_filename,
)
from local_ai_infra.models.http import HttpClient, env, load_hf_token
from local_ai_infra.models.licenses import NEEDS_REVIEW
from local_ai_infra.models.policy import (
    Decision,
    classify_path,
    config_json_has_auto_map,
    is_excepted,
)
from local_ai_infra.models.refresh import CatalogRefresher, RefreshReport, SearchResult, adhoc_entry
from local_ai_infra.models.schema import HF_REPO_RE, CatalogEntry, RepoFile, utc_now
from local_ai_infra.models.store import (
    LockedFile,
    LockEntry,
    ModelLock,
    part_path,
    store_dir,
    trash_dir,
)

GIB = 1024**3
OLLAMA_PULL_TIMEOUT = 6 * 3600.0
_EXCLUDED_DIRS = ("original/", "metal/", "onnx/", "openvino/")


# -- client --------------------------------------------------------------------------------
def make_client(ctx: AppContext, environ: Mapping[str, str] | None = None) -> HttpClient:
    """HTTP client with the HF token (if any) bound to the configured HF endpoint only."""
    endpoint = ctx.settings.models.hf_endpoint
    token = load_hf_token(ctx.paths.etc, environ if environ is not None else env(), ctx.console)
    return HttpClient(ctx.console, token=token, token_host=httpx.URL(endpoint).host)


def _refresher(ctx: AppContext, client: HttpClient) -> CatalogRefresher:
    return CatalogRefresher(ctx.console, client, hf_endpoint=ctx.settings.models.hf_endpoint)


# -- catalog -------------------------------------------------------------------------------
def load(ctx: AppContext) -> Catalog:
    return load_catalog(ctx.paths)


def show_changes(ctx: AppContext, report: RefreshReport) -> None:
    console = ctx.console
    if not report.changes:
        console.ok("no change since the previous catalog")
        return
    rows = [(c.entry_id, c.kind, _short(c.old), _short(c.new)) for c in report.changes]
    console.table("Catalog changes", ("Model", "Change", "Before", "After"), rows)
    for change in report.changes:
        if change.warning:
            console.warn(
                f"{change.kind} changed for {change.entry_id}: {_short(change.old)} -> "
                f"{_short(change.new)} (review before installing or updating)"
            )


def _short(value: Any) -> str:
    if isinstance(value, str) and len(value) == 40:
        return value[:12]
    if isinstance(value, int) and not isinstance(value, bool):
        return human_bytes(value)
    return "-" if value is None else str(value)


def refresh_catalog(
    ctx: AppContext,
    *,
    ids: list[str] | None = None,
    client: HttpClient | None = None,
) -> RefreshReport:
    """Refresh catalog facts from the source APIs, show the diff and save (unless dry-run)."""
    catalog = load(ctx)
    owned = client is None
    client = client or make_client(ctx)
    try:
        report = _refresher(ctx, client).refresh(catalog, ids)
    finally:
        if owned:
            client.close()
    show_changes(ctx, report)
    if report.refreshed:
        if ctx.dry_run:
            ctx.console.dry(
                f"would write {catalog_path(ctx.paths)} ({len(report.refreshed)} refreshed)"
            )
        else:
            with ctx.transaction("models-refresh") as tx:
                report.catalog.save(tx, catalog_path(ctx.paths))
    return report


def refresh_exit_code(report: RefreshReport) -> ExitCode:
    if report.all_failed:
        return ExitCode.NETWORK
    if report.failures:
        return ExitCode.DEGRADED
    return ExitCode.OK


def search_models(
    ctx: AppContext,
    query: str,
    *,
    limit: int = 20,
    gguf_only: bool = True,
    client: HttpClient | None = None,
) -> list[SearchResult]:
    owned = client is None
    client = client or make_client(ctx)
    try:
        return _refresher(ctx, client).search(
            query, limit=limit, gguf_only=gguf_only, catalog=load(ctx)
        )
    finally:
        if owned:
            client.close()


def resolve_entry(catalog: Catalog, model_id: str) -> CatalogEntry:
    """Catalog id, source reference, or ``hf:<org>/<repo>`` (uncurated)."""
    if model_id.startswith("hf:"):
        repo = model_id[3:]
        if not HF_REPO_RE.match(repo):
            raise UsageError(f"invalid Hugging Face repo id: {repo}")
        existing = catalog.find(repo)
        return existing or adhoc_entry(repo)
    return catalog.get(model_id)


# -- file selection & policy -------------------------------------------------------------
@dataclass
class InstallPlan:
    entry: CatalogEntry
    files: list[RepoFile]
    quantization: str | None
    skipped: list[str] = field(default_factory=list)
    allow_pickle: bool = False

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)


def _support_files(files: list[RepoFile]) -> list[RepoFile]:
    return [
        f
        for f in files
        if not f.path.endswith((".gguf", ".safetensors"))
        and not f.path.startswith(_EXCLUDED_DIRS)
        and classify_path(f.path) == Decision.ALLOW
    ]


def select_files(
    entry: CatalogEntry, *, pattern: str | None = None, quant: str | None = None
) -> tuple[list[RepoFile], str | None]:
    files = entry.files or []
    if not files:
        raise PrecheckError(f"{entry.id}: file list unknown", hint="run 'local-ai models refresh'")
    support = _support_files(files)
    if pattern:
        chosen = [
            f
            for f in files
            if fnmatch.fnmatchcase(f.path, pattern)
            or fnmatch.fnmatchcase(PurePosixPath(f.path).name, pattern)
        ]
        if not chosen:
            raise UsageError(f"no file of {entry.id} matches {pattern!r}")
        q = quant_from_filename(chosen[0].path) if chosen[0].path.endswith(".gguf") else None
        return _unique(chosen + support), q
    ggufs = [f for f in files if f.path.endswith(".gguf") and "mmproj" not in f.path.lower()]
    if ggufs:
        q = (quant or default_gguf_quant(entry) or "").upper()
        chosen = [f for f in ggufs if quant_from_filename(f.path) == q]
        if not chosen:
            raise UsageError(
                f"no GGUF file of {entry.id} for quantization {q or '?'}",
                hint="available: " + (", ".join(gguf_quants(entry)) or "none") + " (or use --file)",
            )
        non_weight = [f for f in support if not f.path.endswith(".json") or "/" not in f.path]
        return _unique(chosen + non_weight), q
    if quant:
        raise UsageError("--quant selects GGUF files; this repository has none (use --file)")
    tensors = [f for f in files if f.path.endswith(".safetensors") and "/" not in f.path]
    shards = [f for f in tensors if not PurePosixPath(f.path).name.startswith("consolidated")]
    weights = shards or tensors
    if not weights:
        weights = [
            f for f in files if classify_path(f.path) == Decision.PICKLE and "/" not in f.path
        ]
    if not weights:
        raise PrecheckError(f"{entry.id}: no supported weight file found in the repository")
    return _unique(weights + support), None


def _unique(files: list[RepoFile]) -> list[RepoFile]:
    seen: dict[str, RepoFile] = {}
    for f in files:
        seen.setdefault(f.path, f)
    return list(seen.values())


def plan_install(
    ctx: AppContext, entry: CatalogEntry, *, pattern: str | None, quant: str | None
) -> InstallPlan:
    repo, sha = entry.source.hf_repo, entry.sha
    if repo is None or sha is None:
        raise PrecheckError(f"{entry.id}: not resolved to a pinned Hugging Face commit")
    security = ctx.settings.security
    chosen, q = select_files(entry, pattern=pattern, quant=quant)
    plan = InstallPlan(entry, [], q)
    remote_ok = is_excepted(security.allow_remote_code, repo, sha)
    if entry.architecture and entry.architecture.has_auto_map and not remote_ok:
        raise PrecheckError(
            f"{repo}@{sha[:12]} requires trust_remote_code (config.json auto_map): refused",
            hint=f"review the code, then add '{repo}@{sha}' to security.allow_remote_code",
        )
    for f in chosen:
        decision = classify_path(f.path)
        if decision == Decision.REMOTE_CODE and not remote_ok:
            raise PrecheckError(
                f"refused {f.path}: executable code is not downloaded",
                hint=f"review it, then add '{repo}@{sha}' to security.allow_remote_code",
            )
        if decision == Decision.PICKLE:
            if not is_excepted(security.allow_pickle, repo, sha):
                raise PrecheckError(
                    f"refused {f.path}: pickle-bearing format (arbitrary code execution risk)",
                    hint=f"prefer a safetensors/GGUF repository; an exception needs "
                    f"security.allow_pickle: ['{repo}@{sha}']",
                )
            plan.allow_pickle = True
        if decision == Decision.SKIP:
            plan.skipped.append(f.path)
            continue
        if f.sha256 is None and f.blob_oid is None:
            raise PrecheckError(f"{f.path}: no reference hash from the API: refusing to download")
        plan.files.append(f)
    return plan


def _free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def check_disk(ctx: AppContext, plan: InstallPlan, repo: str, sha: str) -> int:
    """Raise ResourceError when the download would leave less than min_free_disk_gib."""
    target = store_dir(ctx.paths, repo, sha)
    need = 0
    for f in plan.files:
        final = target / f.path
        if final.exists() and final.stat().st_size == f.size:
            continue
        part = part_path(ctx.paths, repo, sha, f.path)
        need += f.size - (part.stat().st_size if part.exists() else 0)
    free = _free_bytes(ctx.paths.models)
    reserve = int(ctx.settings.models.min_free_disk_gib * GIB)
    if free - need < reserve:
        raise ResourceError(
            f"not enough disk space: {human_bytes(need)} to download, {human_bytes(free)} free, "
            f"{human_bytes(reserve)} must stay free (models.min_free_disk_gib)",
            hint=f"free space under {ctx.paths.models} or lower models.min_free_disk_gib",
        )
    return need


# -- install -------------------------------------------------------------------------------
def _confirm_license(ctx: AppContext, entry: CatalogEntry) -> str | None:
    info = license_info(entry)
    label = entry.license or "none"
    if entry.license_name:
        label += f" ({entry.license_name})"
    ctx.console.info(
        f"license: {label} -> class {info.license_class}"
        + (f" [{', '.join(info.flags)}]" if info.flags else "")
    )
    if entry.license_url:
        ctx.console.info(f"license text: {entry.license_url}")
    if not info.needs_acceptance:
        return None
    if info.license_class == NEEDS_REVIEW and not ctx.interactive and not ctx.dry_run:
        raise AbortedError(
            f"license of {entry.id} is not recognized ({info.reason}): never installed unattended",
            hint="read the LICENSE file, then re-run interactively",
        )
    ctx.confirm(
        f"{entry.id} is under a {info.license_class} license ({label}). Accept its terms?",
        critical=True,
    )
    return utc_now()


def install_model(
    ctx: AppContext,
    model_id: str,
    *,
    catalog: Catalog | None = None,
    file_pattern: str | None = None,
    quantization: str | None = None,
    revision: str | None = None,
    activate: bool = True,
    source: str | None = None,
    client: HttpClient | None = None,
) -> LockEntry | None:
    """Install one model (HF download or ``ollama pull``). Returns the lock entry.

    ``source`` is ``"hf"`` or ``"ollama"``; by default the HF source is used when present.
    Returns ``None`` in dry-run mode (the plan is printed instead).
    """
    catalog = catalog or load(ctx)
    entry = resolve_entry(catalog, model_id)
    use_ollama = source == "ollama" or (source is None and entry.source.hf_repo is None)
    if source == "ollama" and entry.source.ollama is None:
        raise UsageError(f"{entry.id} has no Ollama source")
    if source == "hf" and entry.source.hf_repo is None:
        raise UsageError(f"{entry.id} has no Hugging Face source")
    ctx.start_operation_log("models-install")
    if not entry.curated:
        ctx.console.warn(f"{entry.source.hf_repo} is not curated: review it before use")
    owned = client is None
    client = client or make_client(ctx)
    try:
        if not use_ollama:
            return _install_hf(
                ctx,
                entry,
                catalog=catalog,
                client=client,
                pattern=file_pattern,
                quant=quantization,
                revision=revision,
                activate=activate,
            )
        return _install_ollama(ctx, catalog, entry, client)
    finally:
        if owned:
            client.close()


def _install_hf(
    ctx: AppContext,
    entry: CatalogEntry,
    *,
    catalog: Catalog,
    client: HttpClient,
    pattern: str | None,
    quant: str | None,
    revision: str | None,
    activate: bool,
) -> LockEntry | None:
    console = ctx.console
    repo = entry.source.hf_repo
    if repo is None:
        raise UsageError(f"{entry.id} has no Hugging Face source")
    console.step(f"resolving {repo}" + (f" at {revision}" if revision else ""))
    entry = _refresher(ctx, client).refresh_entry(entry, revision=revision, ollama=False)
    sha = entry.sha
    if sha is None:
        raise PrecheckError(f"{repo}: the API returned no commit SHA")
    console.info(f"pinned {repo} at commit {sha}")
    plan = plan_install(ctx, entry, pattern=pattern, quant=quant)
    for skipped in plan.skipped:
        console.verbose(f"not downloaded (not on the allowlist): {skipped}")
    accepted = _confirm_license(ctx, entry)
    if plan.allow_pickle:
        console.warn(f"pickle exception in effect for {repo}@{sha} (security.allow_pickle)")
        ctx.confirm(f"download pickle-format files of {repo}@{sha[:12]}?", critical=True)
    need = check_disk(ctx, plan, repo, sha)
    rows = [(f.path, human_bytes(f.size), (f.sha256 or f.blob_oid or "")[:16]) for f in plan.files]
    console.table(f"{entry.id} @ {sha[:12]}", ("File", "Size", "Hash"), rows)
    console.info(f"download: {human_bytes(need)} of {human_bytes(plan.total_bytes)}")
    target = store_dir(ctx.paths, repo, sha)
    if ctx.dry_run:
        console.dry(f"would download {len(plan.files)} file(s) into {target}")
        return None
    endpoint = ctx.settings.models.hf_endpoint.rstrip("/")
    downloader = Downloader(console, client)
    lock = ModelLock.load(ctx.paths)
    with ctx.transaction("models-install") as tx:
        tx.mkdir(target, mode=0o755)
        locked: list[LockedFile] = []
        with console.progress(transfer=True) as bar:
            for f in plan.files:
                url = f"{endpoint}/{repo}/resolve/{sha}/{f.path}"
                locked.append(_fetch_file(ctx, tx, downloader, bar, url=url, f=f, plan=plan))
        _post_check_config(ctx, target, repo, sha)
        lock.upsert(
            LockEntry(
                id=entry.id,
                source="hf",
                repo=repo,
                sha=sha,
                files=locked,
                license=entry.license_name or entry.license,
                license_class=license_info(entry).license_class,
                license_accepted_at=accepted,
                quantization=plan.quantization,
                installed_at=utc_now(),
                active=activate,
                store_path=str(target),
            )
        )
        lock.save(tx)
        catalog.put(entry)
        catalog.save(tx, catalog_path(ctx.paths))
    console.ok(f"installed {entry.id} ({repo}@{sha[:12]}) in {target}")
    return lock.find(entry.id, sha)[0]


def _fetch_file(
    ctx: AppContext,
    tx: Transaction,
    downloader: Downloader,
    bar: Any,
    *,
    url: str,
    f: RepoFile,
    plan: InstallPlan,
) -> LockedFile:
    repo, sha = plan.entry.source.hf_repo or "", plan.entry.sha or ""
    final = store_dir(ctx.paths, repo, sha) / f.path
    if final.exists() and final.stat().st_size == f.size:
        digest = sha256_file(final)
        if f.sha256 is None or digest == f.sha256:
            ctx.console.skip(f"already present and verified: {f.path}")
            return LockedFile(path=f.path, size=f.size, sha256=digest)
        ctx.console.warn(f"{f.path}: existing file does not match, downloading again")
    part = part_path(ctx.paths, repo, sha, f.path)
    task = bar.add_task(f.path, total=f.size)
    digest = downloader.fetch(
        url,
        part,
        f,
        allow_dangerous=plan.allow_pickle,
        on_bytes=lambda n: bar.advance(task, n),
    )
    final.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(part, 0o644)
    os.replace(part, final)

    def undo() -> None:  # keep the bytes for a later resume instead of deleting them
        part.parent.mkdir(parents=True, exist_ok=True)
        os.replace(final, part)

    tx.on_rollback(f"store {f.path}", undo)
    ctx.console.ok(f"verified {f.path} (sha256 {digest[:16]}...)")
    return LockedFile(path=f.path, size=f.size, sha256=digest)


def _post_check_config(ctx: AppContext, target: Path, repo: str, sha: str) -> None:
    """Defense in depth: re-check the downloaded config.json for auto_map."""
    config = target / "config.json"
    if not config.exists():
        return
    if config_json_has_auto_map(config.read_bytes()) and not is_excepted(
        ctx.settings.security.allow_remote_code, repo, sha
    ):
        raise PrecheckError(
            f"{repo}@{sha[:12]}: downloaded config.json declares auto_map (remote code): refused",
            hint=f"add '{repo}@{sha}' to security.allow_remote_code after reviewing the code",
        )


# -- Ollama ----------------------------------------------------------------------------------
def ollama_model_dirs(ctx: AppContext, environ: Mapping[str, str] | None = None) -> list[Path]:
    """Candidate Ollama model directories (``OLLAMA_MODELS``, service and user defaults)."""
    environ = environ if environ is not None else env()
    dirs = []
    if environ.get("OLLAMA_MODELS"):
        dirs.append(Path(environ["OLLAMA_MODELS"]))
    dirs.append(ctx.paths.host("/usr/share/ollama/.ollama/models"))
    dirs.append(ctx.paths.host("/var/lib/ollama/models"))
    if environ.get("HOME"):
        dirs.append(Path(environ["HOME"]) / ".ollama" / "models")
    return dirs


def _local_ollama_manifest(ctx: AppContext, reference: str) -> tuple[Path, bytes] | None:
    name, _, tag = reference.partition(":")
    namespace, _, short = name.rpartition("/")
    for base in ollama_model_dirs(ctx):
        path = base / "manifests" / "registry.ollama.ai" / (namespace or "library") / short / tag
        with contextlib.suppress(OSError):
            return path, path.read_bytes()
    return None


def verify_ollama(ctx: AppContext, entry: CatalogEntry, *, hash_blobs: bool = False) -> bool:
    """Compare the local Ollama manifest with the registry digest; True when verified."""
    reference = entry.source.ollama
    expected = entry.ollama_manifest
    if reference is None:
        raise UsageError(f"{entry.id} has no Ollama source")
    if expected is None:
        ctx.console.warn(f"{reference}: no registry manifest recorded: run 'models refresh'")
        return False
    found = _local_ollama_manifest(ctx, reference)
    if found is None:
        ctx.console.warn(f"{reference}: local Ollama manifest not found: digest not verified")
        return False
    path, raw = found
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    try:
        local_layers = {layer["digest"] for layer in json.loads(raw).get("layers", [])}
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise IntegrityError(f"{path}: unreadable Ollama manifest") from exc
    expected_layers = {layer.digest for layer in expected.layers}
    if digest != expected.digest and local_layers != expected_layers:
        raise IntegrityError(
            f"{reference}: local manifest does not match the registry digest {expected.digest}",
            hint="refresh the catalog (the tag may have moved), then 'ollama pull' again",
        )
    if hash_blobs:
        for layer in expected.layers:
            blob = path.parents[4] / "blobs" / layer.digest.replace(":", "-")
            if not blob.exists() or "sha256:" + sha256_file(blob) != layer.digest:
                raise IntegrityError(f"{reference}: blob {layer.digest} missing or corrupted")
    ctx.console.ok(f"{reference}: Ollama manifest matches registry digest {expected.digest[:19]}")
    return True


def _install_ollama(
    ctx: AppContext, catalog: Catalog, entry: CatalogEntry, client: HttpClient
) -> LockEntry | None:
    reference = entry.source.ollama
    if reference is None:
        raise UsageError(f"{entry.id} has no Ollama source")
    if ctx.cmd.which("ollama") is None:
        raise PrecheckError(
            "the Ollama runtime is not installed: cannot pull " + reference,
            hint="install it first ('local-ai runtime install ollama'), or pick an HF source",
        )
    entry = _refresher(ctx, client).refresh_entry(entry, hf=False)
    if entry.ollama_manifest is None:
        raise PrecheckError(f"{reference}: no registry manifest")
    accepted = _confirm_license(ctx, entry)
    ctx.console.info(
        f"registry manifest {entry.ollama_manifest.digest} "
        f"({human_bytes(entry.ollama_manifest.total_size)})"
    )
    lock = ModelLock.load(ctx.paths)
    with ctx.transaction("models-install") as tx:
        tx.run(
            ["ollama", "pull", reference],
            undo=["ollama", "rm", reference],
            timeout=OLLAMA_PULL_TIMEOUT,
            description=f"ollama pull {reference}",
        )
        if ctx.dry_run:
            return None
        if not verify_ollama(ctx, entry):
            ctx.console.warn("the pulled model could not be verified against the registry")
        manifest = entry.ollama_manifest
        lock.upsert(
            LockEntry(
                id=entry.id,
                source="ollama",
                repo=reference,
                sha=manifest.digest,
                files=[
                    LockedFile(
                        path=layer.media_type, size=layer.size, sha256=layer.digest.split(":", 1)[1]
                    )
                    for layer in manifest.layers
                ],
                license=entry.license_name or entry.license,
                license_class=license_info(entry).license_class,
                license_accepted_at=accepted,
                installed_at=utc_now(),
            )
        )
        lock.save(tx)
        catalog.put(entry)
        catalog.save(tx, catalog_path(ctx.paths))
    ctx.console.ok(f"installed {entry.id} (ollama {reference})")
    return lock.find(entry.id, manifest.digest)[0]


# -- remove / verify / update / switch ----------------------------------------------------------
def remove_model(ctx: AppContext, model_id: str, *, revision: str | None = None) -> list[LockEntry]:
    lock = ModelLock.load(ctx.paths)
    targets = lock.find(model_id, revision)
    if not targets:
        raise UsageError(
            f"{model_id} is not installed", hint="see 'local-ai models list --installed'"
        )
    ctx.start_operation_log("models-remove")
    names = ", ".join(f"{t.id}@{t.sha[:19]}" for t in targets)
    ctx.confirm(f"remove {names}?")
    if ctx.dry_run:
        for t in targets:
            ctx.console.dry(f"would remove {t.store_path or t.repo}")
        return targets
    with ctx.transaction("models-remove") as tx:
        trash = trash_dir(ctx.paths, tx.op_id)
        for t in targets:
            if t.source == "ollama":
                tx.run(
                    ["ollama", "rm", t.repo],
                    undo=["ollama", "pull", t.repo],
                    description=f"ollama rm {t.repo}",
                    timeout=OLLAMA_PULL_TIMEOUT,
                )
            elif t.store_path and Path(t.store_path).exists():
                _stage_removal(tx, Path(t.store_path), trash / t.sha)
            lock.remove(t.id, t.sha)
        lock.save(tx)
    shutil.rmtree(trash_dir(ctx.paths, tx.op_id), ignore_errors=True)
    ctx.console.ok(f"removed {names}")
    return targets


def _stage_removal(tx: Transaction, source: Path, staged: Path) -> None:
    staged.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, staged)

    def undo() -> None:
        os.replace(staged, source)

    tx.on_rollback(f"remove {source}", undo)


@dataclass(frozen=True)
class VerifyResult:
    id: str
    sha: str
    ok: bool
    problems: tuple[str, ...] = ()


def verify_models(
    ctx: AppContext, model_id: str | None = None, *, quick: bool = False
) -> list[VerifyResult]:
    """Re-hash installed files against ``models.lock``. Raises IntegrityError on mismatch.

    ``quick`` only checks presence and sizes (no hashing, no Ollama blob hashing): used by
    ``local-ai doctor`` so a diagnosis never reads hundreds of GiB.
    """
    lock = ModelLock.load(ctx.paths)
    targets = lock.find(model_id) if model_id else list(lock.entries)
    if model_id and not targets:
        raise UsageError(f"{model_id} is not installed")
    results: list[VerifyResult] = []
    for t in targets:
        problems: list[str] = []
        if t.source in ("hf", "local"):
            base = Path(t.store_path) if t.store_path else store_dir(ctx.paths, t.repo, t.sha)
            for f in t.files:
                path = base / f.path
                if not path.exists():
                    problems.append(f"missing {f.path}")
                elif path.stat().st_size != f.size:
                    problems.append(f"size mismatch {f.path}")
                elif not quick and sha256_file(path) != f.sha256:
                    problems.append(f"sha256 mismatch {f.path}")
        else:
            catalog = load(ctx)
            entry = catalog.find(t.id)
            if entry is not None:
                try:
                    verify_ollama(ctx, entry, hash_blobs=not quick)
                except IntegrityError as exc:
                    problems.append(exc.message)
        results.append(VerifyResult(t.id, t.sha, not problems, tuple(problems)))
        if problems:
            ctx.console.fail(f"{t.id}@{t.sha[:12]}: " + "; ".join(problems))
        else:
            mode = "sizes checked" if quick else "verified"
            ctx.console.ok(f"{t.id}@{t.sha[:12]}: {len(t.files)} file(s) {mode}")
    bad = [r for r in results if not r.ok]
    if bad:
        raise IntegrityError(
            f"{len(bad)} installed model revision(s) failed verification",
            hint="re-install them ('local-ai models install <id> --revision <sha>')",
        )
    return results


def update_model(
    ctx: AppContext, model_id: str, *, client: HttpClient | None = None
) -> LockEntry | None:
    """Install the newest revision side by side; the current one stays active until switch."""
    lock = ModelLock.load(ctx.paths)
    current = lock.active(model_id)
    if current is None:
        raise UsageError(f"{model_id} is not installed", hint="use 'local-ai models install'")
    if current.source == "ollama":
        return install_model(ctx, current.id, source="ollama", client=client)
    catalog = load(ctx)
    owned = client is None
    client = client or make_client(ctx)
    try:
        entry = _refresher(ctx, client).refresh_entry(
            resolve_entry(catalog, current.id), ollama=False
        )
        if entry.sha == current.sha:
            ctx.console.ok(f"{current.id} is up to date ({current.sha[:12]})")
            return current
        ctx.console.info(f"new revision {entry.sha} (installed {current.sha[:12]})")
        catalog.put(entry)
        result = install_model(
            ctx,
            current.id,
            catalog=catalog,
            revision=entry.sha,
            quantization=current.quantization,
            activate=False,
            client=client,
        )
    finally:
        if owned:
            client.close()
    if result is not None:
        ctx.console.info(
            f"previous revision kept and still active; switch with: local-ai models switch "
            f"{current.id} --revision {result.sha[:12]}"
        )
    return result


def switch_revision(ctx: AppContext, model_id: str, revision: str) -> LockEntry:
    lock = ModelLock.load(ctx.paths)
    matches = lock.find(model_id, revision)
    if len(matches) != 1:
        raise UsageError(f"{model_id}@{revision}: {'ambiguous' if matches else 'not installed'}")
    target = matches[0]
    target.active = True
    lock.upsert(target)
    with ctx.transaction("models-switch") as tx:
        lock.save(tx)
    ctx.console.ok(f"{model_id}: active revision is now {target.sha[:12]}")
    return target


ProgressHook = Callable[[int], None]
