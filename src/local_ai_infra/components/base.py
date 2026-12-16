"""Common interface of an updatable component (Strategy) and shared helpers.

Life cycle of an update (driven by :mod:`local_ai_infra.components.updates`)::

    current(ctx) -> check(ctx, sources) -> [Candidate]       read-only, cached
    plan_update(ctx, candidate) -> UpdatePlan                 no network (cache data)
    stage(ctx, plan)                                          before the transaction
                                                              (model download, Ollama tag backup)
    configstore.ApplyWorkflow:                                one journaled transaction
        config.yaml gets the new pin (history: actor, source, reason, diff old -> new)
        apply_update(ctx, tx, plan)                           install, restart
        healthy(ctx, plan) until the timeout                  health + /v1/models probes
        failure -> transaction rollback + restore(ctx, plan)  previous pin, restarted
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.model import Candidate, Current, Integrity, UpdatePlan

if TYPE_CHECKING:
    from local_ai_infra.components.sources import Release, Sources
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.settings import Settings

GIB = 1024**3


def today() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")


def free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def with_settings(ctx: AppContext, settings: Settings) -> AppContext:
    """Copy of ``ctx`` whose settings are ``settings`` (same console, runner, paths)."""
    sub = dataclasses.replace(ctx)
    sub.__dict__["settings"] = settings
    return sub


def unit_active(ctx: AppContext, unit: str) -> bool:
    return ctx.cmd.run(["systemctl", "is-active", "--quiet", unit], mutating=False, check=False).ok


def unit_installed(ctx: AppContext, unit: str) -> bool:
    return (ctx.paths.systemd_units / unit).exists()


class Component(ABC):
    """One updatable component. Subclasses are small adapters over existing installers."""

    id: str
    name: str
    kind: str
    apply_mode: str = "managed"
    pin_key: str | None = None
    """Key of ``components.pins`` (``None`` for models and advisory components)."""
    integrity_note: str = ""
    """What the upstream project publishes besides the digest we pin (shown in the UI)."""

    # -- read-only ------------------------------------------------------------------------
    @abstractmethod
    def current(self, ctx: AppContext) -> Current: ...

    @abstractmethod
    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]: ...

    def installed(self, ctx: AppContext) -> bool:
        return True

    @property
    def config_key(self) -> str | None:
        return f"components.pins.{self.pin_key}" if self.pin_key else None

    def config_value(self, plan: UpdatePlan) -> Any:
        return plan.candidate.pin

    # -- planning ---------------------------------------------------------------------------
    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:  # noqa: B027
        """Fill ``restarts``, ``disk``, ``steps``, ``rollback``, ``warnings``, ``blockers``."""

    # -- applying ---------------------------------------------------------------------------
    def stage(self, ctx: AppContext, plan: UpdatePlan, log: Any) -> None:  # noqa: B027
        """Work done before the transaction (nothing by default)."""

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        """Install and restart inside ``tx`` (config.yaml already holds the new pin)."""
        if self.apply_mode != "managed":
            raise NotImplementedError(f"{self.name} is updated by the operator")

    def healthy(self, ctx: AppContext, plan: UpdatePlan) -> bool:
        return True

    def restore(self, ctx: AppContext, plan: UpdatePlan) -> None:
        """After the transaction restored the files: restart on the previous pin."""
        for unit in plan.restarts:
            ctx.cmd.run(["systemctl", "daemon-reload"], check=False)
            ctx.cmd.run(["systemctl", "restart", unit], check=False)


def candidate_from_release(
    component: str,
    release: Release,
    *,
    pin: dict[str, Any],
    integrity: Integrity,
    extra_notes: str = "",
) -> Candidate:
    """Candidate built from a GitHub release (notes analysed for security and breaking hints)."""
    from local_ai_infra.components.sources import analyze_notes  # noqa: PLC0415

    notes = (release.body or "") + ("\n\n" + extra_notes if extra_notes else "")
    analysis = analyze_notes(notes)
    return Candidate(
        component=component,
        version=release.version,
        published=release.published,
        title=release.name,
        provenance=[release.url, release.api_url],
        integrity=integrity,
        changelog_url=release.url,
        changelog=notes,
        security=analysis.security,
        cves=list(analysis.cves),
        breaking=list(analysis.breaking),
        prerelease=release.prerelease,
        pin=pin,
    )


def newer_releases(
    releases: list[Release], current: str | None, *, prereleases: bool, limit: int = 3
) -> list[Release]:
    from local_ai_infra.components.sources import is_prerelease_tag, newer, version_key  # noqa: PLC0415

    out = [
        r
        for r in releases
        if newer(r.version, current)
        and (prereleases or not (r.prerelease or is_prerelease_tag(r.tag)))
    ]
    out.sort(key=lambda r: version_key(r.version), reverse=True)
    return out[:limit]


__all__ = [
    "GIB",
    "Component",
    "candidate_from_release",
    "free_bytes",
    "newer_releases",
    "today",
    "unit_active",
    "unit_installed",
    "with_settings",
]
