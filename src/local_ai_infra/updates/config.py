# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""Installer API of the updates subsystem: plan, apply, verify, uninstall.

Used by ``local-ai install``/``uninstall`` (installer agent), by ``local-ai updates
configure`` and by the console bridge (``local-ai-update-config.service``)::

    plan = plan_updates(ctx, settings)          # read-only
    with ctx.transaction("updates") as tx:
        apply_updates_config(ctx, tx, plan)     # journaled, rolled back on failure
    problems = verify_updates(ctx)              # [] = OK
    with ctx.transaction("uninstall") as tx:
        uninstall_updates(ctx, tx)              # restores the native schedulers and locks

Single source of scheduling: ``local-ai-update.timer``. Native timers that were enabled
(``dnf-automatic*.timer``, ``dnf5-automatic.timer``, ``os-update.timer``) are disabled and
recorded in ``state.json`` (``native_timers_disabled``); uninstall re-enables exactly those.
On Debian/Ubuntu ``apt-daily(-upgrade).timer`` stay enabled (index refresh, autoclean): our
drop-in sets ``APT::Periodic::Unattended-Upgrade "0"`` so they no longer install; removing
the drop-in restores the distribution behavior.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from local_ai_infra.settings.updates import UpdatesSettings, load_updates_settings
from local_ai_infra.updates import store
from local_ai_infra.updates.backends import Backend, Mechanism, ZypperBackend, backend_for

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.settings import Settings

UPDATE_UNIT = "local-ai-update.service"
UPDATE_TIMER = "local-ai-update.timer"
CONFIG_UNIT = "local-ai-update-config.service"
UNITS = (UPDATE_UNIT, UPDATE_TIMER, CONFIG_UNIT)
_TEMPLATE_PYTHON = "/opt/local-ai/venv/bin/python"

Kind = Literal["package", "file", "remove-file", "timer", "native-timer", "lock", "unlock"]


@dataclass(frozen=True)
class PlannedChange:
    kind: Kind
    target: str
    description: str
    content: str | None = None
    mode: int = 0o644
    argv: tuple[tuple[str, ...], ...] = ()
    undo: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "description": self.description,
            "argv": [list(a) for a in self.argv],
        }


def effective_settings(ctx: AppContext) -> UpdatesSettings:
    base = getattr(ctx.settings, "updates", None)
    return load_updates_settings(ctx.paths.etc, base.model_dump() if base is not None else None)


def _settings_of(ctx: AppContext, settings: UpdatesSettings | Settings | None) -> UpdatesSettings:
    if settings is None:
        return effective_settings(ctx)
    if isinstance(settings, UpdatesSettings):
        return settings
    return settings.updates


# -- unit rendering ----------------------------------------------------------------------------
def _template(name: str) -> str:
    from local_ai_infra.runtimes import systemd

    return (systemd.templates_dir() / name).read_text(encoding="utf-8")


def render_service(name: str, *, python: str | None = None) -> str:
    from local_ai_infra.runtimes import systemd

    exe = systemd.safe_token(python or sys.executable, "python interpreter")
    return _template(name).replace(_TEMPLATE_PYTHON, exe)


def render_timer(settings: UpdatesSettings) -> str:
    text = _template(UPDATE_TIMER)
    text = re.sub(r"(?m)^OnCalendar=.*$", f"OnCalendar=*-*-* {settings.schedule}:00", text)
    return re.sub(
        r"(?m)^RandomizedDelaySec=.*$",
        f"RandomizedDelaySec={settings.random_delay_minutes}min",
        text,
    )


def unit_files(settings: UpdatesSettings, *, python: str | None = None) -> dict[str, str]:
    return {
        UPDATE_UNIT: render_service(UPDATE_UNIT, python=python),
        UPDATE_TIMER: render_timer(settings),
        CONFIG_UNIT: render_service(CONFIG_UNIT, python=python),
    }


# -- helpers ------------------------------------------------------------------------------------
def _enabled(ctx: AppContext, unit: str) -> bool:
    result = ctx.cmd.run(["systemctl", "is-enabled", "--quiet", unit], mutating=False, check=False)
    return result.ok


def _unit_known(ctx: AppContext, unit: str) -> bool:
    result = ctx.cmd.run(
        ["systemctl", "list-unit-files", "--no-legend", unit], mutating=False, check=False
    )
    return result.ok and unit in result.stdout


# -- plan ---------------------------------------------------------------------------------------
def plan_updates(
    ctx: AppContext,
    settings: UpdatesSettings | Settings | None = None,
    *,
    backend: Backend | None = None,
    packages: bool = True,
) -> list[PlannedChange]:
    """Read-only list of changes that make the host match ``settings``."""
    policy = _settings_of(ctx, settings)
    backend = backend or backend_for(ctx)
    plan: list[PlannedChange] = []
    if backend.mechanism is Mechanism.DETECT_ONLY:
        return plan  # nothing to schedule: documented native alternatives only
    if packages and backend.package and not backend.tool_installed():
        plan.append(
            PlannedChange(
                "package",
                backend.package,
                f"install {backend.package} (native update mechanism)",
                argv=tuple(tuple(a) for a in backend.install_argv()),
            )
        )
    wanted = {cf.path: cf for cf in backend.config_files(policy)}
    for path, cf in wanted.items():
        plan.append(PlannedChange("file", path, f"write {path}", content=cf.content, mode=cf.mode))
    for path in backend.managed_paths():
        if path not in wanted and ctx.paths.host(path).exists():
            plan.append(PlannedChange("remove-file", path, f"remove {path} (no longer needed)"))
    for name, text in unit_files(policy).items():
        path = str(Path("/etc/systemd/system") / name)
        plan.append(PlannedChange("file", path, f"write {path}", content=text))
    if policy.mode == "off":
        plan.append(
            PlannedChange(
                "timer", UPDATE_TIMER, f"disable {UPDATE_TIMER}", details={"enable": False}
            )
        )
    else:
        plan.append(
            PlannedChange("timer", UPDATE_TIMER, f"enable {UPDATE_TIMER}", details={"enable": True})
        )
    for timer in backend.native_timers:
        if _enabled(ctx, timer):
            plan.append(
                PlannedChange(
                    "native-timer",
                    timer,
                    f"disable {timer} (local-ai-update.timer is the single scheduler; "
                    "restored on uninstall)",
                )
            )
    if isinstance(backend, ZypperBackend):
        current = set(backend.current_locks())
        wanted_locks = backend.holds(policy)
        for pattern in wanted_locks:
            if pattern not in current:
                plan.append(PlannedChange("lock", pattern, f"zypper addlock {pattern}"))
        for pattern in sorted(current - set(wanted_locks)):
            plan.append(PlannedChange("unlock", pattern, f"zypper removelock {pattern}"))
    return plan


# -- apply --------------------------------------------------------------------------------------
def apply_updates_config(ctx: AppContext, tx: Transaction, plan: list[PlannedChange]) -> list[str]:
    """Apply a plan (journaled). Returns the descriptions of what changed."""
    from local_ai_infra.core.transaction import ManagedFiles
    from local_ai_infra.updates.backends import LOCK_COMMENT

    done: list[str] = []
    units_changed = False
    for change in plan:
        if change.kind == "package":
            for argv in change.argv:
                tx.run(
                    list(argv),
                    description=change.description,
                    timeout=1800,
                    hint="check the package repositories and network",
                )
            done.append(change.description)
        elif change.kind == "file":
            path = ctx.paths.host(change.target)
            if not path.parent.exists():
                tx.mkdir(path.parent, mode=0o755)
            if tx.write_file(path, (change.content or "").encode(), mode=change.mode):
                done.append(change.description)
                units_changed |= change.target.startswith("/etc/systemd/system/")
        elif change.kind == "remove-file":
            path = ctx.paths.host(change.target)
            if ManagedFiles(ctx.paths).digest(path) is not None and tx.remove_file(path):
                done.append(change.description)
    if units_changed:
        tx.run(["systemctl", "daemon-reload"], description="systemctl daemon-reload")
    for change in plan:
        if change.kind == "timer":
            enable = bool(change.details.get("enable"))
            if enable != _enabled(ctx, change.target):
                verb, undo = ("enable", "disable") if enable else ("disable", "enable")
                tx.run(
                    ["systemctl", verb, "--now", change.target],
                    undo=["systemctl", undo, "--now", change.target],
                    description=change.description,
                    check=False,
                )
                done.append(change.description)
        elif change.kind == "native-timer":
            tx.run(
                ["systemctl", "disable", "--now", change.target],
                undo=["systemctl", "enable", "--now", change.target],
                description=change.description,
                check=False,
            )
            _remember(ctx, tx, "native_timers_disabled", change.target)
            done.append(change.description)
        elif change.kind == "lock":
            tx.run(
                [
                    "zypper",
                    "--non-interactive",
                    "addlock",
                    "--comment",
                    LOCK_COMMENT,
                    change.target,
                ],
                undo=["zypper", "--non-interactive", "removelock", change.target],
                description=change.description,
            )
            done.append(change.description)
        elif change.kind == "unlock":
            tx.run(
                ["zypper", "--non-interactive", "removelock", change.target],
                undo=[
                    "zypper",
                    "--non-interactive",
                    "addlock",
                    "--comment",
                    LOCK_COMMENT,
                    change.target,
                ],
                description=change.description,
            )
            done.append(change.description)
    return done


def _remember(ctx: AppContext, tx: Transaction, key: str, value: str) -> None:
    if ctx.dry_run:
        return
    state = store.load_state(ctx.paths)
    items = list(state.get(key) or [])
    if value not in items:
        items.append(value)
    state[key] = items
    store.save_state(ctx.paths, state)

    def undo() -> None:
        current = store.load_state(ctx.paths)
        current[key] = [v for v in current.get(key) or [] if v != value]
        store.save_state(ctx.paths, current)

    tx.on_rollback(f"forget {value} in {key}", undo)


# -- verify -------------------------------------------------------------------------------------
def verify_updates(
    ctx: AppContext, settings: UpdatesSettings | Settings | None = None
) -> list[str]:
    """Problems of the installed configuration (``[]`` = consistent with the policy)."""
    policy = _settings_of(ctx, settings)
    backend = backend_for(ctx)
    problems: list[str] = []
    if backend.mechanism is Mechanism.DETECT_ONLY:
        return []
    for name in UNITS:
        if not ctx.paths.systemd_units.joinpath(name).exists():
            problems.append(f"{name} is not installed (run 'sudo local-ai install')")
    if backend.package and not backend.tool_installed():
        problems.append(f"{backend.package} is not installed ({backend.tool} not found)")
    for cf in backend.config_files(policy):
        path = ctx.paths.host(cf.path)
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            problems.append(f"{cf.path} is missing")
            continue
        if current != cf.content:
            problems.append(f"{cf.path} differs from the policy (run 'local-ai updates configure')")
    timer_on = _enabled(ctx, UPDATE_TIMER)
    if policy.mode != "off" and not timer_on:
        problems.append(f"{UPDATE_TIMER} is not enabled")
    if policy.mode == "off" and timer_on:
        problems.append(f"{UPDATE_TIMER} is enabled although updates.mode is off")
    for timer in backend.native_timers:
        if _enabled(ctx, timer):
            problems.append(f"{timer} is enabled: two schedulers would install updates")
    if isinstance(backend, ZypperBackend):
        missing = set(backend.holds(policy)) - set(backend.current_locks())
        if missing:
            problems.append("zypper locks missing: " + ", ".join(sorted(missing)))
    return problems


# -- uninstall ------------------------------------------------------------------------------------
def uninstall_updates(ctx: AppContext, tx: Transaction) -> list[str]:
    """Remove our units and drop-ins; restore the native timers and zypper locks we changed.

    History and settings (``updates.yaml``) are data: left in place, like the other state."""
    from local_ai_infra.core.transaction import ManagedFiles

    backend = backend_for(ctx)
    done: list[str] = []
    timer_file = ctx.paths.systemd_units / UPDATE_TIMER
    if timer_file.exists():
        tx.run(
            ["systemctl", "disable", "--now", UPDATE_TIMER],
            undo=["systemctl", "enable", "--now", UPDATE_TIMER],
            description=f"disable {UPDATE_TIMER}",
            check=False,
        )
    removed_units = False
    for name in UNITS:
        if tx.remove_file(ctx.paths.systemd_units / name):
            removed_units = True
            done.append(f"removed {name}")
    managed = ManagedFiles(ctx.paths)
    for absolute in backend.managed_paths():
        path = ctx.paths.host(absolute)
        if path.exists() and managed.digest(path) is not None and tx.remove_file(path):
            done.append(f"removed {absolute}")
    if removed_units:
        tx.run(["systemctl", "daemon-reload"], description="systemctl daemon-reload")
    state = store.load_state(ctx.paths)
    for timer in state.get("native_timers_disabled") or []:
        if _unit_known(ctx, timer):
            tx.run(
                ["systemctl", "enable", "--now", timer],
                undo=["systemctl", "disable", "--now", timer],
                description=f"restore {timer}",
                check=False,
            )
            done.append(f"re-enabled {timer}")
    if isinstance(backend, ZypperBackend):
        from local_ai_infra.updates.backends import LOCK_COMMENT

        for pattern in backend.current_locks():
            tx.run(
                ["zypper", "--non-interactive", "removelock", pattern],
                undo=["zypper", "--non-interactive", "addlock", "--comment", LOCK_COMMENT, pattern],
                description=f"zypper removelock {pattern}",
            )
            done.append(f"removed zypper lock {pattern}")
    if not ctx.dry_run and state.get("native_timers_disabled"):
        state.pop("native_timers_disabled", None)
        store.save_state(ctx.paths, state)
    return done


def save_overlay(ctx: AppContext, tx: Transaction, settings: UpdatesSettings) -> bool:
    """Write ``/etc/local-ai/updates.yaml`` (the console/CLI layer over config.yaml)."""
    from local_ai_infra.settings.updates import dump_overlay, settings_file

    return tx.write_file(settings_file(ctx.paths.etc), dump_overlay(settings).encode(), mode=0o644)


__all__ = [
    "CONFIG_UNIT",
    "UNITS",
    "UPDATE_TIMER",
    "UPDATE_UNIT",
    "PlannedChange",
    "apply_updates_config",
    "effective_settings",
    "plan_updates",
    "render_service",
    "render_timer",
    "save_overlay",
    "uninstall_updates",
    "unit_files",
    "verify_updates",
]
