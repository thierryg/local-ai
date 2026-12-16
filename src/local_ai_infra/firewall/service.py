"""Firewall operations: plan (read-only), apply with timed automatic rollback, confirm,
rollback, remove, verify, status.

Safety sequence of :func:`apply_firewall` (docs/administration/firewall.md §4):

1. detect the active manager (refuse when several are active), compute and render the policy,
   validate it with the manager's own tool (``nft -c``, ``iptables-restore --test``,
   ``ufw --dry-run``, XML parse);
2. refuse if another firewall operation is still waiting for confirmation;
3. snapshot the current state into ``/var/backups/local-ai/<op-id>/firewall/`` (full ruleset
   dumps + the files the backend may change);
4. schedule the automatic rollback **before** changing anything: ``systemd-run
   --on-active=<N>s`` (transient timer, survives the SSH session), else a detached
   ``setsid --fork`` watchdog; no scheduler = no change;
5. apply in a transaction (an error rolls back immediately), verify the rules;
6. the operator confirms from a NEW SSH connection: ``local-ai firewall confirm <op-id>``
   (cancels the timer, then enables boot persistence for nftables/iptables). Without
   confirmation the timer runs ``local-ai firewall rollback <op-id> --auto``.

Persistence is enabled only after confirmation, so a reboot before confirmation also returns
to the previous rules for nftables/iptables (firewalld and ufw persist natively: the timer
restores their files).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    CommandError,
    ConfigError,
    ConflictError,
    LocalAIError,
    PrecheckError,
    RollbackError,
    UnsupportedError,
    UsageError,
    VerificationError,
)
from local_ai_infra.core.transaction import Transaction, atomic_write
from local_ai_infra.firewall.backends import Backend, Check, Rendered, backend_for
from local_ai_infra.firewall.backends.base import FAIL, OK, PERSIST_UNIT, SKIP, WARN
from local_ai_infra.firewall.detect import (
    FirewallFacts,
    choose_backend,
    default_manager,
    detect_firewall,
)
from local_ai_infra.firewall.nixos import nixos_snippet
from local_ai_infra.firewall.policy import Policy, build_policy, settings_for
from local_ai_infra.firewall.ssh import current_ssh_connection, detect_ssh

OP_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
TIMER_PREFIX = "local-ai-firewall-rollback-"
PENDING, CONFIRMED, ROLLED_BACK, ROLLBACK_FAILED = (
    "pending",
    "confirmed",
    "rolled-back",
    "rollback-failed",
)


# --------------------------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------------------------
@dataclass
class FirewallPlan:
    facts: FirewallFacts
    backend: str
    enable: bool
    policy: Policy
    support: str
    rendered: Rendered | None = None
    snippet: str | None = None
    skipped: str | None = None
    """Why nothing would be applied (disabled, NixOS, no manager without --enable-manager)."""
    validation: str = "not run"
    warnings: list[str] = field(default_factory=list)
    timeout: int = 300

    def rows(self) -> list[tuple[str, str, str, str, str]]:
        return self.policy.rows()

    def summary(self) -> str:
        if self.skipped:
            return f"firewall: {self.skipped}"
        mode = "enable + default-deny" if self.enable else "add local-ai rules"
        return f"firewall: {self.backend} ({mode}), automatic rollback after {self.timeout}s"

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "enable_manager": self.enable,
            "support": self.support,
            "skipped": self.skipped,
            "validation": self.validation,
            "warnings": self.warnings,
            "confirm_timeout": self.timeout,
            "detection": self.facts.to_dict(),
            "policy": self.policy.to_dict(),
            "rendered": self.rendered.to_dict() if self.rendered else None,
            "nixos_snippet": self.snippet,
        }


def _container_warnings(ctx: AppContext, facts: FirewallFacts) -> list[str]:
    """Containers published on all addresses bypass INPUT rules (DNAT -> FORWARD)."""
    warnings = []
    for engine in facts.containers:
        if ctx.cmd.which(engine) is None:
            continue
        try:
            res = ctx.cmd.run([engine, "ps", "--format", "{{.Names}}\t{{.Ports}}"],
                              mutating=False, check=False, timeout=20)  # fmt: skip
        except CommandError:
            continue
        for line in res.stdout.splitlines():
            name, _, ports = line.partition("\t")
            if re.search(r"(0\.0\.0\.0|\[::\]|:::):\d+", ports):
                warnings.append(
                    f"{engine} container {name} publishes on all addresses ({ports}): Docker/"
                    "Podman DNAT bypasses INPUT rules; publish on 127.0.0.1 or filter in "
                    "DOCKER-USER (local-ai does not touch container chains)"
                )
    return warnings


def plan_firewall(
    ctx: AppContext,
    *,
    sources: tuple[str, ...] | None = None,
    enable_manager: bool = False,
    web_present: bool | None = None,
    web_settings: Any = None,
    chat_settings: Any = None,
    timeout: int | None = None,
    validate: bool = True,
) -> FirewallPlan:
    """Detect, compute and render (read-only). ``sources`` overrides ``allowed_sources``."""
    fw = settings_for(ctx)
    if sources is not None:
        fw = fw.model_copy(update={"allowed_sources": type(fw).model_validate(
            {"allowed_sources": sources}).allowed_sources})  # fmt: skip
    facts = detect_firewall(ctx)
    backend, enable = choose_backend(facts, fw.backend)
    ssh = detect_ssh(ctx, fw.ssh_ports)
    policy = build_policy(
        ctx,
        fw,
        ssh,
        web_present=web_present,
        web_settings=web_settings,
        chat_settings=chat_settings,
    )
    _, support = default_manager(facts)
    if not enable and backend != "nixos":
        support = f"supported (active manager: {backend})"
    plan = FirewallPlan(
        facts, backend, enable, policy, support, timeout=timeout or fw.confirm_timeout
    )
    plan.warnings = list(policy.warnings)
    if not fw.enabled:
        plan.skipped = "disabled (firewall.enabled: false)"
        return plan
    if backend == "nixos":
        plan.snippet = nixos_snippet(policy)
        plan.skipped = "NixOS: advice only, nothing changed (apply the printed snippet)"
        return plan
    impl = backend_for(ctx, backend)
    if not impl.available():
        plan.skipped = f"{impl.tool} not installed (install the {backend} package first)"
        return plan
    plan.rendered = impl.render(policy, enable=enable)
    plan.warnings += [n for n in plan.rendered.notes if n.startswith("WARNING")]
    if enable and not enable_manager:
        plan.skipped = (
            f"no firewall manager is active: {backend} would be enabled with a default-deny "
            "inbound policy (opt in with 'local-ai firewall apply --enable-manager')"
        )
    if facts.nft_foreign_input_drop and backend == "nftables" and policy.exposed:
        plan.warnings.append(
            f"nftables chains {', '.join(facts.nft_foreign_input_drop)} drop by default: "
            "also accept the exposed ports there (an accept in inet local_ai cannot override it)"
        )
    plan.warnings += _container_warnings(ctx, facts)
    if validate:
        plan.validation = _validate(ctx, impl, plan.rendered)
    return plan


def _validate(ctx: AppContext, impl: Backend, rendered: Rendered) -> str:
    try:
        impl.check(rendered)
    except (LocalAIError, ValueError) as exc:
        message = exc.message if isinstance(exc, LocalAIError) else str(exc)
        if ctx.is_root():
            raise ConfigError(f"generated firewall rules rejected: {message}") from exc
        return f"not validated without root ({message.splitlines()[0]})"
    return "ok"


def render_plan(ctx: AppContext, plan: FirewallPlan, *, show_commands: bool = True) -> None:
    console = ctx.console
    console.kv(
        "Firewall",
        {
            "distribution": plan.facts.distro.pretty_name if plan.facts.distro else "unknown",
            "active manager(s)": plan.facts.active or "none",
            "backend": plan.backend,
            "mode": "enable manager (default-deny inbound)"
            if plan.enable
            else "add local-ai rules",
            "support": plan.support,
            "SSH ports": ", ".join(str(p) for p in plan.policy.ssh_ports),
            "current SSH sessions": plan.policy.session_sources,
            "validation": plan.validation,
            "automatic rollback": f"{plan.timeout}s without 'local-ai firewall confirm'",
        },
    )
    console.table(
        "Firewall policy (inbound unless noted)",
        ("Port", "Service", "Action", "Sources", "Reason"),
        plan.rows(),
    )
    for warning in plan.warnings:
        console.warn(warning)
    for note in plan.policy.notes:
        console.info(note)
    if plan.rendered is not None:
        for note in plan.rendered.notes:
            if not note.startswith("WARNING"):
                console.info(note)
        if show_commands and not console.json_mode:
            console.heading(f"{plan.backend}: exact changes")
            console.print(plan.rendered.preview())
    if plan.snippet and not console.json_mode:
        console.print(plan.snippet)
    if plan.skipped:
        console.skip(plan.summary())


# --------------------------------------------------------------------------------------------
# Operation state
# --------------------------------------------------------------------------------------------
def ops_dir(ctx: AppContext) -> Path:
    return ctx.paths.state / "firewall" / "ops"


def _state_path(ctx: AppContext, op_id: str) -> Path:
    if not OP_ID.match(op_id):
        raise UsageError(f"invalid operation id {op_id!r}", hint="local-ai firewall status")
    return ops_dir(ctx) / f"{op_id}.json"


def load_op(ctx: AppContext, op_id: str) -> dict[str, Any]:
    path = _state_path(ctx, op_id)
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UsageError(
            f"no firewall operation {op_id}", hint="local-ai firewall status lists them"
        ) from None
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path}: unreadable: {exc}") from exc
    return data


def save_op(ctx: AppContext, state: dict[str, Any]) -> None:
    state["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    atomic_write(_state_path(ctx, state["op_id"]), json.dumps(state, indent=2).encode(), 0o600)


def list_ops(ctx: AppContext) -> list[dict[str, Any]]:
    directory = ops_dir(ctx)
    if not directory.is_dir():
        return []
    ops = []
    for path in sorted(directory.glob("*.json")):
        try:
            ops.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return ops


def pending_ops(ctx: AppContext) -> list[dict[str, Any]]:
    return [op for op in list_ops(ctx) if op.get("status") == PENDING]


# --------------------------------------------------------------------------------------------
# Automatic rollback scheduling
# --------------------------------------------------------------------------------------------
def cli_argv(ctx: AppContext) -> list[str]:
    """How a detached process re-enters this very installation of local-ai."""
    argv = [sys.executable, "-m", "local_ai_infra.cli.main", "--yes"]
    if ctx.config_file is not None:
        argv += ["--config", str(ctx.config_file)]
    return argv


def timer_unit(op_id: str) -> str:
    return TIMER_PREFIX + op_id.lower()


def schedule_rollback(ctx: AppContext, op_id: str, timeout: int) -> dict[str, Any]:
    """Schedule ``local-ai firewall rollback <op-id> --auto`` in ``timeout`` seconds.

    systemd-run is present on every systemd distribution (systemd ≥ 218 for ``--on-active``);
    ``setsid --fork`` (util-linux ≥ 2.31) is the fallback for OpenRC hosts (Alpine: install
    util-linux-misc; busybox setsid has no --fork). ``at`` is not used: minute granularity and
    atd is rarely enabled.
    """
    systemd = ctx.paths.host("/run/systemd/system").exists()
    env: list[str] = []
    if ctx.paths.root != Path("/"):
        env = [f"--setenv=LOCAL_AI_ROOT={ctx.paths.root}"]
    if systemd and ctx.cmd.which("systemd-run") is not None:
        unit = timer_unit(op_id)
        ctx.cmd.run(
            [
                "systemd-run",
                f"--unit={unit}",
                f"--description=local-ai firewall automatic rollback of {op_id}",
                f"--on-active={timeout}s",
                "--timer-property=AccuracySec=1s",
                "--collect",
                *env,
                *cli_argv(ctx),
                "firewall",
                "rollback",
                op_id,
                "--auto",
            ],
            hint="the automatic rollback could not be scheduled: nothing was changed",
        )
        return {"kind": "systemd-run", "unit": f"{unit}.timer"}
    if ctx.cmd.which("setsid") is not None:
        ctx.cmd.run(
            ["setsid", "--fork", *cli_argv(ctx), "firewall", "watchdog", op_id, str(timeout)],
            hint="the automatic rollback could not be scheduled: nothing was changed",
        )
        return {"kind": "setsid", "unit": None}
    raise UnsupportedError(
        "cannot schedule an automatic rollback (no systemd-run, no setsid --fork)",
        hint="install util-linux (setsid); local-ai never changes a firewall without a safety net",
    )


def cancel_rollback(ctx: AppContext, state: dict[str, Any]) -> None:
    timer = state.get("timer") or {}
    if timer.get("kind") == "systemd-run" and timer.get("unit"):
        ctx.cmd.run(["systemctl", "stop", timer["unit"]], check=False)
    # the setsid watchdog reads the state file at its deadline and exits when not pending


# --------------------------------------------------------------------------------------------
# Apply / confirm / rollback / remove
# --------------------------------------------------------------------------------------------
@dataclass
class ApplyResult:
    op_id: str | None
    backend: str
    applied: bool
    checks: list[Check] = field(default_factory=list)
    deadline: str | None = None
    confirm_command: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "op_id": self.op_id,
            "backend": self.backend,
            "applied": self.applied,
            "checks": [c.to_dict() for c in self.checks],
            "deadline": self.deadline,
            "confirm_command": self.confirm_command,
        }


def apply_firewall(
    ctx: AppContext,
    plan: FirewallPlan,
    *,
    enable_manager: bool = False,
    ask: bool = True,
) -> ApplyResult:
    """Apply ``plan`` in its own transaction with a timed automatic rollback."""
    console = ctx.console
    if plan.skipped and not (plan.enable and enable_manager and plan.rendered is not None):
        console.skip(plan.summary())
        return ApplyResult(None, plan.backend, False)
    rendered = plan.rendered
    if rendered is None:  # pragma: no cover - guarded by plan.skipped
        raise UnsupportedError("nothing rendered")
    ctx.require_root("local-ai firewall apply")
    for op in pending_ops(ctx):
        raise ConflictError(
            f"firewall operation {op['op_id']} is still waiting for confirmation",
            hint=f"local-ai firewall confirm {op['op_id']}  (or: local-ai firewall rollback "
            f"{op['op_id']})",
        )
    if plan.enable:
        ctx.confirm(
            f"No firewall manager is active. Enable {plan.backend} with a DEFAULT-DENY inbound "
            f"policy (SSH {', '.join(map(str, plan.policy.ssh_ports))} kept open)?",
            critical=True,
        )
    if not plan.policy.keep_ssh:
        ctx.confirm("firewall.keep_ssh is false: SSH is NOT explicitly kept open. Continue?",
                    critical=True)  # fmt: skip
    if any(n.startswith("WARNING") for n in rendered.notes):
        ctx.confirm("firewalld --reload will discard runtime-only rules. Continue?", critical=True)
    if ask:
        ctx.confirm(
            f"Apply these firewall rules with {plan.backend} (automatic rollback after "
            f"{plan.timeout}s unless confirmed from a new SSH connection)?",
            critical=True,
        )
    impl = backend_for(ctx, plan.backend)
    with ctx.transaction("firewall") as tx:
        op_id = tx.op_id
        snapshot = ctx.paths.backups / op_id / "firewall"
        state: dict[str, Any] = {
            "op_id": op_id,
            "backend": plan.backend,
            "status": PENDING,
            "enabled_manager": plan.enable,
            "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "timeout": plan.timeout,
            "deadline_epoch": time.time() + plan.timeout,
            "snapshot": str(snapshot),
            "ssh_connection": plan.policy.current_ssh,
            "persist_files": {str(k): v for k, v in rendered.persist_files.items()},
            "touched": impl.touched(plan.enable) if hasattr(impl, "touched") else [],
        }
        if not ctx.dry_run:
            state["tracked"] = impl.snapshot(snapshot)
            (snapshot / "policy.json").write_text(json.dumps(plan.to_dict(), indent=2, default=str))
            save_op(ctx, state)
            console.ok(f"previous firewall state saved in {snapshot}")

            def undo() -> None:
                _restore(ctx, impl, state, reason="apply failed")

            tx.on_rollback("restore the previous firewall state", undo)
        state["timer"] = schedule_rollback(ctx, op_id, plan.timeout)
        if not ctx.dry_run:
            save_op(ctx, state)
        impl.apply(tx, rendered)
        checks: list[Check] = []
        if not ctx.dry_run:
            checks = impl.verify(plan.policy)
            failed = [c for c in checks if c.status == FAIL]
            if failed:
                raise VerificationError(
                    "firewall rules not as expected: "
                    + "; ".join(f"{c.name}: {c.detail}" for c in failed),
                    hint="the previous state was restored; see the operation log",
                )
    deadline = time.strftime("%H:%M:%S", time.localtime(time.time() + plan.timeout))
    command = f"sudo local-ai firewall confirm {op_id}"
    result = ApplyResult(op_id, plan.backend, not ctx.dry_run, checks, deadline, command)
    for check in checks:
        (console.ok if check.status == OK else console.warn)(f"{check.name}: {check.detail}")
    if not ctx.dry_run:
        console.warn(
            f"firewall rules ACTIVE but NOT CONFIRMED: open a NEW SSH connection to this host "
            f"and run, before {deadline} ({plan.timeout}s):"
        )
        console.info(f"    {command}")
        console.info(f"without confirmation the previous rules come back automatically "
                     f"(now: local-ai firewall rollback {op_id})")  # fmt: skip
    return result


def _restore(ctx: AppContext, impl: Backend, state: dict[str, Any], *, reason: str) -> list[str]:
    snapshot = Path(state["snapshot"])
    done: list[str] = []
    if state.get("persisted") and not state.get("persist_unit_existed"):
        ctx.cmd.run(["systemctl", "disable", PERSIST_UNIT], check=False)
    done += impl.restore(snapshot, state)
    if impl.name in ("nftables", "iptables"):
        done += impl.restore_files(state.get("tracked", {}), list(state.get("persist_files", {})))
    if state.get("status") == PENDING:
        cancel_rollback(ctx, state)
    state["status"] = ROLLED_BACK
    state["rollback_reason"] = reason
    save_op(ctx, state)
    return done


def confirm_firewall(ctx: AppContext, op_id: str) -> dict[str, Any]:
    """Keep a pending change: cancel the timer, then enable boot persistence."""
    ctx.require_root("local-ai firewall confirm")
    state = load_op(ctx, op_id)
    if state.get("status") != PENDING:
        raise ConflictError(
            f"firewall operation {op_id} is {state.get('status')}, not pending",
            hint="re-apply with 'local-ai firewall apply' if the rules were rolled back",
        )
    current = current_ssh_connection(ctx)
    if current and current == state.get("ssh_connection") and not ctx.force:
        raise PrecheckError(
            "confirmation must come from a NEW SSH connection (this is the session that "
            "applied the rules: it proves nothing about new connections)",
            hint=f"open another SSH connection and run: sudo local-ai firewall confirm {op_id} "
            "(--force skips this check)",
        )
    if time.time() > float(state.get("deadline_epoch", 0)):
        ctx.console.warn("confirmation after the deadline: the rollback timer did not run")
    cancel_rollback(ctx, state)
    impl = backend_for(ctx, state["backend"])
    persist = {Path(k): v for k, v in state.get("persist_files", {}).items()}
    state["persist_unit_existed"] = (ctx.paths.systemd_units / PERSIST_UNIT).exists()
    if persist:
        with ctx.transaction("firewall-confirm") as tx:
            impl.persist(tx, Rendered(state["backend"], persist_files=persist))
        state["persisted"] = True
    state["status"] = CONFIRMED
    save_op(ctx, state)
    ctx.console.ok(f"firewall operation {op_id} confirmed; automatic rollback cancelled")
    return {"op_id": op_id, "status": CONFIRMED, "persisted": bool(persist)}


def rollback_firewall(
    ctx: AppContext, op_id: str | None = None, *, auto: bool = False
) -> dict[str, Any]:
    """Restore the snapshot of ``op_id`` (default: the latest applied operation)."""
    ctx.require_root("local-ai firewall rollback")
    if op_id is None:
        candidates = [o for o in list_ops(ctx) if o.get("status") in (PENDING, CONFIRMED)]
        if not candidates:
            raise UsageError("no firewall operation to roll back", hint="local-ai firewall status")
        op_id = str(candidates[-1]["op_id"])
    state = load_op(ctx, op_id)
    status = state.get("status")
    if auto and status != PENDING:
        ctx.console.info(f"firewall operation {op_id} is {status}: nothing to roll back")
        return {"op_id": op_id, "status": status, "restored": []}
    if status not in (PENDING, CONFIRMED):
        raise ConflictError(f"firewall operation {op_id} is {status}: nothing to roll back")
    later = [o for o in list_ops(ctx) if o["op_id"] > op_id and o.get("status") == CONFIRMED]
    if later and not auto:
        ctx.console.warn(
            f"later confirmed operation(s) {', '.join(o['op_id'] for o in later)} are undone too"
        )
    if not auto:
        ctx.confirm(f"Restore the firewall state saved before {op_id}?")
    impl = backend_for(ctx, state["backend"])
    if ctx.dry_run:
        ctx.console.dry(f"would restore {state['snapshot']} with {state['backend']}")
        return {"op_id": op_id, "status": status, "restored": []}
    try:
        done = _restore(ctx, impl, state, reason="timeout" if auto else "operator")
    except (LocalAIError, OSError) as exc:
        state["status"] = ROLLBACK_FAILED
        save_op(ctx, state)
        raise RollbackError(
            f"firewall rollback of {op_id} failed: {exc}",
            hint=f"restore manually from {state['snapshot']} (full ruleset dumps are there)",
        ) from exc
    for line in done:
        ctx.console.ok(line)
    ctx.console.ok(f"firewall operation {op_id} rolled back")
    return {"op_id": op_id, "status": ROLLED_BACK, "restored": done}


def watchdog(ctx: AppContext, op_id: str, seconds: int) -> None:
    """Detached fallback of the systemd timer (``setsid --fork``): sleep, then roll back."""
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):  # release the caller's pipes immediately
        os.dup2(devnull, fd)
    time.sleep(max(0, seconds))
    rollback_firewall(ctx, op_id, auto=True)


def _removal_backend(ctx: AppContext) -> Backend | None:
    facts = detect_firewall(ctx)
    ops = list_ops(ctx)
    try:
        name, _enable = choose_backend(facts, settings_for(ctx).backend)
    except ConflictError:
        name = str(ops[-1]["backend"]) if ops else ""
    if ops and ops[-1].get("enabled_manager") and ops[-1].get("backend") == name:
        ctx.console.warn(
            f"local-ai enabled {name} itself: removing its rules may leave the host without "
            "inbound filtering"
        )
    if name in ("", "nixos"):
        return None
    impl = backend_for(ctx, name)
    return impl if impl.available() else None


def remove_firewall_objects(ctx: AppContext, tx: Transaction) -> list[str]:
    """Remove local-ai firewall objects inside the caller's transaction (``uninstall``).

    No confirmation here: the caller asked for it. Pending operations are rolled back first
    so their timers cannot restore the rules afterwards."""
    for op in pending_ops(ctx):
        if not ctx.dry_run:
            rollback_firewall(ctx, str(op["op_id"]), auto=True)
    impl = _removal_backend(ctx)
    if impl is None:
        return []
    return impl.remove(tx)


def remove_firewall(ctx: AppContext) -> dict[str, Any]:
    """Remove every local-ai firewall object of the active backend (nothing else)."""
    impl = _removal_backend(ctx)
    if impl is None:
        raise UnsupportedError("no local-ai firewall backend to remove from")
    name = impl.name
    ctx.require_root("local-ai firewall remove")
    for op in pending_ops(ctx):
        raise ConflictError(
            f"firewall operation {op['op_id']} is pending",
            hint=f"local-ai firewall rollback {op['op_id']} first",
        )
    ctx.confirm(
        f"Remove the local-ai firewall rules from {name}? Internal ports then rely on their "
        "loopback binding only; other rules are left untouched",
        critical=True,
    )
    with ctx.transaction("firewall-remove") as tx:
        done = impl.remove(tx)
    for line in done:
        ctx.console.ok(line)
    if not done:
        ctx.console.ok("no local-ai firewall object found")
    return {"backend": name, "removed": done}


# --------------------------------------------------------------------------------------------
# Verify / status
# --------------------------------------------------------------------------------------------
def _listeners(ctx: AppContext) -> dict[int, list[str]]:
    if ctx.cmd.which("ss") is None:
        return {}
    res = ctx.cmd.run(["ss", "-Htln"], mutating=False, check=False)
    found: dict[int, list[str]] = {}
    for line in res.stdout.splitlines():
        cols = line.split()
        if len(cols) < 4:
            continue
        host, _, port = cols[3].rpartition(":")
        if port.isdigit():
            found.setdefault(int(port), []).append(host.strip("[]").split("%")[0])
    return found


def _loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost") or host.startswith("127.")


def verify_firewall(ctx: AppContext, plan: FirewallPlan | None = None) -> list[Check]:
    """Read-only post-checks: rules present, SSH kept, listeners, containers, pending ops."""
    plan = plan or plan_firewall(ctx, validate=False)
    checks: list[Check] = []
    if plan.skipped and plan.rendered is None:
        return [Check("firewall", SKIP, plan.skipped)]
    if plan.enable:
        checks.append(
            Check(
                "firewall manager",
                WARN,
                f"no firewall manager is active: no local-ai rule applied (enable "
                f"{plan.backend} with 'local-ai firewall apply --enable-manager')",
            )
        )
    elif not ctx.is_root():
        checks.append(Check("firewall rules", SKIP, "reading the ruleset needs root"))
    else:
        checks += backend_for(ctx, plan.backend).verify(plan.policy)
    listeners = _listeners(ctx)
    for rule in plan.policy.blocked:
        exposed = [h for h in listeners.get(rule.port, []) if not _loopback(h)]
        if exposed:
            checks.append(Check(f"port {rule.port}", WARN,
                                f"{rule.label} listens on {', '.join(exposed)}: only the "
                                "firewall protects it (expected 127.0.0.1)"))  # fmt: skip
    for warning in _container_warnings(ctx, plan.facts):
        checks.append(Check("containers", WARN, warning))
    for op in pending_ops(ctx):
        checks.append(Check(f"operation {op['op_id']}", WARN,
                            "waiting for confirmation (automatic rollback scheduled)"))  # fmt: skip
    if ctx.is_root() and not any(c.status in (FAIL, WARN) for c in checks):
        checks.append(Check("firewall", OK, f"{plan.backend}: local-ai policy in place"))
    return checks


def firewall_status(ctx: AppContext) -> dict[str, Any]:
    facts = detect_firewall(ctx)
    data: dict[str, Any] = {"detection": facts.to_dict(), "operations": list_ops(ctx)[-10:]}
    try:
        name, enable = choose_backend(facts, settings_for(ctx).backend)
    except ConflictError as exc:
        data["error"] = exc.message
        return data
    data["backend"] = name
    data["enable_needed"] = enable
    if name != "nixos" and not enable:
        impl = backend_for(ctx, name)
        if impl.available():
            data.update(impl.status())
    data["pending"] = [o["op_id"] for o in pending_ops(ctx)]
    return data


__all__ = [
    "ApplyResult",
    "FirewallPlan",
    "apply_firewall",
    "cancel_rollback",
    "confirm_firewall",
    "firewall_status",
    "list_ops",
    "load_op",
    "pending_ops",
    "plan_firewall",
    "remove_firewall",
    "remove_firewall_objects",
    "render_plan",
    "rollback_firewall",
    "schedule_rollback",
    "timer_unit",
    "verify_firewall",
    "watchdog",
]
