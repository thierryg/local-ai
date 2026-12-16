# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""One updates run: pre-checks, snapshot, native updater, post-checks, report, e-mail.

Started by ``local-ai-update.service`` (timer, or the console "Run now" / "Update selected"
buttons through a validated request), or by ``local-ai updates run``. Order:

1. lock (one run at a time), policy, mechanism;
2. pre-checks (disk space, package manager idle, no local-ai install/rollback in progress or
   left failed, dpkg consistent): any failure aborts before anything changes;
3. health snapshot (units, runtimes ``/health``, API front ``/readyz``, ``nvidia-smi``) and the
   installed package list;
4. metadata refresh, pending list (cached for the console), native updater (or the explicit
   package list of a console request) with the time left of ``max_runtime_minutes``;
5. package diff, restart of auxiliary local-ai units that still map replaced libraries (never
   the inference runtimes), health snapshot again: a check that passed before and fails now
   is a regression -> result ``failed``, urgent e-mail, red banner in the console;
6. reboot detection (and ``reboot: when-required`` inside ``reboot_window`` with no request
   in flight), report in ``/var/lib/local-ai/updates/history``, e-mail per ``notify``, CVE
   re-scan (``local-ai-security-scan.service``) after a successful change.

Packages are never rolled back automatically (unsafe in general): the report lists what
changed and the recovery procedure of the distribution.
"""

from __future__ import annotations

import datetime as dt
import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.core.runner import CommandResult, CommandRunner
from local_ai_infra.updates import checks, packages, store
from local_ai_infra.updates.backends import (
    Backend,
    Mechanism,
    NativeStep,
    ZypperBackend,
    backend_for,
)

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.notify.mailer import Mailer
    from local_ai_infra.settings.updates import UpdatesSettings

SCOPES = ("default", "security", "all", "packages")
SCAN_UNIT = "local-ai-security-scan.service"
TERM_GRACE = 900.0
"""Seconds a native updater gets after SIGTERM (unattended-upgrade stops after its current
minimal step). It is never SIGKILLed: killing dpkg/rpm mid-transaction corrupts the system."""
TAIL_LINES = 80
COMPONENTS_MODULE = "local_ai_infra.components.updates"

Log = Callable[[str], None]


@dataclass
class RunOptions:
    dry_run: bool = False
    trigger: str = "cli"
    """``timer``, ``console`` or ``cli``."""
    actor: str | None = None
    scope: str = "default"
    """``default`` (the policy of ``updates.mode``), ``security``, ``all`` or ``packages``."""
    packages: tuple[str, ...] = ()
    allow_held: bool = False
    request_id: str | None = None
    log: Log | None = None


@dataclass
class _Run:
    ctx: AppContext
    settings: UpdatesSettings
    backend: Backend
    options: RunOptions
    probes: checks.Probes
    report: dict[str, Any]
    deadline: float
    log_path: Path | None
    relock: list[str] = field(default_factory=list)

    def say(self, line: str) -> None:
        self.ctx.console.info(line)
        if self.options.log is not None:
            self.options.log(line)

    def warn(self, line: str) -> None:
        self.ctx.console.warn(line)
        self.report["warnings"].append(line)
        if self.options.log is not None:
            self.options.log("WARNING: " + line)

    def error(self, line: str) -> None:
        self.ctx.console.fail(line)
        self.report["errors"].append(line)
        if self.options.log is not None:
            self.options.log("ERROR: " + line)


# -- native execution ---------------------------------------------------------------------------
def _graceful(
    argv: list[str], timeout: float, env: dict[str, str], log_path: Path | None
) -> CommandResult:
    """Run with a timeout that sends SIGTERM (then waits), never SIGKILL; output to a log."""
    child_env = dict(os.environ)
    child_env.update(env)
    sink: Any = subprocess.PIPE
    handle = None
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = log_path.open("a", encoding="utf-8")
        handle.write(f"\n$ {' '.join(argv)}\n")
        handle.flush()
        sink = handle
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
            argv,
            stdout=sink,
            stderr=subprocess.STDOUT,
            text=True,
            env=child_env,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        if handle:
            handle.close()
        return CommandResult(tuple(argv), 127, "", f"{argv[0]}: not found")
    out = ""
    try:
        try:
            stdout, _ = proc.communicate(timeout=max(timeout, 1.0))
            out = stdout or ""
        except subprocess.TimeoutExpired:
            proc.send_signal(signal.SIGTERM)
            try:
                stdout, _ = proc.communicate(timeout=TERM_GRACE)
                out = stdout or ""
            except subprocess.TimeoutExpired:
                return CommandResult(
                    tuple(argv),
                    124,
                    out,
                    f"still running {TERM_GRACE:.0f} s after SIGTERM (not killed: it may hold "
                    "the package database; check it before the next run)",
                )
            return CommandResult(tuple(argv), 124, out, f"stopped after {timeout:.0f} s (SIGTERM)")
    finally:
        if handle:
            handle.close()
    if log_path is not None:
        try:
            out = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            out = ""
    return CommandResult(tuple(argv), proc.returncode, out, "")


def execute(
    ctx: AppContext, step: NativeStep, timeout: float, env: dict[str, str], log_path: Path | None
) -> CommandResult:
    runner = ctx.cmd
    real = type(runner) is CommandRunner and not runner.dry_run
    if real and step.mutating:
        return _graceful(list(step.argv), timeout, env, log_path)
    return runner.run(
        list(step.argv), mutating=step.mutating, check=False, timeout=timeout, env=env
    )


def _tail(text: str) -> list[str]:
    return text.strip().splitlines()[-TAIL_LINES:]


# -- package diff -----------------------------------------------------------------------------
def _snapshot(ctx: AppContext, backend: Backend) -> dict[str, str]:
    argv = backend.snapshot_argv()
    if argv is None:
        return {}
    result = ctx.cmd.run(argv, mutating=False, check=False, timeout=300)
    return backend.parse_snapshot(result.stdout) if result.ok else {}


def diff(before: dict[str, str], after: dict[str, str]) -> dict[str, list[dict[str, str]]]:
    upgraded = [
        {"name": n, "from": before[n], "to": after[n]}
        for n in sorted(set(before) & set(after))
        if before[n] != after[n]
    ]
    installed = [{"name": n, "to": after[n]} for n in sorted(set(after) - set(before))]
    removed = [{"name": n, "from": before[n]} for n in sorted(set(before) - set(after))]
    return {"upgraded": upgraded, "installed": installed, "removed": removed}


def changed_count(report: dict[str, Any]) -> int:
    pkgs = report.get("packages") or {}
    return sum(len(pkgs.get(k) or []) for k in ("upgraded", "installed", "removed"))


# -- reboot -----------------------------------------------------------------------------------
def in_window(window: str, moment: dt.datetime) -> bool:
    start, end = window.split("-")
    now = moment.strftime("%H:%M")
    return start <= now < end if start < end else (now >= start or now < end)


# -- the run ----------------------------------------------------------------------------------
def new_report(
    ctx: AppContext, settings: UpdatesSettings, backend: Backend, options: RunOptions
) -> dict[str, Any]:
    return {
        "id": store.new_id(),
        "started": store.now_iso(),
        "finished": None,
        "duration_s": None,
        "trigger": options.trigger,
        "actor": options.actor,
        "request": options.request_id,
        "scope": options.scope,
        "requested_packages": list(options.packages),
        "mode": settings.mode,
        "mechanism": backend.mechanism.value,
        "distribution": backend.distro.pretty_name,
        "dry_run": options.dry_run or ctx.dry_run,
        "holds": backend.holds(settings),
        "result": None,
        "phase": "init",
        "errors": [],
        "warnings": [],
        "prechecks": [],
        "pending": None,
        "advisories": [],
        "held_security": [],
        "native": [],
        "packages": {"upgraded": [], "installed": [], "removed": []},
        "postchecks": [],
        "restarts": {"restarted": [], "pending": []},
        "reboot": {"required": None, "reason": "", "action": "none", "detail": ""},
        "rescan": None,
        "email": None,
        "components": None,
        "recovery": backend.recovery(),
        "log": None,
    }


def run_update(
    ctx: AppContext,
    *,
    settings: UpdatesSettings | None = None,
    options: RunOptions | None = None,
    probes: checks.Probes | None = None,
    mailer: Mailer | None = None,
    backend: Backend | None = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> dict[str, Any]:
    """Run once and return the report (also saved in the history unless ``ctx.dry_run``)."""
    from local_ai_infra.updates.config import effective_settings

    opts = options or RunOptions()
    if opts.scope not in SCOPES:
        raise LocalAIError(f"unknown scope {opts.scope!r}")
    settings = settings or effective_settings(ctx)
    backend = backend or backend_for(ctx)
    probes = probes or checks.Probes()
    now = clock or (lambda: dt.datetime.now().astimezone())
    report = new_report(ctx, settings, backend, opts)
    log_path = None if ctx.dry_run else store.log_dir(ctx.paths) / f"updates-{report['id']}.log"
    report["log"] = str(log_path) if log_path else None
    run = _Run(
        ctx,
        settings,
        backend,
        opts,
        probes,
        report,
        time.monotonic() + settings.max_runtime_minutes * 60,
        log_path,
    )
    start = time.monotonic()
    with store.run_lock(ctx.paths) as acquired:
        if not acquired:
            report["result"] = "skipped"
            run.error("another updates run or request is in progress")
            return _finish(run, start, now, mailer, save=False)
        try:
            _execute(run)
        except LocalAIError as exc:
            run.error(exc.message + (f" ({exc.hint})" if exc.hint else ""))
            report["result"] = "failed"
        except Exception as exc:  # noqa: BLE001 - the report must always be written
            run.error(f"unexpected error in phase {report['phase']}: {type(exc).__name__}: {exc}")
            report["result"] = "failed"
        finally:
            _relock(run)
        return _finish(run, start, now, mailer, save=True)


def _execute(run: _Run) -> None:  # noqa: PLR0915 - linear procedure
    ctx, settings, backend, opts, report = (
        run.ctx,
        run.settings,
        run.backend,
        run.options,
        run.report,
    )
    dry = bool(report["dry_run"])
    if opts.scope == "default" and settings.mode == "off" and opts.trigger == "timer":
        report["result"] = "skipped"
        report["warnings"].append("updates.mode is off: nothing checked, nothing installed")
        return
    if backend.mechanism is Mechanism.DETECT_ONLY:
        report["result"] = "unsupported"
        run.warn(backend.note() or "no supported update mechanism on this distribution")
        return
    manual = opts.scope != "default"
    if manual and not backend.mechanism.installs:
        report["result"] = "refused"
        run.error(
            f"{backend.mechanism.value}: installing from local-ai is not supported here. "
            + backend.note()
        )
        return
    installs = manual or (settings.installs and backend.mechanism.installs)
    # Explicit console scopes use the package manager itself (apt-get/dnf/zypper), not the
    # unattended tool: only the default scope needs it.
    if installs and not manual and not backend.tool_installed():
        report["result"] = "failed"
        run.error(
            f"{backend.tool} not found: the native mechanism ({backend.package}) is not "
            "installed (run 'sudo local-ai install')"
        )
        return

    report["phase"] = "prechecks"
    pre = checks.prechecks(ctx, backend, settings, now=time.time(), space=run.probes.free_space)
    report["prechecks"] = [c.to_dict() for c in pre]
    failed = [c for c in pre if not c.ok]
    if failed and not dry:
        report["result"] = "aborted"
        for c in failed:
            run.error(f"pre-check failed: {c.name}: {c.detail}")
        return
    for c in failed:
        run.warn(f"pre-check would fail: {c.name}: {c.detail}")

    report["phase"] = "snapshot"
    before_health = run.probes.health(ctx) if installs and not dry else {}
    before_pkgs = _snapshot(ctx, backend)
    before_modules = checks.modules_dirs(ctx)

    report["phase"] = "refresh"
    for step in backend.refresh_steps():
        _run_step(run, step)
        if report["errors"]:
            report["result"] = "failed"
            return

    report["phase"] = "pending"
    pending = packages.list_pending(backend, settings)
    _record_pending(run, pending)

    report["phase"] = "plan"
    steps = _plan_steps(run, pending)
    if report["result"] is not None:
        return
    if not installs:
        report["result"] = "notify"
        return
    if not steps:
        report["result"] = "no-change"
        return

    report["phase"] = "update"
    run.say(f"running the native updater ({backend.mechanism.value}, scope {opts.scope})")
    for step in steps:
        if dry and step.mutating:
            report["native"].append(
                {"argv": list(step.argv), "rc": None, "tail": ["(dry-run: not run)"]}
            )
            run.say("would run: " + " ".join(step.argv))
            continue
        _run_step(run, step)
        if report["errors"]:
            break

    report["phase"] = "diff"
    after_pkgs = _snapshot(ctx, backend)
    report["packages"] = diff(before_pkgs, after_pkgs)
    changed = changed_count(report)
    run.say(f"{changed} package change(s)")
    if dry:
        report["result"] = "dry-run"
        return

    report["phase"] = "restarts"
    if changed and settings.restart_services:
        _restart_stale(run)

    report["phase"] = "postchecks"
    after_health = run.probes.health(ctx)
    rows = checks.regressions(before_health, after_health)
    new_kernels = sorted(checks.modules_dirs(ctx) - before_modules)
    for problem in checks.dkms_problems(ctx, new_kernels):
        rows.append(
            {"name": "dkms", "before": True, "after": False, "detail": problem, "regression": True}
        )
    report["postchecks"] = rows
    for row in rows:
        if row["regression"]:
            run.error(f"post-check regression: {row['name']}: {row['detail']}")

    report["phase"] = "reboot"
    required, reason = backend.reboot_required()
    if new_kernels and not required:
        required, reason = True, f"new kernel installed: {', '.join(new_kernels)}"
    report["reboot"].update({"required": required, "reason": reason})
    report["result"] = "failed" if report["errors"] else ("ok" if changed else "no-change")


def _record_pending(run: _Run, pending: packages.PendingList) -> None:
    report, ctx = run.report, run.ctx
    data = pending.to_dict()
    report["pending"] = {
        k: data[k] for k in ("total", "security", "held", "security_held", "error")
    }
    report["held_security"] = [p.name for p in pending.packages if p.security and p.held]
    advisories: list[str] = []
    for p in pending.packages:
        advisories.extend(a for a in p.advisories if a not in advisories)
    advisories.extend(
        p["name"]
        for p in pending.patches
        if p.get("category") == "security" and p["name"] not in advisories
    )
    report["advisories"] = advisories[:500]
    if pending.error:
        run.warn(f"pending updates: {pending.error}")
    if not ctx.dry_run:
        store.write_json(store.pending_file(ctx.paths), {"refreshed": store.now_iso(), **data})


def _plan_steps(run: _Run, pending: packages.PendingList) -> list[NativeStep]:
    settings, backend, opts, report = run.settings, run.backend, run.options, run.report
    dry = bool(report["dry_run"])
    if opts.scope == "default":
        if not settings.installs:
            return []
        return backend.run_steps(settings, dry_run=dry)
    if isinstance(backend, ZypperBackend) and opts.scope in ("security", "all"):
        policy = settings.model_copy(update={"mode": opts.scope})
        return backend.run_steps(policy, dry_run=dry)
    by_name = {p.name: p for p in pending.packages}
    if opts.scope == "security":
        names = [p.name for p in pending.packages if p.security and not p.held]
        held: list[str] = []
    elif opts.scope == "all":
        names = [p.name for p in pending.packages if not p.held]
        held = []
    else:
        unknown = [n for n in opts.packages if n not in by_name]
        if unknown:
            report["result"] = "refused"
            run.error("not in the pending updates list: " + ", ".join(unknown[:20]))
            return []
        held = [n for n in opts.packages if by_name[n].held]
        if held and not opts.allow_held:
            report["result"] = "refused"
            run.error("held packages need an explicit confirmation: " + ", ".join(held))
            return []
        names = list(opts.packages)
    if held:
        run.warn("updating held packages on request: " + ", ".join(held))
    if isinstance(backend, ZypperBackend):
        run.relock = sorted(
            {p for p in backend.holds(settings) if any(fnmatchcase(h, p) for h in held)}
        )
        return packages.install_steps(backend, names, run.relock)
    return packages.install_steps(backend, names, [])


def _relock(run: _Run) -> None:
    if not run.relock or run.report["dry_run"]:
        return
    for step in packages.zypper_relock_steps(run.relock):
        result = run.ctx.cmd.run(list(step.argv), check=False, timeout=120)
        if not result.ok:
            run.error(
                f"could not restore the zypper lock {step.argv[-1]} (exit {result.returncode})"
            )


def _run_step(run: _Run, step: NativeStep) -> None:
    remaining = run.deadline - time.monotonic()
    if remaining <= 0:
        run.error(
            f"max_runtime_minutes ({run.settings.max_runtime_minutes}) reached before: "
            f"{step.description}"
        )
        return
    env = dict(run.backend.env)
    attempts = 2 if step.rerun_codes else 1
    for _ in range(attempts):
        result = execute(run.ctx, step, remaining, env, run.log_path)
        entry = {
            "argv": list(step.argv),
            "rc": result.returncode,
            "tail": _tail(result.stdout + "\n" + result.stderr),
        }
        run.report["native"].append(entry)
        if result.returncode in step.rerun_codes:
            run.say(f"{step.description}: exit {result.returncode}, running it again")
            remaining = run.deadline - time.monotonic()
            continue
        break
    if result.returncode == 106:
        run.warn(f"{step.description}: some repositories were skipped (exit 106)")
    if result.returncode not in step.ok_codes:
        detail = (result.stderr or "").strip().splitlines()[-1:] or (
            result.stdout or ""
        ).strip().splitlines()[-1:]
        run.error(
            f"{step.description} failed (exit {result.returncode})"
            + (f": {detail[0][:300]}" if detail else "")
        )


def _restart_stale(run: _Run) -> None:
    ctx, report = run.ctx, run.report
    units = checks.active_units(ctx)
    stale = run.probes.stale_units(ctx, units)
    for unit in stale:
        if not checks.restartable(unit):
            report["restarts"]["pending"].append(unit)
            run.warn(
                f"{unit} still uses replaced libraries: restart it in a quiet period "
                "(a runtime restart reloads the model)"
            )
            continue
        result = ctx.cmd.run(["systemctl", "try-restart", unit], check=False, timeout=300)
        if result.ok:
            report["restarts"]["restarted"].append(unit)
            run.say(f"restarted {unit} (replaced libraries)")
        else:
            run.warn(f"restart of {unit} failed (exit {result.returncode})")


# -- end of run ------------------------------------------------------------------------------
def _finish(
    run: _Run, start: float, now: Callable[[], dt.datetime], mailer: Mailer | None, *, save: bool
) -> dict[str, Any]:
    ctx, report, settings = run.ctx, run.report, run.settings
    report["finished"] = store.now_iso()
    report["duration_s"] = round(time.monotonic() - start, 1)
    report["phase"] = "done"
    real = not report["dry_run"] and not ctx.dry_run
    _components(run)
    _decide_reboot(run, now)
    if save and not ctx.dry_run:
        store.save_report(ctx.paths, report)
        _update_state(run)
    if real and report["result"] not in ("skipped",):
        from local_ai_infra.updates import report as mail

        report["email"] = mail.send_report(ctx, report, settings, mailer=mailer)
        if save:
            store.save_report(ctx.paths, report)
    if real and report["result"] == "ok" and changed_count(report):
        report["rescan"] = _rescan(ctx)
    if real and report["reboot"].get("action") == "scheduled":
        result = ctx.cmd.run(
            ["shutdown", "-r", "+2", "local-ai: reboot after automatic updates"], check=False
        )
        if not result.ok:
            report["reboot"]["action"] = "failed"
            report["reboot"]["detail"] = f"shutdown -r failed (exit {result.returncode})"
    if save and not ctx.dry_run:
        store.save_report(ctx.paths, report)
    return report


def _components(run: _Run) -> None:
    """Summary of the pinned components (runtimes, images, the tool), from its own module."""
    import importlib

    try:
        module = importlib.import_module(COMPONENTS_MODULE)
    except ImportError:
        return
    func = getattr(module, "component_updates_summary", None)
    if not callable(func):
        return
    try:
        summary = func(run.ctx)
    except Exception as exc:  # noqa: BLE001 - optional, never fails the run
        run.report["components"] = {"error": f"{type(exc).__name__}: {exc}"}
        return
    run.report["components"] = summary if isinstance(summary, dict) else {"summary": summary}


def _decide_reboot(run: _Run, now: Callable[[], dt.datetime]) -> None:
    report, settings = run.report, run.settings
    reboot = report["reboot"]
    if not reboot.get("required") or report["dry_run"]:
        return
    if settings.reboot != "when-required":
        reboot.update(
            action="none", detail="updates.reboot is never: reboot in a maintenance window"
        )
        return
    if report["result"] != "ok":
        reboot.update(action="deferred", detail="not rebooting after a failed run")
        return
    moment = now()
    if not in_window(settings.reboot_window, moment):
        reboot.update(action="deferred", detail=f"outside reboot_window {settings.reboot_window}")
        return
    active = run.probes.in_flight(run.ctx)
    if active is None:
        reboot.update(
            action="deferred", detail="in-flight requests unknown (API front unreachable)"
        )
        return
    if active > 0:
        reboot.update(action="deferred", detail=f"{active} inference request(s) in flight")
        return
    reboot.update(
        action="scheduled", detail="shutdown -r +2 (no request in flight, inside the window)"
    )


def _update_state(run: _Run) -> None:
    ctx, report = run.ctx, run.report
    state = store.load_state(ctx.paths)
    stamp = report["finished"]
    state["last"] = store.summary(report)
    if report["result"] in ("ok", "no-change", "notify"):
        state["last_success"] = stamp
    reboot = report["reboot"].get("required")
    if reboot is True:
        state.setdefault("reboot_required_since", stamp)
    elif reboot is False:
        state.pop("reboot_required_since", None)
    if report["held_security"]:
        state.setdefault("held_security_since", stamp)
        state["held_security"] = report["held_security"][:100]
    elif report["pending"] is not None and not report["pending"].get("error"):
        state.pop("held_security_since", None)
        state.pop("held_security", None)
    if report["result"] == "failed":
        state["alert"] = {
            "id": report["id"],
            "at": stamp,
            "message": "; ".join(report["errors"][:3])[:500],
        }
    elif report["result"] in ("ok", "no-change"):
        state.pop("alert", None)
    store.save_state(ctx.paths, state)


def _rescan(ctx: AppContext) -> str:
    if not ctx.paths.systemd_units.joinpath(SCAN_UNIT).exists():
        return "skipped: the scan timer is not installed"
    result = ctx.cmd.run(["systemctl", "start", "--no-block", SCAN_UNIT], check=False, timeout=30)
    return "started" if result.ok else f"failed to start (exit {result.returncode})"


__all__ = [
    "SCOPES",
    "RunOptions",
    "changed_count",
    "diff",
    "execute",
    "in_window",
    "new_report",
    "run_update",
]
