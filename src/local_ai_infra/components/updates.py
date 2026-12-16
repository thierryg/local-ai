"""Updates of every managed component: models, runtimes, chat front ends, monitoring, Caddy,
the tool itself. Shared by the console page "Models & components", the CLI
(``local-ai components``), the daily check timer and the OS-updates report.

Principles (decisions D-08/D-09, rule I-2):

* "latest" is never trusted: an update is a **new pin with integrity data** read from the
  official source (HF commit SHA + ``lfs.oid`` per file, Ollama manifest digest, GitHub asset
  ``digest``, registry manifest digest, PyPI ``digests.sha256``). A candidate without it is
  shown but refused unless ``--allow-unverified-download`` (CLI only, reported loudly).
* The administrator reviews the plan (pins diff, restarts, disk, rollback, license) and
  confirms. The pin goes to ``config.yaml`` through :mod:`local_ai_infra.configstore`:
  configuration history (actor, source, reason, diff with old -> new pin and the provenance
  URLs), IaC-managed key warning, ``config export`` reproducibility.
* The change is applied with the safe-apply workflow (:class:`configstore.ApplyWorkflow`):
  one transaction, install + restart, health checks and ``/v1/models`` probes, automatic
  rollback to the previous pin. Then a CVE re-scan (which refreshes the SBOM) is started.
* Security floors (runtime minimum versions) and the model license policy apply: a new
  model revision whose license changed needs an explicit acceptance.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import ValidationError

from local_ai_infra.components.base import Component, with_settings
from local_ai_infra.components.cache import CheckCache, age_hours, now_iso, state_dir
from local_ai_infra.components.model import (
    COMPONENT_ID_RE,
    KIND_LABELS,
    KINDS,
    Candidate,
    Current,
    Integrity,
    Status,
    UpdatePlan,
)
from local_ai_infra.components.sources import Sources, load_github_token, version_key
from local_ai_infra.core.errors import AbortedError, LocalAIError, UsageError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.settings.components import ComponentPin

if TYPE_CHECKING:
    from local_ai_infra.configstore import JobLike
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.settings import Settings

UPDATES_FILE = "updates.json"
MAX_RECORDS = 500
Log = Callable[[str], None]
PostUpdate = Callable[["AppContext", UpdatePlan, Log], None]


# -- registry -----------------------------------------------------------------------------------
def registry(ctx: AppContext) -> list[Component]:
    from local_ai_infra.components.models import model_components  # noqa: PLC0415
    from local_ai_infra.components.runtimes import (  # noqa: PLC0415
        LlamaCppComponent,
        OllamaComponent,
        VllmComponent,
    )
    from local_ai_infra.components.stack import (  # noqa: PLC0415
        chat_components,
        monitoring_components,
    )
    from local_ai_infra.components.tool import ToolComponent  # noqa: PLC0415

    return [
        *model_components(ctx),
        LlamaCppComponent(),
        VllmComponent(),
        OllamaComponent(),
        *chat_components(),
        *monitoring_components(),
        ToolComponent(),
    ]


REGISTRY: list[Callable[[AppContext], list[Component]]] = [registry]
"""Indirection used by tests: ``REGISTRY[0] = lambda ctx: [FakeComponent()]``."""


def components(ctx: AppContext) -> list[Component]:
    return REGISTRY[0](ctx)


def get_component(ctx: AppContext, component_id: str) -> Component:
    if not COMPONENT_ID_RE.match(component_id):
        raise UsageError(f"invalid component id {component_id!r}")
    for comp in components(ctx):
        if comp.id == component_id:
            return comp
    raise UsageError(f"unknown component {component_id}", hint="see 'local-ai components list'")


def make_sources(ctx: AppContext, transport: httpx.BaseTransport | None = None) -> Sources:
    import os  # noqa: PLC0415

    from local_ai_infra.models.service import make_client  # noqa: PLC0415

    hf = make_client(ctx) if transport is None else None
    return Sources(
        ctx.console,
        hf_client=hf,
        transport=transport,
        github_token=load_github_token(ctx.paths.etc, os.environ),
        hf_endpoint=ctx.settings.models.hf_endpoint,
    )


def _safe_current(ctx: AppContext, comp: Component) -> Current:
    try:
        return comp.current(ctx)
    except (LocalAIError, OSError, ValueError, KeyError) as exc:
        message = exc.message if isinstance(exc, LocalAIError) else str(exc)
        return Current(comp.id, None, False, "unknown", {}, f"unknown: {message}")


def _status_for(ctx: AppContext, comp: Component, cached: Status | None) -> Status:
    status = cached or Status(
        comp.id, comp.name, comp.kind, comp.apply_mode, Current(comp.id, None)
    )
    status.name, status.kind, status.apply_mode = comp.name, comp.kind, comp.apply_mode
    status.current = _safe_current(ctx, comp)
    return status


# -- check ----------------------------------------------------------------------------------------
def check(
    ctx: AppContext,
    *,
    force: bool = False,
    ids: Sequence[str] | None = None,
    sources: Sources | None = None,
    log: Log | None = None,
) -> dict[str, Status]:
    """Refresh the candidates (cache aware); a failing source never fails the others."""
    say = log or ctx.console.verbose
    cache = CheckCache.for_paths(ctx.paths)
    items = cache.load()
    ttl = ctx.settings.components.check.cache_hours
    registered = components(ctx)
    owned = sources is None
    src = sources or make_sources(ctx)
    try:
        for comp in registered:
            status = _status_for(ctx, comp, items.get(comp.id))
            items[comp.id] = status
            if ids and comp.id not in ids:
                continue
            age = age_hours(status.checked_at)
            if not force and status.error is None and age is not None and age < ttl:
                continue
            status.attempted_at = now_iso()
            say(f"checking {comp.id}")
            try:
                status.candidates = comp.check(ctx, src)
            except (
                LocalAIError,
                httpx.HTTPError,
                ValidationError,
                ValueError,
                KeyError,
                OSError,
            ) as exc:
                message = (
                    exc.message if isinstance(exc, LocalAIError) else f"{type(exc).__name__}: {exc}"
                )
                status.error = message[:500]
                say(f"{comp.id}: check failed: {status.error}")
            else:
                status.error = None
                status.checked_at = status.attempted_at
    finally:
        if owned:
            src.close()
    known = {c.id for c in registered}
    items = {k: v for k, v in items.items() if k in known}
    try:
        cache.save(items)
    except OSError as exc:
        ctx.console.warn(f"cannot write {cache.path}: {exc}")
    return items


def statuses(ctx: AppContext) -> list[Status]:
    """Cached results with the live current pin (no network)."""
    cached = CheckCache.for_paths(ctx.paths).load()
    out = []
    for comp in components(ctx):
        out.append(_status_for(ctx, comp, cached.get(comp.id)))
    return out


def _find_candidate(status: Status | None, version: str | None) -> Candidate | None:
    if status is None or not status.candidates:
        return None
    if version is None:
        return status.candidates[0]
    wanted = version.strip().lstrip("v")
    for candidate in status.candidates:
        if candidate.version.lstrip("v") == wanted or (
            len(wanted) >= 7 and candidate.version.startswith(wanted)
        ):
            return candidate
    return None


# -- plan -----------------------------------------------------------------------------------------
def plan_update(
    ctx: AppContext,
    component_id: str,
    version: str | None = None,
    *,
    allow_unverified: bool = False,
    candidate: Candidate | None = None,
) -> UpdatePlan:
    """Plan from the cached candidate (no network): what changes, restarts, disk, rollback."""
    from local_ai_infra.configstore import load_iac  # noqa: PLC0415

    comp = get_component(ctx, component_id)
    status = CheckCache.for_paths(ctx.paths).load().get(component_id)
    candidate = candidate or _find_candidate(status, version)
    if candidate is None:
        raise UsageError(
            f"no update candidate for {component_id}" + (f" at {version}" if version else ""),
            hint=f"run 'local-ai components check' then 'local-ai components show {component_id}'",
        )
    plan = UpdatePlan(
        component=comp.id,
        name=comp.name,
        kind=comp.kind,
        apply_mode=comp.apply_mode,
        current=_safe_current(ctx, comp),
        candidate=candidate,
        config_key=comp.config_key,
    )
    if comp.apply_mode == "managed":
        _check_integrity(plan, comp, allow_unverified)
    key = comp.config_key
    if key and load_iac(ctx).manages(f"config.yaml:{key}"):
        plan.iac_managed = True
        plan.warnings.append(
            f"config.yaml:{key} is managed by infrastructure as code: the next IaC run "
            "reverts this update; change the IaC variables (localai_component_pins / "
            "localai_model_revisions) instead"
        )
    comp.plan_details(ctx, plan)
    if candidate.breaking:
        plan.warnings.append("the release notes mention breaking changes: read them first")
    if plan.needs_license_acceptance:
        plan.warnings.append(
            f"the license changed: {candidate.license_old or 'none'} -> "
            f"{candidate.license_new or 'none'}; explicit acceptance required"
        )
    return plan


def _check_integrity(plan: UpdatePlan, comp: Component, allow_unverified: bool) -> None:
    candidate = plan.candidate
    if not candidate.pin:
        plan.blockers.append(
            "no pin could be built from the official source (missing release asset or "
            "digest): see the integrity data"
        )
        return
    if comp.pin_key is not None:
        try:
            ComponentPin.model_validate(candidate.pin)
        except ValidationError as exc:
            plan.blockers.append(f"invalid pin: {exc.errors()[0]['msg']}")
    if candidate.integrity.verified:
        return
    missing = ", ".join(candidate.integrity.missing) or "files"
    if allow_unverified:
        plan.warnings.append(
            f"UNVERIFIED: no digest from the official source for {missing}; the download "
            "will not be checked (--allow-unverified-download)"
        )
        candidate.pin["unverified"] = True
    else:
        plan.blockers.append(
            f"no integrity data for {missing}: cannot update without "
            "--allow-unverified-download (CLI)"
        )


# -- apply ----------------------------------------------------------------------------------------
class ComponentApplyBackend:
    """:class:`configstore.ApplyBackend` adapter running a component's update steps."""

    def __init__(self, ctx: AppContext, comp: Component, plan: UpdatePlan) -> None:
        self.ctx = ctx
        self.comp = comp
        self.plan = plan
        self.after: AppContext = ctx

    def apply(self, tx: Transaction, target: str, before: Settings, after: Settings) -> None:
        self.after = with_settings(self.ctx, after)
        self.comp.apply_update(self.after, tx, self.plan)

    def healthy(self, target: str) -> bool:
        return self.comp.healthy(self.after, self.plan)

    def restore(self, targets: Sequence[str]) -> None:
        self.comp.restore(self.ctx, self.plan)


def _escape_key(key: str) -> str:
    head, _, last = key.rpartition(".")
    return (
        f"{head}.{last.replace('.', chr(92) + '.')}"
        if head.startswith("components.model_revisions")
        else key
    )


def _config_value(comp: Component, plan: UpdatePlan) -> Any:
    if plan.is_rollback:
        return plan.candidate.extra.get("config_value")
    return comp.config_value(plan)


def _summary(plan: UpdatePlan) -> str:
    old = plan.current.version or "packaged pin"
    new = plan.candidate.version
    verb = "roll back" if plan.is_rollback else "update"
    return f"{verb} {plan.name}: {old[:19]} -> {new[:19]}"


def default_post_update(ctx: AppContext, plan: UpdatePlan, log: Log) -> None:
    """CVE re-scan (it regenerates the SBOM): the scan unit as the service account when it is
    installed, else in-process. Never raises: the update itself succeeded."""
    try:
        from local_ai_infra.services.scantimer import SCAN_UNIT  # noqa: PLC0415

        if (ctx.paths.systemd_units / SCAN_UNIT).exists():
            ctx.cmd.run(["systemctl", "start", "--no-block", SCAN_UNIT], timeout=30, check=False)
            log(f"vulnerability re-scan started ({SCAN_UNIT}); it refreshes the SBOM")
            return
        from local_ai_infra.security.scan import scan_vulnerabilities  # noqa: PLC0415

        report = scan_vulnerabilities(ctx)
        log(f"vulnerability re-scan done: {report.status}")
    except Exception as exc:  # noqa: BLE001 - a re-scan failure never fails the update
        log(f"re-scan not started: {type(exc).__name__}: {exc} (run 'local-ai security scan')")


def apply_update(
    ctx: AppContext,
    plan: UpdatePlan,
    job: JobLike,
    *,
    actor: str,
    reason: str,
    source: str = "cli",
    accept_license: bool = False,
    health_timeout: float = 180.0,
    health_interval: float = 3.0,
    sleep: Callable[[float], None] = time.sleep,
    post_update: PostUpdate | None = default_post_update,
) -> dict[str, Any]:
    """Stage, then pin + install + restart + health check in one safe-apply transaction."""
    from local_ai_infra import configstore  # noqa: PLC0415

    if not plan.allowed:
        raise UsageError("update refused: " + "; ".join(plan.blockers))
    if plan.needs_license_acceptance and not accept_license:
        raise AbortedError(
            f"{plan.name}: the license changed ({plan.candidate.license_old or 'none'} -> "
            f"{plan.candidate.license_new or 'none'}): explicit acceptance required",
            hint="review the license, then confirm with --accept-license (CLI) or the checkbox",
        )
    comp = get_component(ctx, plan.component)
    ctx.require_root(f"updating {plan.name}")
    key = plan.config_key
    if key is None:
        raise UsageError(f"{plan.name} has no configuration pin")
    value = _config_value(comp, plan)
    files = (
        configstore.with_key(ctx, _escape_key(key), value)
        if value not in (None, {})
        else configstore.with_key(ctx, _escape_key(key))
    )
    reason = reason.strip() or _summary(plan)
    kind = "component-rollback" if plan.is_rollback else "component-update"
    change = configstore.propose(
        ctx, kind, _summary(plan), files, reason=reason, actor=actor, source=source
    )
    change.restart = [plan.component]
    previous_value = _current_config_value(ctx, key)
    job.log(_summary(plan))
    for line in plan.candidate.provenance:
        job.log(f"provenance: {line}")
    job.progress(5, "preparing (download next to the current version when needed)")
    job.check()
    comp.stage(ctx, plan, job.log)
    workflow = configstore.ApplyWorkflow(
        ctx,
        ComponentApplyBackend(ctx, comp, plan),
        configstore.history_for(ctx),
        health_timeout,
        health_interval,
        sleep,
    )
    record = {
        "component": plan.component,
        "name": plan.name,
        "from": plan.current.version,
        "to": plan.candidate.version,
        "config_key": key,
        "value_before": previous_value,
        "value_after": value,
        "provenance": plan.candidate.provenance,
        "actor": actor,
        "source": source,
        "reason": reason,
        "job": job.id,
        "rollback": plan.is_rollback,
        "license_accepted": bool(plan.needs_license_acceptance and accept_license),
    }
    try:
        entry = workflow.run(change, job)
    except Exception as exc:
        _record(
            ctx,
            {**record, "status": "rolled-back", "error": getattr(exc, "message", str(exc))[:500]},
        )
        raise
    _record(ctx, {**record, "status": "applied", "config_version": entry["version"]})
    _after_apply_cache(ctx, plan)
    if post_update is not None and not ctx.dry_run:
        post_update(ctx, plan, job.log)
    return {
        "ok": True,
        "component": plan.component,
        "from": plan.current.version,
        "to": plan.candidate.version,
        "config_version": entry["version"],
        "change": change.id,
    }


def _current_config_value(ctx: AppContext, key: str) -> Any:
    from local_ai_infra.configstore import get_key  # noqa: PLC0415

    try:
        return get_key(ctx, _escape_key(key))
    except UsageError:
        return None


def _after_apply_cache(ctx: AppContext, plan: UpdatePlan) -> None:
    cache = CheckCache.for_paths(ctx.paths)
    items = cache.load()
    status = items.get(plan.component)
    if status is None:
        return
    applied = plan.candidate.version
    if plan.kind == "models" or plan.is_rollback:
        status.candidates = [] if plan.kind == "models" else status.candidates
    else:
        status.candidates = [
            c for c in status.candidates if version_key(c.version) > version_key(applied)
        ]
    with contextlib.suppress(OSError):
        cache.save(items, checked_at=cache.meta().get("checked_at"))


# -- records and rollback ----------------------------------------------------------------------
def records_file(ctx: AppContext) -> Path:
    return state_dir(ctx.paths) / UPDATES_FILE


def records(ctx: AppContext) -> list[dict[str, Any]]:
    try:
        data = json.loads(records_file(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _record(ctx: AppContext, entry: dict[str, Any]) -> None:
    if ctx.dry_run:
        return
    items = records(ctx)
    items.append({"time": now_iso(), **entry})
    path = records_file(ctx)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        atomic_write(path, json.dumps(items[-MAX_RECORDS:], indent=1).encode(), 0o640)
    except OSError as exc:
        ctx.console.warn(f"cannot write {path}: {exc}")


def plan_rollback(ctx: AppContext, component_id: str) -> UpdatePlan:
    """Plan restoring the pin before the last applied update of ``component_id``."""
    comp = get_component(ctx, component_id)
    applied = [
        r
        for r in records(ctx)
        if r.get("component") == component_id
        and r.get("status") == "applied"
        and not r.get("rollback")
    ]
    if not applied:
        raise UsageError(f"no applied update of {component_id} to roll back")
    last = applied[-1]
    previous = last.get("from")
    value = last.get("value_before")
    pin = value if isinstance(value, dict) else ({"revision": value} if value else {})
    candidate = Candidate(
        component_id,
        str(previous or "packaged pin"),
        title=f"previous pin of {comp.name}",
        provenance=list(last.get("provenance") or []),
        integrity=Integrity(
            "previous-pin", verified=True, notes=["pin recorded before the update"]
        ),
        pin=pin,
        extra={"config_value": value},
    )
    plan = UpdatePlan(
        component=comp.id,
        name=comp.name,
        kind=comp.kind,
        apply_mode=comp.apply_mode,
        current=_safe_current(ctx, comp),
        candidate=candidate,
        config_key=comp.config_key,
        is_rollback=True,
    )
    if comp.apply_mode != "managed":
        plan.blockers.append(f"{comp.name} is not updated by local-ai")
    comp.plan_details(ctx, plan)
    plan.needs_license_acceptance = False
    plan.blockers = [b for b in plan.blockers if "disk space" not in b or plan.kind != "models"]
    plan.rollback = "a failed rollback leaves the current pin in place (same safe apply)"
    return plan


# -- summary --------------------------------------------------------------------------------------
def component_updates_summary(ctx: AppContext) -> dict[str, Any]:
    """Counts for the OS-updates daily report and the dashboard (cache only, no network)::

    {"checked_at": ISO | None, "total": int, "security": int, "license_changes": int,
     "errors": int, "by_kind": {"models": int, ...},
     "items": [{"id", "name", "kind", "current", "latest", "security", "cves",
                "published", "apply_mode"}]}
    """
    meta = CheckCache.for_paths(ctx.paths).meta()
    out: dict[str, Any] = {
        "checked_at": meta.get("checked_at"),
        "total": 0,
        "security": 0,
        "license_changes": 0,
        "errors": 0,
        "by_kind": dict.fromkeys(KINDS, 0),
        "items": [],
    }
    try:
        items = statuses(ctx)
    except (LocalAIError, OSError) as exc:
        out["error"] = exc.message if isinstance(exc, LocalAIError) else str(exc)
        return out
    for status in items:
        if status.error:
            out["errors"] += 1
        latest = status.latest
        if latest is None:
            continue
        security = any(c.security for c in status.candidates)
        out["total"] += 1
        out["by_kind"][status.kind] = out["by_kind"].get(status.kind, 0) + 1
        out["security"] += int(security)
        out["license_changes"] += int(latest.license_changed)
        out["items"].append(
            {
                "id": status.component,
                "name": status.name,
                "kind": status.kind,
                "kind_label": KIND_LABELS.get(status.kind, status.kind),
                "current": status.current.version,
                "latest": latest.version,
                "published": latest.published,
                "security": security,
                "cves": sorted({c for cand in status.candidates for c in cand.cves})[:20],
                "apply_mode": status.apply_mode,
            }
        )
    return out


def stale(ctx: AppContext, now: dt.datetime | None = None) -> bool:
    """True when the last check is older than twice the cache lifetime (or never ran)."""
    meta = CheckCache.for_paths(ctx.paths).meta()
    age = age_hours(meta.get("checked_at"), now)
    return age is None or age > max(48.0, 2 * ctx.settings.components.check.cache_hours)


__all__ = [
    "REGISTRY",
    "ComponentApplyBackend",
    "apply_update",
    "check",
    "component_updates_summary",
    "components",
    "default_post_update",
    "get_component",
    "make_sources",
    "plan_rollback",
    "plan_update",
    "records",
    "registry",
    "stale",
    "statuses",
]
