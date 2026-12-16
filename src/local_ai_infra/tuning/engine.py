"""Evaluation, selection, application, verification and revert of optimizations.

Chain of evaluation: every registered strategy is instantiated against the same facts, asked
``applies_when``; applicable ones become :class:`Proposal` (with their plan and current state),
the others are reported as :class:`Skipped` with the reason. Selection is by risk profile:

* ``safe``: low-risk items (the default),
* ``balanced``: low + medium,
* ``max``: low + medium + high.

Security-weakening tuning is not in the registry at all, so no profile can include it.
Applied items and the previous live values needed to restore them are recorded in
``/var/lib/local-ai/tuning/applied.json`` (written through the transaction).
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import AbortedError, ConfigError, UsageError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.settings import Settings
from local_ai_infra.tuning import advice as _advice  # noqa: F401 - registers strategies
from local_ai_infra.tuning import host as _host  # noqa: F401 - registers strategies
from local_ai_infra.tuning.base import (
    PROFILES,
    REGISTRY,
    RISK_ORDER,
    CheckResult,
    Optimization,
    Risk,
)
from local_ai_infra.tuning.facts import HostFacts, probe_host_state

STATE_SCHEMA = 1


@dataclass(frozen=True)
class Proposal:
    optimization_id: str
    title: str
    category: str
    risk: str
    default_selected: bool
    """Selected by the ``safe`` profile (low risk, actionable, not already applied)."""
    already_applied: bool
    reason: str
    """Why it applies on this host (detected facts)."""
    plan_lines: tuple[str, ...]
    requires_reboot: bool
    advisory: bool = False
    requires_root: bool = True
    impact: str = ""
    metric: str = ""
    rationale: str = ""
    reversibility: str = ""
    persistence: str = ""
    source: str = ""
    state_detail: str = ""
    optimization: Optimization | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.optimization_id,
            "title": self.title,
            "category": self.category,
            "risk": self.risk,
            "default_selected": self.default_selected,
            "already_applied": self.already_applied,
            "advisory": self.advisory,
            "reason": self.reason,
            "plan": list(self.plan_lines),
            "requires_reboot": self.requires_reboot,
            "requires_root": self.requires_root,
            "impact": self.impact,
            "metric": self.metric,
            "reversibility": self.reversibility,
            "persistence": self.persistence,
            "source": self.source,
            "state": self.state_detail,
        }


@dataclass(frozen=True)
class Skipped:
    optimization_id: str
    title: str
    category: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.optimization_id,
            "title": self.title,
            "category": self.category,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Evaluation:
    facts: HostFacts
    proposals: list[Proposal]
    skipped: list[Skipped]


def build_facts(ctx: AppContext, inventory: Mapping[str, Any] | None) -> HostFacts:
    facts = HostFacts.from_inventory_dict(inventory)
    return facts.with_state(probe_host_state(ctx, facts))


def evaluate(
    ctx: AppContext,
    inventory: Mapping[str, Any] | None,
    settings: Settings,
    selected_models: Iterable[Any] | None = None,
    *,
    facts: HostFacts | None = None,
) -> Evaluation:
    """Evaluate every registered optimization against the host (read-only)."""
    del selected_models  # host optimizations do not depend on models (see runtime profile)
    facts = facts if facts is not None else build_facts(ctx, inventory)
    proposals: list[Proposal] = []
    skipped: list[Skipped] = []
    for cls in REGISTRY:
        opt = cls(facts, settings)
        verdict = opt.applies_when(facts)
        if not verdict.ok:
            skipped.append(Skipped(cls.id, cls.title, cls.category.value, verdict.reason))
            continue
        state = opt.current_state(ctx)
        applied = state.applied is True and not opt.advisory
        proposals.append(
            Proposal(
                optimization_id=cls.id,
                title=cls.title,
                category=cls.category.value,
                risk=opt.risk.value,
                default_selected=(not opt.advisory and not applied and opt.risk is Risk.LOW),
                already_applied=applied,
                reason=verdict.reason,
                plan_lines=tuple(opt.plan()),
                requires_reboot=cls.requires_reboot,
                advisory=cls.advisory,
                requires_root=cls.requires_root,
                impact=cls.impact.summary,
                metric=cls.impact.metric,
                rationale=cls.rationale,
                reversibility=cls.reversibility,
                persistence=cls.persistence,
                source=cls.source,
                state_detail=state.detail,
                optimization=opt,
            )
        )
    return Evaluation(facts, proposals, skipped)


def evaluate_optimizations(
    ctx: AppContext,
    inventory_dict: Mapping[str, Any] | None,
    settings: Settings,
    selected_models: Iterable[Any] | None = None,
) -> list[Proposal]:
    """Applicable proposals (actionable and advice) for this host."""
    return evaluate(ctx, inventory_dict, settings, selected_models).proposals


# -- selection ---------------------------------------------------------------------------------


def profile_default(proposal: Proposal, profile: str) -> bool:
    if proposal.advisory or proposal.already_applied:
        return False
    return RISK_ORDER[Risk(proposal.risk)] <= RISK_ORDER[PROFILES[profile]]


def select_optimizations(
    ctx: AppContext,
    proposals: Sequence[Proposal],
    *,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    profile: str = "safe",
) -> list[Proposal]:
    """Choose what to apply: profile defaults, then ``include``/``exclude``, then (when
    interactive) a numbered checklist. Advice items are never selected."""
    if profile not in PROFILES:
        raise UsageError(
            f"unknown tuning profile {profile!r}", hint=f"choose one of: {', '.join(PROFILES)}"
        )
    by_id = {p.optimization_id: p for p in proposals}
    for opt_id in [*(include or []), *(exclude or [])]:
        if opt_id not in by_id:
            known = REGISTRY.get(opt_id) is not None
            raise UsageError(
                f"optimization {opt_id!r} is "
                + ("not applicable on this host" if known else "unknown"),
                hint="see 'local-ai tune plan' for applicable ids",
            )
        if by_id[opt_id].advisory and opt_id in (include or []):
            raise UsageError(f"{opt_id} is advice only and cannot be applied")
    chosen = {p.optimization_id for p in proposals if profile_default(p, profile)}
    chosen |= {i for i in include or [] if not by_id[i].already_applied}
    chosen -= set(exclude or [])
    actionable = [p for p in proposals if not p.advisory]
    if ctx.interactive and not ctx.console.json_mode and not ctx.assume_yes and actionable:
        chosen = _checklist(ctx, actionable, chosen, profile)
    return [p for p in proposals if p.optimization_id in chosen]


def _checklist(
    ctx: AppContext, items: Sequence[Proposal], chosen: set[str], profile: str
) -> set[str]:
    defaults = {p.optimization_id for p in items if profile_default(p, profile)}
    current = set(chosen)
    while True:
        rows = [
            (
                str(n),
                "x" if p.optimization_id in current else " ",
                p.optimization_id,
                p.risk,
                "applied" if p.already_applied else "-",
                p.title,
            )
            for n, p in enumerate(items, 1)
        ]
        ctx.console.table(
            f"Optimizations (profile {profile})", ("#", "sel", "id", "risk", "state", "title"), rows
        )
        ctx.console.rich.print(
            "[info]?[/info] numbers toggle (e.g. '1 3'), 'a' = profile defaults, "
            "'n' = none, Enter = apply selection, 'q' = abort: ",
            end="",
        )
        answer = sys.stdin.readline().strip().lower()
        if answer == "":
            return current
        if answer == "q":
            raise AbortedError("tuning aborted by operator")
        if answer == "a":
            return defaults
        if answer == "n":
            current = set()
            continue
        for token in answer.replace(",", " ").split():
            if token.isdigit() and 1 <= int(token) <= len(items):
                opt_id = items[int(token) - 1].optimization_id
                current ^= {opt_id}
            else:
                ctx.console.warn(f"ignored: {token!r}")


# -- state file ------------------------------------------------------------------------------


def state_path(ctx: AppContext) -> Path:
    return ctx.paths.state / "tuning" / "applied.json"


def load_state(ctx: AppContext) -> dict[str, dict[str, Any]]:
    path = state_path(ctx)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(
            f"cannot read {path}: {exc}",
            hint="inspect the file; 'local-ai tune revert --all' removes every "
            "local-ai tuning file regardless of this record",
        ) from exc
    applied = data.get("applied") if isinstance(data, dict) else None
    return applied if isinstance(applied, dict) else {}


def _write_state(ctx: AppContext, tx: Transaction, applied: Mapping[str, Any]) -> None:
    path = state_path(ctx)
    if not applied:
        tx.remove_file(path)
        return
    tx.mkdir(path.parent, mode=0o750)
    payload = {"schema": STATE_SCHEMA, "applied": dict(applied)}
    # inherit_owner: the directory is root:<service group> 0750, the console reads the file.
    tx.write_file(
        path,
        (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode(),
        mode=0o640,
        inherit_owner=True,
    )


# -- apply / verify / status / revert ----------------------------------------------------------


def apply_optimizations(ctx: AppContext, tx: Transaction, selected: Sequence[Proposal]) -> None:
    """Apply ``selected`` through ``tx`` and record them (with previous values)."""
    record = load_state(ctx)
    changed = False
    for proposal in selected:
        opt = proposal.optimization
        if opt is None or proposal.advisory:
            continue
        if proposal.already_applied:
            ctx.console.skip(f"{proposal.optimization_id}: already applied")
            continue
        ctx.console.step(f"{proposal.optimization_id}: {proposal.title}")
        previous = dict(opt.apply(ctx, tx))
        entry = record.get(proposal.optimization_id)
        if entry is None:  # keep the original values when re-applying
            record[proposal.optimization_id] = {
                "previous": previous,
                "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        changed = True
    if changed:
        _write_state(ctx, tx, record)


def verify_optimizations(ctx: AppContext, selected: Sequence[Proposal]) -> list[CheckResult]:
    return [
        p.optimization.verify(ctx)
        for p in selected
        if p.optimization is not None and not p.advisory
    ]


@dataclass(frozen=True)
class StatusRow:
    optimization_id: str
    title: str
    status: str
    """``applied``, ``drifted``, ``not applied``, ``in effect (not by local-ai)``, ``unknown``
    (recorded but undetectable) or ``n/a`` (not detectable on this host)."""
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.optimization_id,
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
        }


def tuning_status(ctx: AppContext, facts: HostFacts, settings: Settings) -> list[StatusRow]:
    record = load_state(ctx)
    rows: list[StatusRow] = []
    for cls in REGISTRY:
        if cls.advisory:
            continue
        opt = cls(facts, settings)
        state = opt.current_state(ctx)
        recorded = cls.id in record
        if recorded and state.applied is True:
            status = "applied"
        elif recorded and state.applied is False:
            status = "drifted"
        elif recorded:
            status = "unknown"
        elif state.applied is True:
            status = "in effect (not by local-ai)"
        elif state.applied is None:
            status = "n/a"
        else:
            status = "not applied"
        rows.append(StatusRow(cls.id, cls.title, status, state.detail))
    return rows


def revert_optimizations(
    ctx: AppContext,
    tx: Transaction,
    facts: HostFacts,
    settings: Settings,
    *,
    ids: Sequence[str] | None = None,
    everything: bool = False,
) -> list[str]:
    """Revert recorded optimizations (or every actionable one with ``everything``)."""
    record = load_state(ctx)
    targets = [c.id for c in REGISTRY if not c.advisory] if everything else list(record)
    if ids:
        unknown = [i for i in ids if REGISTRY.get(i) is None]
        if unknown:
            raise UsageError(f"unknown optimization id(s): {', '.join(unknown)}")
        targets = [t for t in targets if t in ids]
    reverted: list[str] = []
    for opt_id in reversed(targets):
        cls = REGISTRY.get(opt_id)
        if cls is None:
            ctx.console.warn(f"{opt_id}: no longer known, record kept")
            continue
        entry = record.get(opt_id, {})
        previous = entry.get("previous", {}) if isinstance(entry, dict) else {}
        ctx.console.step(f"revert {opt_id}")
        cls(facts, settings).revert(ctx, tx, {str(k): str(v) for k, v in previous.items()})
        record.pop(opt_id, None)
        reverted.append(opt_id)
    if reverted and state_path(ctx).exists():
        _write_state(ctx, tx, record)
    return reverted
