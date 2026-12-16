"""``local-ai uninstall``: remove what local-ai installed, in reverse order, journaled.

Rules
-----
* Only files the tool created are removed: a file must be listed in
  ``/var/lib/local-ai/managed-files.json`` **and** still have the SHA-256 recorded there. A
  file edited since (or never written by local-ai) is kept and reported, unless ``--force``
  (a backup is still kept in ``/var/backups/local-ai/<op-id>/``).
* Components are removed in the reverse order of installation:
  ``firewall -> chat -> security -> updates -> components -> web -> api -> monitoring ->
  runtime -> tuning``. Units are stopped and disabled (``systemctl disable --now``, undo
  ``enable --now``) before their file is removed, then ``systemctl daemon-reload`` runs once.
* Kept by default: models (``--purge-models``), configuration, tokens and state
  (``--purge-config``), backups, the journal, logs, release binaries under
  ``/opt/local-ai`` (not tracked as managed files: reported), the service account and
  distribution packages.
* The web chat (``chat``) is removed by :func:`local_ai_infra.webchat.deploy.uninstall_chat`:
  front end (units, containers, images), ``local-ai-chat.service``, the Caddy chat site (then
  a Caddy reload), the chat gateway token (revoked). Its data (history, third-party
  databases, session key) is deleted unless ``--keep-data``; the chat accounts
  (``/etc/local-ai/chat/users.json``) are kept unless ``--purge-config``. In the same
  transaction ``chat.enabled`` is set to ``false`` in ``config.yaml`` (line edited in place:
  comments, other keys and mode kept), so a later ``install`` does not reinstall the chat;
  a config.yaml edited since local-ai wrote it is left alone unless ``--force``.
* Automatic OS updates (``updates``) are removed by
  :func:`local_ai_infra.updates.config.uninstall_updates`: ``local-ai-update*`` units and the
  native drop-ins are removed, and the distribution's own update timers that the installer
  disabled (``dnf-automatic``...) are re-enabled. History and ``updates.yaml`` are kept
  (``--purge-config`` removes ``updates.yaml``).
* Tuning is reverted through :func:`local_ai_infra.tuning.revert_optimizations` (recorded
  previous values restored).
* Everything runs in ONE transaction named ``uninstall``: a failure rolls back, and
  ``local-ai rollback <op-id>`` re-installs the removed files afterwards (model files moved
  aside are deleted only after the transaction committed).

Exit codes: 0 OK, 2 USAGE, 6 APPLY (rolled back), 7 ROLLBACK, 12 PERMISSION, 15 ABORTED.
"""

from __future__ import annotations

import fnmatch
import importlib
import os
import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.core.transaction import ManagedFiles, Transaction, sha256_file
from local_ai_infra.models.store import ModelLock
from local_ai_infra.runtimes import systemd

COMPONENTS = (
    "firewall", "chat", "security", "updates", "components", "web", "api", "monitoring",
    "runtime", "tuning",
)  # fmt: skip
"""Removal order (reverse of installation)."""

CADDY_UNIT = "local-ai-caddy.service"
API_UNIT = "local-ai-api.service"
OLLAMA_UNIT = "ollama.service"
CHAT_UNIT = "local-ai-chat.service"
CHAT_MODULE = "local_ai_infra.webchat.deploy"
UPDATES_MODULE = "local_ai_infra.updates.config"
LOCAL_CA_MODULE = "local_ai_infra.services.localca"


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
    # units, containers, Caddy site and gateway token: webchat.deploy.uninstall_chat
    "chat": ComponentSpec(
        config=("/etc/local-ai/chat/*",),
        kept=("the chat: section of config.yaml (only chat.enabled is set to false)",),
    ),
    # scheduled vulnerability scan (services/scantimer.py); reports and alert state are kept
    "security": ComponentSpec(
        units=("local-ai-security-scan.timer", "local-ai-security-scan.service"),
        kept=(
            "/var/lib/local-ai/security (scan reports, CVE alert state)",
            "/var/cache/local-ai/security (feed cache)",
        ),
    ),
    # units, drop-ins and native timers: updates.config.uninstall_updates; history is kept
    "updates": ComponentSpec(
        config=("/etc/local-ai/updates.yaml",),
        kept=("/var/lib/local-ai/updates (update reports, state)",),
    ),
    # model/component update units (components/timer.py); history and pins are kept
    "components": ComponentSpec(
        units=(
            "local-ai-component-check.timer",
            "local-ai-component-check.service",
            "local-ai-component-update.service",
        ),
        kept=(
            "/var/lib/local-ai/components (updates.json history, check cache)",
            "/var/lib/local-ai-components (results of the console's update requests)",
            "components.pins / components.model_revisions in config.yaml",
        ),
    ),
    "web": ComponentSpec(
        units=(
            "local-ai-cert-check.timer",
            "local-ai-cert-check.service",
            "local-ai-cert-renew.service",
            "local-ai-time-apply.service",
            "local-ai-web.service",
            CADDY_UNIT,
        ),
        files=(
            "/etc/local-ai/caddy/Caddyfile",
            "/etc/polkit-1/rules.d/50-local-ai-web.rules",
        ),
        config=("/etc/local-ai/web.yaml", "/etc/local-ai/web/*", "/etc/local-ai/caddy/tls/*"),
        kept=(
            "/opt/local-ai/caddy",
            "/var/lib/local-ai-caddy",
            "/var/lib/local-ai-cert",
            "/var/lib/local-ai-time (results of the console's date and time requests)",
        ),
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
    # unit | file | tuning | models | keep | reload | firewall | chat | config | updates | localca
    kind: str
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

    def _chat_installed(self) -> bool:
        p = self.ctx.paths
        return any(
            path.exists()
            for path in (
                p.systemd_units / CHAT_UNIT,
                p.etc / "caddy/conf.d/chat.caddy",
                p.state / "chat/deployed.json",
            )
        )

    def _chat_steps(self, keep_data: bool) -> list[Step]:
        if not self._chat_installed():
            return []
        try:
            importlib.import_module(CHAT_MODULE)
        except ImportError as exc:
            return [Step("chat", "keep", "web chat", "keep", f"module unavailable ({exc})")]
        detail = "data kept (--keep-data)" if keep_data else "history and front-end data deleted"
        return [Step("chat", "chat", "web chat (units, containers, site, gateway token)",
                     "remove", detail)]  # fmt: skip

    def _chat_config_steps(self) -> list[Step]:
        """``chat.enabled: false`` in config.yaml, so a later ``install`` does not reinstall
        the chat. Only a file local-ai wrote and nobody edited since (or ``--force``)."""
        path = self.ctx.paths.config_file
        if not path.is_file():
            return []
        try:
            text = path.read_text(encoding="utf-8")
            data = yaml.safe_load(text) or {}
        except (OSError, yaml.YAMLError) as exc:
            return [Step("chat", "keep", str(path), "keep", f"unreadable ({exc})")]
        section = data.get("chat") if isinstance(data, dict) else None
        if not (isinstance(section, dict) and section.get("enabled") is True):
            return []
        recorded = self.managed.get(str(path))
        if not self.ctx.force and (recorded is None or sha256_file(path) != recorded):
            origin = "not created by local-ai" if recorded is None else "modified since"
            return [Step("chat", "keep", str(path), "keep",
                         f"{origin}: set chat.enabled: false by hand (or --force)")]  # fmt: skip
        return [Step("chat", "config", str(path), "set chat.enabled: false",
                     "a later install does not reinstall the chat")]  # fmt: skip

    def _updates_steps(self) -> list[Step]:
        """One step when the updates module is installed and something of it is present."""
        try:
            module: Any = importlib.import_module(UPDATES_MODULE)
        except ImportError:
            return []
        units = self.ctx.paths.systemd_units
        if not any((units / name).exists() for name in module.UNITS):
            return []
        detail = "native update timers disabled by the installer are restored"
        return [Step("updates", "updates", "local-ai-update.timer and drop-ins", "remove", detail)]

    def _local_ca_steps(self) -> list[Step]:
        """The public copy of Caddy's local CA (re-created by ``local-ai web setup``)."""
        try:
            module: Any = importlib.import_module(LOCAL_CA_MODULE)
        except ImportError:
            return []
        path = module.local_ca_path(self.ctx.paths)
        if not path.exists():
            return []
        return [Step("web", "localca", str(path), "remove", "public copy of Caddy's local CA")]

    def plan(
        self,
        components: Sequence[str],
        *,
        purge_models: bool,
        purge_config: bool,
        keep_data: bool = False,
    ) -> list[Step]:
        steps: list[Step] = []
        everything = set(components) == set(COMPONENTS)
        for component in components:
            spec = SPECS[component]
            if component == "tuning":
                steps.append(Step("tuning", "tuning", "recorded optimizations", "revert"))
            if component == "firewall":
                steps.append(Step("firewall", "firewall", "local-ai firewall objects", "remove"))
            if component == "updates":
                steps += self._updates_steps()
            if component == "web":
                steps += self._local_ca_steps()
            if component == "chat":
                steps += self._chat_steps(keep_data)
                if not (purge_config and everything):  # else config.yaml itself is removed
                    steps += self._chat_config_steps()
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


_CHAT_BLOCK = re.compile(r"^chat:[ \t]*(?:#.*)?$")
_CHAT_ENABLED = re.compile(r"^(?P<indent>[ \t]+)enabled:[ \t]*(?:true|True|TRUE|yes|on)\b")


def disable_chat(text: str) -> str:
    """``chat.enabled: false`` in a config.yaml text, keeping comments, order and layout.

    Edits the ``enabled:`` line of the top-level block ``chat:`` in place; other layouts
    (flow style ``chat: {enabled: true}``...) are re-serialized as a fallback."""
    lines = text.splitlines(keepends=True)
    in_chat, indent = False, None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line[0].isspace():
            in_chat, indent = _CHAT_BLOCK.match(line) is not None, None
            continue
        if not in_chat:
            continue
        current = len(line) - len(line.lstrip())
        indent = current if indent is None else indent
        match = _CHAT_ENABLED.match(line)
        if current == indent and match:
            end = match.end()
            lines[i] = f"{match['indent']}enabled: false{line[end:]}"
            edited = "".join(lines)
            if (yaml.safe_load(edited) or {}).get("chat", {}).get("enabled") is False:
                return edited
            break
    data = yaml.safe_load(text) or {}
    data.setdefault("chat", {})["enabled"] = False
    return yaml.safe_dump(data, sort_keys=False)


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
        self.keep_data = False

    def run(
        self,
        components: Sequence[str],
        *,
        purge_models: bool = False,
        purge_config: bool = False,
        keep_data: bool = False,
    ) -> UninstallReport:
        ctx = self.ctx
        names = resolve_components(components)
        report = UninstallReport(names)
        self.keep_data = keep_data
        steps = Planner(ctx).plan(
            names, purge_models=purge_models, purge_config=purge_config, keep_data=keep_data
        )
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
            report.removed = sum(
                1
                for s in actionable
                if s.kind in ("unit", "file", "models", "chat", "updates", "localca")
            )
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
        elif step.kind == "chat":
            deploy: Any = importlib.import_module(CHAT_MODULE)
            deploy.uninstall_chat(ctx, tx, keep_data=self.keep_data)
        elif step.kind == "config":
            path = Path(step.target)
            text = path.read_text(encoding="utf-8")
            mode = path.stat().st_mode & 0o777
            tx.write_file(path, disable_chat(text).encode(), mode=mode)
        elif step.kind == "localca":
            if not ctx.dry_run:
                localca: Any = importlib.import_module(LOCAL_CA_MODULE)
                localca.remove_local_ca(ctx.paths)
        elif step.kind == "updates":
            updates: Any = importlib.import_module(UPDATES_MODULE)
            done = updates.uninstall_updates(ctx, tx)
            ctx.console.info(f"automatic updates: {', '.join(done) or 'nothing to remove'}")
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
    keep_data: bool = False,
) -> UninstallReport:
    return Uninstaller(ctx).run(
        components, purge_models=purge_models, purge_config=purge_config, keep_data=keep_data
    )


__all__ = ["COMPONENTS", "Planner", "Step", "UninstallReport", "Uninstaller", "run_uninstall"]
