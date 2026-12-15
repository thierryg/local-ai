"""``local-ai uninstall``: remove what local-ai installed, in reverse order, journaled.

Rules
-----
* Only files the tool created are removed: a file must be listed in
  ``/var/lib/local-ai/managed-files.json`` **and** still have the SHA-256 recorded there. A
  file edited since (or never written by local-ai) is kept and reported, unless ``--force``
  (a backup is still kept in ``/var/backups/local-ai/<op-id>/``).
* Components are removed in the reverse order of installation:
  ``web -> api -> monitoring -> runtime -> tuning``. Units are stopped and disabled
  (``systemctl disable --now``, undo ``enable --now``) before their file is removed, then
  ``systemctl daemon-reload`` runs once.
* Kept by default: models (``--purge-models``), configuration, tokens and state
  (``--purge-config``), backups, the journal, logs, release binaries under
  ``/opt/local-ai`` (not tracked as managed files: reported), the service account and
  distribution packages.
* Tuning is reverted through :func:`local_ai_infra.tuning.revert_optimizations` (recorded
  previous values restored).
* Everything runs in ONE transaction named ``uninstall``: a failure rolls back, and
  ``local-ai rollback <op-id>`` re-installs the removed files afterwards (model files moved
  aside are deleted only after the transaction committed).

Exit codes: 0 OK, 2 USAGE, 6 APPLY (rolled back), 7 ROLLBACK, 12 PERMISSION, 15 ABORTED.
"""

from __future__ import annotations

import fnmatch
import os
import shutil
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.core.transaction import ManagedFiles, Transaction, sha256_file
from local_ai_infra.models.store import ModelLock
from local_ai_infra.runtimes import systemd

COMPONENTS = ("firewall", "web", "api", "monitoring", "runtime", "tuning")
"""Removal order (reverse of installation)."""

CADDY_UNIT = "local-ai-caddy.service"
API_UNIT = "local-ai-api.service"
OLLAMA_UNIT = "ollama.service"


@dataclass(frozen=True)
class ComponentSpec:
    """What belongs to a component. Paths are absolute production paths (globs allowed)."""

    units: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    config: tuple[str, ...] = ()
    """Removed only with ``--purge-config`` (operator data: settings, tokens, accounts)."""
    kept: tuple[str, ...] = ()
    """Not tracked as managed files: reported for manual removal."""


SPECS: dict[str, ComponentSpec] = {
    # objects are found by the firewall backend itself (table, chains, rules, services)
    "firewall": ComponentSpec(kept=("rules of other tools and the firewall manager itself",)),
    "web": ComponentSpec(
        units=(
            "local-ai-cert-check.timer",
            "local-ai-cert-check.service",
            "local-ai-cert-renew.service",
            "local-ai-web.service",
            CADDY_UNIT,
        ),
        files=(
            "/etc/local-ai/caddy/Caddyfile",
            "/etc/polkit-1/rules.d/50-local-ai-web.rules",
        ),
        config=("/etc/local-ai/web.yaml", "/etc/local-ai/web/*", "/etc/local-ai/caddy/tls/*"),
        kept=("/opt/local-ai/caddy", "/var/lib/local-ai-caddy", "/var/lib/local-ai-cert"),
    ),
    "api": ComponentSpec(
        units=(API_UNIT,),
        files=("/etc/local-ai/caddy/conf.d/api-front.caddy",),
        config=("/etc/local-ai/api-front.yaml", "/etc/local-ai/tokens/api-tokens.json"),
    ),
    "monitoring": ComponentSpec(
        units=(
            "local-ai-node-exporter.service",
            "local-ai-smartctl-exporter.service",
            "local-ai-dcgm-exporter.service",
            "local-ai-amd-metrics-exporter.service",
            "local-ai-agent.service",
            "local-ai-prometheus.service",
            "local-ai-alertmanager.service",
            "local-ai-loki.service",
            "local-ai-alloy.service",
            "local-ai-grafana.service",
        ),
        files=("/etc/local-ai/monitoring/*",),
        config=("/etc/local-ai/tokens/grafana-admin", "/etc/local-ai/tokens/monitoring.token"),
        kept=("/opt/local-ai/<component>/ (release archives)", "monitoring databases"),
    ),
    "runtime": ComponentSpec(
        units=("local-ai-llama.service", "local-ai-vllm-*.service"),
        files=(
            "/etc/local-ai/llama.cpp/*",
            "/var/lib/local-ai/runtimes/*",
            "/etc/local-ai/tokens/vllm.env",
            "/etc/systemd/system/ollama.service.d/50-local-ai.conf",
        ),
        kept=("/opt/local-ai/llama.cpp (release binaries)", "container images", "Ollama"),
    ),
    "tuning": ComponentSpec(files=("/var/lib/local-ai/tuning/*",)),
}

# --purge-config with every component: the rest of the operator configuration and state.
PURGE_ALL_CONFIG = ("/etc/local-ai/*", "/var/lib/local-ai/*")
# Never removed by --purge-config (models data, rollback material).
NEVER_PURGED = (
    "/var/lib/local-ai/models/*",
    "/var/lib/local-ai/models.lock",
    "/var/lib/local-ai/catalog/*",
    "/var/lib/local-ai/journal/*",
)
MODELS_DATA = ("/var/lib/local-ai/models.lock", "/var/lib/local-ai/catalog/*")


@dataclass(frozen=True)
class Step:
    component: str
    kind: str  # unit | file | tuning | models | keep | reload
    target: str
    action: str  # remove | disable+remove | revert | keep | reload
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class UninstallReport:
    components: list[str]
    steps: list[Step] = field(default_factory=list)
    op_id: str | None = None
    removed: int = 0
    kept: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "components": self.components,
            "op_id": self.op_id,
            "removed": self.removed,
            "kept": self.kept,
            "steps": [s.to_dict() for s in self.steps],
        }


def resolve_components(requested: Sequence[str]) -> list[str]:
    wanted = set(requested) or {"all"}
    unknown = wanted - set(COMPONENTS) - {"all"}
    if unknown:
        raise UsageError(
            f"unknown component(s): {', '.join(sorted(unknown))}",
            hint=f"choose among: {', '.join((*COMPONENTS, 'all'))}",
        )
    if "all" in wanted:
        return list(COMPONENTS)
    return [c for c in COMPONENTS if c in wanted]


def _rel(ctx: AppContext, path: Path) -> str:
    """Production path of ``path`` (``/etc/...``) whatever ``LOCAL_AI_ROOT`` is."""
    try:
        return "/" + str(path.relative_to(ctx.paths.root))
    except ValueError:
        return str(path)


def _match(prod: str, patterns: Sequence[str]) -> bool:
    return any(prod == p or fnmatch.fnmatchcase(prod, p) for p in patterns)


class Planner:
    """Build the ordered plan from managed-files.json and the component specs."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.managed = ManagedFiles(ctx.paths).load()
        self._claimed: set[str] = set()

    def _owned(self, path: Path) -> tuple[bool, str]:
        """(removable, reason): managed AND unchanged, or --force."""
        recorded = self.managed.get(str(path))
        if recorded is None:
            return False, "not created by local-ai"
        if not path.exists():
            return False, "already absent"
        if sha256_file(path) != recorded and not self.ctx.force:
            return False, "modified since local-ai wrote it (--force removes it, backup kept)"
        return True, ""

    def _files(self, patterns: Sequence[str], *, exclude: Sequence[str] = ()) -> list[Path]:
        found = []
        for name in sorted(self.managed):
            path = Path(name)
            prod = _rel(self.ctx, path)
            if name in self._claimed or not _match(prod, patterns) or _match(prod, exclude):
                continue
            found.append(path)
        return found

    def _file_steps(self, component: str, patterns: Sequence[str], **kw: Any) -> list[Step]:
        steps = []
        for path in self._files(patterns, **kw):
            self._claimed.add(str(path))
            ok, reason = self._owned(path)
            if ok:
                steps.append(Step(component, "file", str(path), "remove"))
            elif reason != "already absent":
                steps.append(Step(component, "keep", str(path), "keep", reason))
        return steps

    def _unit_steps(self, component: str, patterns: Sequence[str]) -> list[Step]:
        steps: list[Step] = []
        units_dir = self.ctx.paths.systemd_units
        if not units_dir.is_dir():
            return steps
        # Timers first: a timer must not start its service while it is being removed.
        found = sorted(units_dir.glob("*.timer")) + sorted(units_dir.glob("*.service"))
        for path in found:
            if not any(fnmatch.fnmatchcase(path.name, p) for p in patterns):
                continue
            self._claimed.add(str(path))
            ok, reason = self._owned(path)
            if ok:
                steps.append(Step(component, "unit", path.name, "disable+remove", str(path)))
            else:
                steps.append(Step(component, "keep", str(path), "keep", reason))
        return steps

    def plan(
        self, components: Sequence[str], *, purge_models: bool, purge_config: bool
    ) -> list[Step]:
        steps: list[Step] = []
        everything = set(components) == set(COMPONENTS)
        for component in components:
            spec = SPECS[component]
            if component == "tuning":
                steps.append(Step("tuning", "tuning", "recorded optimizations", "revert"))
            if component == "firewall":
                steps.append(Step("firewall", "firewall", "local-ai firewall objects", "remove"))
            steps += self._unit_steps(component, spec.units)
            steps += self._file_steps(component, spec.files)
            if component == "runtime" and any(
                s.target.endswith("50-local-ai.conf") and s.kind == "file" for s in steps
            ):
                steps.append(Step("runtime", "reload", OLLAMA_UNIT, "try-restart", "drop-in"))
            if (
                component == "api"
                and "web" not in components
                and any(s.component == "api" and s.kind == "file" for s in steps)
            ):
                steps.append(Step("api", "reload", CADDY_UNIT, "reload-or-restart", "API site"))
            if purge_config:
                steps += self._file_steps(component, spec.config)
            else:
                for path in self._files(spec.config):
                    steps.append(Step(component, "keep", str(path), "keep", "--purge-config"))
            for item in spec.kept:
                steps.append(Step(component, "keep", item, "keep", "not a managed file"))
        if purge_config and everything:
            steps += self._file_steps("config", PURGE_ALL_CONFIG, exclude=NEVER_PURGED)
        if purge_models:
            steps += self._model_steps()
        return steps

    def _model_steps(self) -> list[Step]:
        steps = []
        for entry in ModelLock.load(self.ctx.paths).entries:
            if entry.source == "ollama":
                steps.append(Step("models", "models", entry.repo, "ollama rm", entry.id))
            elif entry.store_path and Path(entry.store_path).exists():
                steps.append(Step("models", "models", entry.store_path, "remove", entry.id))
        steps += self._file_steps("models", MODELS_DATA)
        return steps


TuningRevert = Callable[[AppContext, Transaction], list[str]]


def revert_tuning(ctx: AppContext, tx: Transaction) -> list[str]:
    """Revert every recorded optimization through the tuning module."""
    # Lazy: hardware probing and tuning are heavy and only needed for this step.
    from local_ai_infra.hardware.inventory import collect_inventory  # noqa: PLC0415
    from local_ai_infra.tuning import build_facts, revert_optimizations  # noqa: PLC0415

    facts = build_facts(ctx, collect_inventory(ctx).to_dict())
    reverted: list[str] = revert_optimizations(ctx, tx, facts, ctx.settings)
    return reverted


class Uninstaller:
    def __init__(self, ctx: AppContext, *, tuning_revert: TuningRevert = revert_tuning) -> None:
        self.ctx = ctx
        self.tuning_revert = tuning_revert
        self._trash: list[Path] = []

    def run(
        self, components: Sequence[str], *, purge_models: bool = False, purge_config: bool = False
    ) -> UninstallReport:
        ctx = self.ctx
        names = resolve_components(components)
        report = UninstallReport(names)
        steps = Planner(ctx).plan(names, purge_models=purge_models, purge_config=purge_config)
        report.steps = steps
        ctx.console.table(
            "Uninstall plan (reverse installation order)",
            ("Component", "Kind", "Target", "Action", "Detail"),
            [(s.component, s.kind, s.target, s.action, s.detail) for s in steps],
        )
        actionable = [s for s in steps if s.kind != "keep"]
        report.kept = len(steps) - len(actionable)
        if not actionable:
            ctx.console.ok("nothing to uninstall")
            ctx.console.result(report.to_dict())
            return report
        ctx.require_root("local-ai uninstall")
        ctx.start_operation_log("uninstall")
        if purge_models or purge_config:
            purged = " and ".join(
                p for p, on in (("models", purge_models), ("configuration/tokens", purge_config))
                if on
            )  # fmt: skip
            ctx.confirm(f"PERMANENTLY delete {purged}?", critical=True)
        ctx.confirm(f"Uninstall {', '.join(names)} ({len(actionable)} step(s))?")
        with ctx.transaction("uninstall") as tx:
            report.op_id = tx.op_id
            runner = ctx.cmd

            # A plain function, not a bound method: the journal serializes actions with
            # dataclasses.asdict, which deep-copies callables bound to objects.
            def reload_after_rollback() -> None:
                if runner.which("systemctl") is not None:
                    runner.run(["systemctl", "daemon-reload"], check=False)

            tx.on_rollback("systemctl daemon-reload", reload_after_rollback)
            for step in actionable:
                self._execute(tx, step)
            if any(s.kind == "unit" for s in actionable) or any(
                s.target.endswith(".conf") for s in actionable
            ):
                systemd.daemon_reload(tx)
            for step in actionable:
                if step.kind == "reload":
                    self._reload(tx, step)
            report.removed = sum(1 for s in actionable if s.kind in ("unit", "file", "models"))
        for trash in self._trash:
            shutil.rmtree(trash, ignore_errors=True)
        if not ctx.dry_run:
            ctx.console.ok(f"uninstalled {', '.join(names)} ({report.removed} item(s) removed)")
            ctx.console.info(f"undo with: local-ai rollback {report.op_id}")
        for step in steps:
            if step.kind == "keep" and step.detail == "not a managed file":
                ctx.console.info(f"kept (remove manually if no longer needed): {step.target}")
        ctx.console.result(report.to_dict())
        return report

    def _execute(self, tx: Transaction, step: Step) -> None:
        ctx = self.ctx
        if step.kind == "unit":
            unit = step.target
            if ctx.cmd.which("systemctl") is not None and (
                systemd.is_enabled(ctx, unit) or systemd.is_active(ctx, unit)
            ):
                tx.run(
                    ["systemctl", "disable", "--now", unit],
                    undo=["systemctl", "enable", "--now", unit],
                    description=f"stop and disable {unit}",
                )
            tx.remove_file(Path(step.detail))
        elif step.kind == "file":
            tx.remove_file(Path(step.target))
        elif step.kind == "firewall":
            from local_ai_infra.firewall import remove_firewall_objects  # noqa: PLC0415

            done = remove_firewall_objects(ctx, tx)
            ctx.console.info(f"firewall: {', '.join(done) or 'no local-ai object found'}")
        elif step.kind == "tuning":
            done = self.tuning_revert(ctx, tx)
            ctx.console.info(f"tuning reverted: {', '.join(done) or 'nothing recorded'}")
        elif step.kind == "models":
            self._remove_model(tx, step)

    def _remove_model(self, tx: Transaction, step: Step) -> None:
        ctx = self.ctx
        if step.action == "ollama rm":
            if ctx.cmd.which("ollama") is None:
                ctx.console.warn(f"ollama not found: {step.target} left in Ollama's store")
                return
            tx.run(["ollama", "rm", step.target], undo=["ollama", "pull", step.target],
                   check=False, description=f"ollama rm {step.target}")  # fmt: skip
            return
        source = Path(step.target)
        if ctx.dry_run:
            ctx.console.dry(f"would delete {source}")
            return
        # Moved aside (same filesystem, instant); deleted after the transaction committed.
        trash = ctx.paths.models / ".trash" / tx.op_id
        staged = trash / f"{len(self._trash)}-{source.name}"
        staged.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, staged)
        tx.on_rollback(f"restore {source}", lambda: os.replace(staged, source))
        if trash not in self._trash:
            self._trash.append(trash)
        ctx.console.ok(f"removed {source}")

    def _reload(self, tx: Transaction, step: Step) -> None:
        ctx = self.ctx
        if ctx.cmd.which("systemctl") is None:
            return
        if step.target == CADDY_UNIT and not systemd.unit_path(ctx, CADDY_UNIT).exists():
            return
        tx.run(["systemctl", step.action, step.target], check=False,
               description=f"{step.action} {step.target}")  # fmt: skip


def run_uninstall(
    ctx: AppContext,
    components: Sequence[str],
    *,
    purge_models: bool = False,
    purge_config: bool = False,
) -> UninstallReport:
    return Uninstaller(ctx).run(components, purge_models=purge_models, purge_config=purge_config)


__all__ = ["COMPONENTS", "Planner", "Step", "UninstallReport", "Uninstaller", "run_uninstall"]
