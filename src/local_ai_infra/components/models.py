"""Model components: one per installed model (``models.lock``), decision D-08/D-09.

* Hugging Face: the commits of ``main`` after the pinned SHA (``/api/models/<repo>/commits``)
  are the changelog (title, date, SHA); the newest one is refreshed at its SHA (model info,
  ``tree`` with ``lfs.oid`` SHA-256 per file, license from ``cardData``), compared with the
  locked files (files changed, size delta) and the README of both revisions is diffed.
  A license change is flagged and needs an explicit acceptance.
* Ollama: the registry manifest digest of the tag; a different digest is a new revision.

An update never changes which model clients get without review: the new revision is
downloaded **next to** the current one (the current one stays served), then the switch runs
through :mod:`local_ai_infra.services.model_switch` inside the safe-apply transaction
(health check + ``/v1/models`` probe, automatic rollback). The previous revision stays on
disk until the operator removes it.
"""

from __future__ import annotations

import difflib
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.base import GIB, Component, free_bytes
from local_ai_infra.components.model import Candidate, Current, Integrity, UpdatePlan
from local_ai_infra.components.sources import analyze_notes
from local_ai_infra.core.errors import LocalAIError, UsageError

if TYPE_CHECKING:
    from local_ai_infra.components.sources import Sources
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.models.store import LockEntry

MAX_COMMITS = 50
MAX_DIFF_LINES = 80


def _lock(ctx: AppContext) -> Any:
    from local_ai_infra.models.store import ModelLock  # noqa: PLC0415

    return ModelLock.load(ctx.paths)


def backup_tag(reference: str) -> str:
    """Ollama tag keeping the previous revision during an update (``name:tag-lai-prev``)."""
    name, _, tag = reference.partition(":")
    return f"{name}:{(tag or 'latest')[:50]}-lai-prev"


class ModelComponent(Component):
    kind = "models"

    def __init__(self, entry: LockEntry) -> None:
        self.model_id = entry.id
        self.id = f"model:{entry.id}"
        self.name = entry.id
        self.source = entry.source
        self.integrity_note = (
            "Every file is pinned by the SHA-256 of its Hugging Face LFS object (lfs.oid) at "
            "the new commit, re-hashed while downloading."
            if entry.source == "hf"
            else "Pinned by the registry manifest digest of the tag and the digests of its layers."
        )

    @property
    def config_key(self) -> str:
        return f"components.model_revisions.{self.model_id}"

    def config_value(self, plan: UpdatePlan) -> Any:
        return plan.candidate.version

    def _entry(self, ctx: AppContext) -> LockEntry:
        entry: LockEntry | None = _lock(ctx).active(self.model_id)
        if entry is None:
            raise UsageError(f"{self.model_id} is not installed")
        return entry

    def current(self, ctx: AppContext) -> Current:
        entry = self._entry(ctx)
        return Current(
            self.id,
            entry.sha,
            True,
            "lock",
            {
                "repo": entry.repo,
                "revision": entry.sha,
                "license": entry.license,
                "quantization": entry.quantization,
            },
            f"{entry.source}:{entry.repo}",
        )

    # -- check --------------------------------------------------------------------------------
    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        entry = self._entry(ctx)
        if entry.source == "ollama":
            return self._check_ollama(ctx, sources, entry)
        return self._check_hf(ctx, sources, entry)

    def _check_ollama(self, ctx: AppContext, sources: Sources, entry: LockEntry) -> list[Candidate]:
        from local_ai_infra.models.refresh import OllamaRegistry  # noqa: PLC0415

        manifest = OllamaRegistry(sources.plain).manifest(entry.repo)
        if manifest.digest == entry.sha:
            return []
        old = sum(f.size for f in entry.files)
        name, _, tag = entry.repo.partition(":")
        path = name if "/" in name else f"library/{name}"
        url = (
            f"https://ollama.com/library/{name}:{tag}"
            if "/" not in name
            else f"https://ollama.com/{name}:{tag}"
        )
        layers = {layer.media_type: layer.digest for layer in manifest.layers}
        changed = [
            layer.media_type
            for layer in manifest.layers
            if layer.digest.split(":", 1)[1] not in {f.sha256 for f in entry.files}
        ]
        return [
            Candidate(
                self.id,
                manifest.digest,
                title=f"{entry.repo} (new manifest)",
                provenance=[
                    url,
                    f"https://registry.ollama.ai/v2/{path}/manifests/{tag}",
                ],
                integrity=Integrity(
                    "ollama-manifest",
                    {"manifest": manifest.digest, **layers},
                    True,
                    [],
                    self.integrity_note,
                ),
                changelog_url=url,
                changelog="The tag now points to a new manifest. Ollama publishes no changelog for "
                "library models: read the model page.",
                pin={"revision": manifest.digest},
                size_bytes=manifest.total_size,
                size_delta=manifest.total_size - old,
                license_old=entry.license,
                license_new=entry.license,
                files_changed=changed,
                extra={"layers": [layer.model_dump() for layer in manifest.layers]},
            )
        ]

    def _check_hf(self, ctx: AppContext, sources: Sources, entry: LockEntry) -> list[Candidate]:
        from local_ai_infra.models import service  # noqa: PLC0415
        from local_ai_infra.models.catalog import license_info  # noqa: PLC0415
        from local_ai_infra.models.refresh import CatalogRefresher  # noqa: PLC0415

        hub = sources.hub
        commits = hub.since(entry.repo, entry.sha, limit=MAX_COMMITS)
        if not commits:
            return []
        newest = commits[0]
        catalog = service.load(ctx)
        base = service.resolve_entry(
            catalog, entry.id if catalog.find(entry.id) else f"hf:{entry.repo}"
        )
        refresher = CatalogRefresher(ctx.console, sources.hf, hf_endpoint=sources.hf_endpoint)
        refreshed = refresher.refresh_entry(base, revision=newest.sha, ollama=False)
        files, _quant = service.select_files(refreshed, quant=entry.quantization)
        locked = {f.path: f for f in entry.files}
        changed = [
            f.path
            for f in files
            if f.path not in locked
            or locked[f.path].sha256 != (f.sha256 or locked[f.path].sha256)
            or locked[f.path].size != f.size
        ]
        removed = [p for p in locked if p not in {f.path for f in files}]
        total = sum(f.size for f in files)
        to_download = sum(f.size for f in files if f.path in changed)
        missing = [f.path for f in files if f.sha256 is None and f.blob_oid is None]
        values = {
            f.path: (f.sha256 or f"git-blob-sha1:{f.blob_oid}")
            for f in files
            if f.sha256 or f.blob_oid
        }
        log = "\n".join(f"- {(c.date or '')[:10]} {c.title} (`{c.sha[:12]}`)" for c in commits)
        analysis = analyze_notes(log)
        new_license = refreshed.license_name or refreshed.license
        info = license_info(refreshed)
        endpoint = sources.hf_endpoint.rstrip("/")
        candidate = Candidate(
            self.id,
            newest.sha,
            published=newest.date,
            title=newest.title,
            provenance=[
                f"{endpoint}/{entry.repo}/commit/{newest.sha}",
                f"{endpoint}/api/models/{entry.repo}/tree/{newest.sha}",
            ],
            integrity=Integrity("hf-lfs-sha256", values, not missing, missing, self.integrity_note),
            changelog_url=f"{endpoint}/{entry.repo}/commits/main",
            changelog=log,
            security=analysis.security,
            cves=list(analysis.cves),
            breaking=list(analysis.breaking),
            pin={"revision": newest.sha},
            size_bytes=to_download,
            size_delta=total - sum(f.size for f in entry.files),
            license_old=entry.license,
            license_new=new_license,
            files_changed=changed + [f"{p} (removed)" for p in removed],
        )
        candidate.extra.update(
            {
                "license_class": info.license_class,
                "license_needs_acceptance": info.needs_acceptance,
                "license_url": refreshed.license_url,
                "commits": len(commits),
                "quantization": entry.quantization,
                "total_bytes": total,
            }
        )
        candidate.readme_diff = self._readme_diff(sources, entry.repo, entry.sha, newest.sha)
        return [candidate]

    def _readme_diff(self, sources: Sources, repo: str, old: str, new: str) -> str:
        try:
            before = sources.hub.text_file(repo, old) or ""
            after = sources.hub.text_file(repo, new) or ""
        except LocalAIError as exc:
            return f"(model card diff unavailable: {exc.message})"
        if before == after:
            return ""
        lines = list(
            difflib.unified_diff(
                before.splitlines(),
                after.splitlines(),
                "README.md (installed)",
                "README.md (new)",
                lineterm="",
                n=1,
            )
        )
        added = sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++"))
        removed = sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---"))
        head = lines[:MAX_DIFF_LINES]
        more = len(lines) - len(head)
        summary = f"model card: +{added} / -{removed} lines"
        return summary + "\n" + "\n".join(head) + (f"\n... ({more} more lines)" if more > 0 else "")

    # -- plan ---------------------------------------------------------------------------------
    def _runtime(self, ctx: AppContext) -> str | None:
        default = ctx.settings.runtimes.default
        for sel in ctx.settings.models.selected:
            if sel.id == self.model_id:
                return sel.runtime or default
        return None

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        candidate = plan.candidate
        runtime = self._runtime(ctx)
        if runtime:
            from local_ai_infra.runtimes import get_runtime  # noqa: PLC0415

            plan.restarts = get_runtime(runtime).units(ctx) or [runtime]
            plan.steps.append(
                f"{runtime} serves {self.model_id}: switch the revision, restart, "
                "health check and GET /v1/models"
            )
        else:
            plan.steps.append(
                f"{self.model_id} is not served by a runtime: the new revision "
                "becomes the active one in models.lock (no restart)"
            )
        need = candidate.size_bytes or 0
        target = ctx.paths.models
        free = free_bytes(target)
        reserve = int(ctx.settings.models.min_free_disk_gib * GIB)
        plan.disk = {
            "need": need,
            "free": free,
            "reserve": reserve,
            "path": str(target),
            "ok": free - need >= reserve,
            "keeps_previous": True,
            "estimate": "files of the same quantization at the new commit that differ "
            "from the installed ones",
        }
        if not plan.disk["ok"]:
            plan.blockers.append(
                f"not enough disk space: {need / GIB:.1f} GiB to download, {free / GIB:.1f} GiB "
                f"free, {reserve / GIB:.1f} GiB must stay free (models.min_free_disk_gib); the "
                "previous revision is kept until the new one is healthy"
            )
        if self.source == "hf":
            plan.steps.insert(
                0,
                f"download the new revision {candidate.version[:12]} next to the "
                "installed one (verified against lfs.oid)",
            )
            if candidate.extra.get("license_class") == "needs-review":
                plan.blockers.append(
                    "the license of the new revision is not recognized: it is "
                    "never installed unattended (use an interactive CLI)"
                )
        else:
            plan.steps.insert(
                0,
                "keep the current tag as "
                + backup_tag(self._entry(ctx).repo)
                + ", then ollama pull",
            )
        plan.needs_license_acceptance = candidate.license_changed
        plan.rollback = (
            "the previous revision stays on disk and becomes active again; the "
            "runtime restarts on it"
            if self.source == "hf"
            else f"the tag is restored from {backup_tag(self._entry(ctx).repo)}"
        )

    # -- apply --------------------------------------------------------------------------------
    def stage(self, ctx: AppContext, plan: UpdatePlan, log: Any) -> None:
        entry = self._entry(ctx)
        if entry.source == "ollama":
            log(f"keeping the current revision as {backup_tag(entry.repo)}")
            ctx.cmd.run(["ollama", "cp", entry.repo, backup_tag(entry.repo)], timeout=600)
            return
        from local_ai_infra.models import service  # noqa: PLC0415

        if _lock(ctx).find(self.model_id, plan.candidate.version):
            log(f"revision {plan.candidate.version[:12]} already on disk")
            return
        log(f"downloading {entry.repo}@{plan.candidate.version[:12]} next to the current revision")
        service.install_model(
            ctx,
            self.model_id,
            revision=plan.candidate.version,
            quantization=entry.quantization,
            activate=False,
            source="hf",
        )

    def _backend(self, ctx: AppContext) -> Any:
        from local_ai_infra.services.model_switch import HostBackend  # noqa: PLC0415

        return HostBackend(ctx)

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        revision = plan.candidate.version
        runtime = self._runtime(ctx)
        entry = self._entry(ctx)
        if entry.source == "ollama":
            from local_ai_infra.models.store import LockedFile  # noqa: PLC0415

            tx.run(
                ["ollama", "pull", entry.repo],
                undo=["ollama", "cp", backup_tag(entry.repo), entry.repo],
                timeout=6 * 3600.0,
                description=f"ollama pull {entry.repo}",
            )
            lock = _lock(ctx)
            # Manifest facts come from the reviewed candidate (same layout as models install).
            files = [
                LockedFile(
                    path=str(layer["media_type"]),
                    size=int(layer["size"]),
                    sha256=str(layer["digest"]).split(":", 1)[1],
                )
                for layer in plan.candidate.extra.get("layers") or []
            ]
            updated = entry.model_copy(update={"sha": revision, "files": files or entry.files})
            lock.upsert(updated)
            lock.save(tx)
            if runtime == "ollama":
                tx.run(["systemctl", "restart", "ollama.service"], description="restart ollama")
            return
        if runtime is None:
            lock = _lock(ctx)
            target = lock.find(self.model_id, revision)
            if len(target) != 1:
                raise UsageError(f"{self.model_id}@{revision[:12]} is not installed")
            target[0].active = True
            lock.upsert(target[0])
            lock.save(tx)
            return
        backend = self._backend(ctx)
        backend.apply(tx, backend.resolve_runtime(self.model_id, runtime), self.model_id, revision)

    def healthy(self, ctx: AppContext, plan: UpdatePlan) -> bool:
        runtime = self._runtime(ctx)
        if runtime is None:
            return True
        backend = self._backend(ctx)
        name = backend.resolve_runtime(self.model_id, runtime)
        if self.source == "ollama":
            sel = next(s for s in ctx.settings.models.selected if s.id == self.model_id)
            backend.served_name = sel.alias or self._entry(ctx).repo
        else:
            served = backend._plan(name, self.model_id, plan.candidate.version)
            backend.served_name = served.served_name
        return bool(backend.healthy(name, self.model_id))

    def restore(self, ctx: AppContext, plan: UpdatePlan) -> None:
        runtime = self._runtime(ctx)
        if runtime is not None:
            backend = self._backend(ctx)
            backend.restore(backend.resolve_runtime(self.model_id, runtime))


def model_components(ctx: AppContext) -> list[Component]:
    try:
        lock = _lock(ctx)
    except LocalAIError:
        return []
    seen: dict[str, Component] = {}
    for entry in lock.entries:
        active = lock.active(entry.id)
        # Local imports (``models import``) have no upstream to check for updates.
        if active is not None and entry.id not in seen and active.source != "local":
            seen[entry.id] = ModelComponent(active)
    return list(seen.values())


__all__ = ["ModelComponent", "backup_tag", "model_components"]
