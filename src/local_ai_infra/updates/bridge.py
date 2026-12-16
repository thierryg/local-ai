# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""Privilege bridge between the web console (user ``local-ai``) and root.

The console never gets root. It writes ONE request file into
``/var/lib/local-ai/web/update-requests/`` and starts a root oneshot through the polkit rule
that already lets it start ``local-ai-*`` units (``webadmin.units.polkit_rule``):

* ``request.json`` -> ``local-ai-update-config.service`` (``local-ai updates apply-request``):
  ``configure`` (new policy), ``refresh`` (pending list), ``changelog`` (one package of the
  pending list), ``reboot`` (refused while inference requests are in flight unless forced).
* ``run.json`` -> ``local-ai-update.service`` (``local-ai updates run --unit``): "Run now"
  (scope ``default``), "Install security updates" (``security``), "Update all" (``all``),
  "Update selected" (``packages``, names of the pending list only; held packages need
  ``allow_held``).

Root reads the request as untrusted input (no symlink, regular file, size-bounded, fresh,
strict schema, package names checked against the root-owned pending list, policy validated
by :class:`~local_ai_infra.settings.updates.UpdatesSettings`) and writes progress
(``<id>.log``) and the result (``<id>.json``) into ``/var/lib/local-ai/updates/requests/``,
which the console only reads.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from local_ai_infra.core.errors import LocalAIError, UsageError, VerificationError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.settings.updates import UpdatesSettings, validation_text
from local_ai_infra.updates import store

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.updates.run import RunOptions

REQUEST_FILE = "request.json"
RUN_FILE = "run.json"
REQUEST_MAX_AGE = 900.0
ACTIONS = ("configure", "refresh", "changelog", "reboot")
RUN_SCOPES = ("default", "security", "all", "packages")
MAX_PACKAGES = 500
CONFIG_UNIT = "local-ai-update-config.service"
UPDATE_UNIT = "local-ai-update.service"

Log = Callable[[str], None]


def pending_names(ctx: AppContext) -> dict[str, dict[str, Any]]:
    data = store.read_json(store.pending_file(ctx.paths)) or {}
    out: dict[str, dict[str, Any]] = {}
    for pkg in data.get("packages") or []:
        if isinstance(pkg, dict) and isinstance(pkg.get("name"), str):
            out[pkg["name"]] = pkg
    return out


def _check_packages(names: Any, pending: dict[str, dict[str, Any]]) -> list[str]:
    if not isinstance(names, list) or len(names) > MAX_PACKAGES:
        raise UsageError(f"packages: a list of at most {MAX_PACKAGES} names")
    out: list[str] = []
    for name in names:
        if not isinstance(name, str) or not store.PACKAGE_RE.match(name):
            raise UsageError(f"invalid package name {str(name)[:80]!r}")
        if name not in pending:
            raise UsageError(
                f"{name} is not in the pending updates list",
                hint="refresh the list first; only listed packages can be updated",
            )
        if name not in out:
            out.append(name)
    return out


def parse_request(raw: bytes, *, now: float, pending: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Validate a ``request.json`` (strict schema)."""
    data = _load(raw, now)
    action = data.get("action")
    if action not in ACTIONS:
        raise UsageError(f"request: action must be one of {', '.join(ACTIONS)}")
    out: dict[str, Any] = {
        "id": data["id"],
        "action": action,
        "actor": data["actor"],
        "created": data["created"],
    }
    if action == "configure":
        try:
            out["settings"] = UpdatesSettings.model_validate(data.get("settings"))
        except ValidationError as exc:
            raise UsageError(f"request: {validation_text(exc)}") from exc
    elif action == "changelog":
        out["package"] = _check_packages([data.get("package")], pending)[0]
    elif action == "reboot":
        out["force"] = data.get("force") is True
    return out


def parse_run_request(
    raw: bytes, *, now: float, pending: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    data = _load(raw, now)
    scope = data.get("scope")
    if scope not in RUN_SCOPES:
        raise UsageError(f"run request: scope must be one of {', '.join(RUN_SCOPES)}")
    names = _check_packages(data.get("packages") or [], pending) if scope == "packages" else []
    if scope == "packages" and not names:
        raise UsageError("run request: no package selected")
    held = [n for n in names if pending[n].get("held")]
    allow_held = data.get("allow_held") is True
    if held and not allow_held:
        raise UsageError(
            "run request: held packages need the explicit confirmation: " + ", ".join(held)
        )
    return {
        "id": data["id"],
        "actor": data["actor"],
        "created": data["created"],
        "scope": scope,
        "packages": names,
        "allow_held": allow_held,
    }


def _load(raw: bytes, now: float) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise UsageError("request: invalid JSON") from exc
    if not isinstance(data, dict):
        raise UsageError("request: object expected")
    rid = str(data.get("id", ""))
    if not store.REQUEST_ID_RE.match(rid):
        raise UsageError("request: invalid id")
    created = data.get("created")
    if not isinstance(created, int | float) or not now - REQUEST_MAX_AGE <= created <= now + 60:
        raise UsageError("request: expired or from the future")
    actor = "".join(c if c.isalnum() or c in "_.:@-" else "?" for c in str(data.get("actor", "-")))
    return {**data, "id": rid, "actor": actor[:64] or "-", "created": float(created)}


# -- console side ----------------------------------------------------------------------------
class UpdateRequests:
    """Submit a request, start the root unit, follow its progress (console process)."""

    def __init__(self, ctx: AppContext, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self.ctx = ctx
        self.sleep = sleep

    def _write(self, name: str, body: dict[str, Any]) -> str:
        folder = store.request_dir(self.ctx.paths)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = folder / name
        if target.exists():
            age = time.time() - target.stat().st_mtime
            if age < REQUEST_MAX_AGE:
                unit = CONFIG_UNIT if name == REQUEST_FILE else UPDATE_UNIT
                raise UsageError("another request is pending", hint=f"systemctl status {unit}")
            target.unlink(missing_ok=True)  # stale (the unit never ran): replace it
        rid = secrets.token_hex(8)
        body = {"id": rid, "created": time.time(), **body}
        atomic_write(target, json.dumps(body).encode(), 0o600)
        return rid

    def submit(self, action: str, actor: str, **payload: Any) -> str:
        """Validate here too (fast feedback); root validates again."""
        pending = pending_names(self.ctx)
        body = {"action": action, "actor": actor, **payload}
        parse_request(
            json.dumps({**body, "id": "0" * 16, "created": time.time()}).encode(),
            now=time.time(),
            pending=pending,
        )
        return self._write(REQUEST_FILE, body)

    def submit_run(
        self, actor: str, scope: str, packages: list[str] | None = None, *, allow_held: bool = False
    ) -> str:
        pending = pending_names(self.ctx)
        body = {
            "actor": actor,
            "scope": scope,
            "packages": list(packages or []),
            "allow_held": allow_held,
        }
        parse_run_request(
            json.dumps({**body, "id": "0" * 16, "created": time.time()}).encode(),
            now=time.time(),
            pending=pending,
        )
        return self._write(RUN_FILE, body)

    def start(self, unit: str) -> None:
        # Allowed for the console user by the polkit rule (local-ai-* units, verb start).
        self.ctx.cmd.run(["systemctl", "start", "--no-block", unit], timeout=30)

    def result(self, rid: str) -> dict[str, Any] | None:
        if not store.REQUEST_ID_RE.match(rid):
            return None
        return store.read_json(store.results_dir(self.ctx.paths) / f"{rid}.json")

    def follow(
        self, rid: str, emit: Log, cancelled: Callable[[], bool], *, timeout: float, unit: str
    ) -> dict[str, Any]:
        out = store.results_dir(self.ctx.paths)
        log_path = out / f"{rid}.log"
        seen = 0
        deadline = time.monotonic() + timeout
        while True:
            try:
                lines = log_path.read_text("utf-8").splitlines()
            except OSError:
                lines = []
            for line in lines[seen:]:
                emit(line)
            seen = max(seen, len(lines))
            result = self.result(rid)
            if result is not None:
                return result
            if cancelled():
                raise UsageError(
                    "stopped following; the operation continues on the server",
                    hint=f"journalctl -u {unit} -e",
                )
            if time.monotonic() >= deadline:
                raise VerificationError(
                    f"no result from {unit} after {timeout:.0f} s", hint=f"journalctl -u {unit} -e"
                )
            self.sleep(2.0)


# -- root side --------------------------------------------------------------------------------
def _logger(ctx: AppContext, rid: str) -> Log:
    path = store.results_dir(ctx.paths) / f"{rid}.log"

    def log(line: str) -> None:
        ctx.console.info(line)
        store.append_log(path, line)

    return log


def _result(ctx: AppContext, rid: str, result: dict[str, Any]) -> None:
    store.write_json(
        store.results_dir(ctx.paths) / f"{rid}.json",
        {**result, "id": rid, "finished": store.now_iso()},
    )


def consume(ctx: AppContext, name: str) -> bytes | None:
    """Read and delete a request file (``None`` when there is none)."""
    path = store.request_dir(ctx.paths) / name
    if not path.exists() and not path.is_symlink():
        return None
    try:
        return store.read_untrusted(path)
    finally:
        path.unlink(missing_ok=True)


def apply_request(ctx: AppContext, *, now: Callable[[], float] = time.time) -> dict[str, Any]:
    """``local-ai-update-config.service``: run the pending console request (root)."""
    raw = consume(ctx, REQUEST_FILE)
    if raw is None:
        raise UsageError("no pending console request")
    request = parse_request(raw, now=now(), pending=pending_names(ctx))
    rid = request["id"]
    log = _logger(ctx, rid)
    log(f"request {rid} by {request['actor']}: {request['action']}")
    try:
        with store.run_lock(ctx.paths) as acquired:
            if not acquired:
                raise UsageError("an updates run is in progress; retry when it is finished")
            result = _dispatch(ctx, request, log)
    except LocalAIError as exc:
        log(f"FAILED: {exc.message}" + (f" ({exc.hint})" if exc.hint else ""))
        result = {"ok": False, "error": exc.message, "hint": exc.hint}
    result.update(action=request["action"], actor=request["actor"])
    _result(ctx, rid, result)
    if result.get("ok"):
        log("done")
    return result


def _dispatch(ctx: AppContext, request: dict[str, Any], log: Log) -> dict[str, Any]:
    action = request["action"]
    if action == "configure":
        return configure(ctx, request["settings"], log=log)
    if action == "refresh":
        return refresh(ctx, log=log)
    if action == "changelog":
        return changelog(ctx, request["package"], log=log)
    return reboot(ctx, actor=request["actor"], force=request["force"], log=log)


def configure(ctx: AppContext, settings: UpdatesSettings, *, log: Log) -> dict[str, Any]:
    from local_ai_infra.updates.config import apply_updates_config, plan_updates, save_overlay

    full = plan_updates(ctx, settings)
    plan = [c for c in full if c.kind != "package"]
    missing = [c for c in full if c.kind == "package"]
    if missing and settings.installs:
        raise UsageError(
            f"{missing[0].target} is not installed", hint="run 'sudo local-ai install'"
        )
    ctx.start_operation_log("updates-configure")
    with ctx.transaction("updates-configure") as tx:
        save_overlay(ctx, tx, settings)
        done = apply_updates_config(ctx, tx, plan)
    for line in done:
        log(line)
    return {"ok": True, "changes": done, "settings": settings.model_dump(mode="json")}


def refresh(ctx: AppContext, *, log: Log) -> dict[str, Any]:
    from local_ai_infra.updates import packages
    from local_ai_infra.updates.backends import backend_for
    from local_ai_infra.updates.config import effective_settings
    from local_ai_infra.updates.run import execute

    backend = backend_for(ctx)
    settings = effective_settings(ctx)
    for step in backend.refresh_steps():
        log(step.description)
        result = execute(ctx, step, 900.0, dict(backend.env), None)
        if not result.ok:
            raise LocalAIError(
                f"{step.description} failed (exit {result.returncode})",
                hint=((result.stderr or result.stdout).strip().splitlines() or [""])[-1][:200],
            )
    pending = packages.list_pending(backend, settings)
    data = {"refreshed": store.now_iso(), **pending.to_dict()}
    store.write_json(store.pending_file(ctx.paths), data)
    log(f"{data['total']} pending update(s), {data['security']} security, {data['held']} held")
    if pending.error:
        log(f"warning: {pending.error}")
    return {
        "ok": pending.error is None,
        "error": pending.error,
        "total": data["total"],
        "security": data["security"],
        "held": data["held"],
    }


def changelog_file(ctx: AppContext, name: str) -> Path:
    return store.changelog_dir(ctx.paths) / (name.replace(":", "_") + ".json")


def changelog(ctx: AppContext, name: str, *, log: Log) -> dict[str, Any]:
    from local_ai_infra.updates import packages
    from local_ai_infra.updates.backends import backend_for

    entry = pending_names(ctx)[name]
    pkg = packages.PendingPackage(
        name=name,
        candidate=str(entry.get("candidate") or ""),
        installed=str(entry.get("installed") or ""),
        arch=str(entry.get("arch") or ""),
        advisories=[str(a) for a in entry.get("advisories") or []][:20],
    )
    log(f"fetching the changelog of {name} {pkg.candidate}")
    data = packages.fetch_changelog(backend_for(ctx), pkg)
    data["fetched"] = store.now_iso()
    store.write_json(changelog_file(ctx, name), data)
    if data.get("error"):
        log(f"changelog: {data['error']}")
    return {
        "ok": not data.get("error") or bool(data.get("text")),
        "package": name,
        "error": data.get("error"),
    }


def reboot(ctx: AppContext, *, actor: str, force: bool, log: Log) -> dict[str, Any]:
    from local_ai_infra.updates import checks

    active = checks.in_flight(ctx)
    if not force and active is None:
        raise UsageError(
            "cannot tell whether inference requests are in flight (API front unreachable)",
            hint="force the reboot if you accept interrupting them",
        )
    if not force and active:
        raise UsageError(
            f"{active} inference request(s) in flight: reboot refused",
            hint="retry later, or force it",
        )
    log(f"rebooting in 1 minute (requested by {actor}; in flight: {active})")
    ctx.cmd.run(
        ["shutdown", "-r", "+1", f"local-ai: reboot requested by {actor} from the console"],
        timeout=30,
    )
    return {"ok": True, "in_flight": active, "forced": force}


def consume_run_request(
    ctx: AppContext, *, now: Callable[[], float] = time.time
) -> RunOptions | None:
    """``local-ai-update.service``: the console request that started it, if any."""
    from local_ai_infra.updates.run import RunOptions

    raw = consume(ctx, RUN_FILE)
    if raw is None:
        return None
    try:
        request = parse_run_request(raw, now=now(), pending=pending_names(ctx))
    except UsageError as exc:
        ctx.console.warn(f"console run request ignored: {exc.message}")
        try:
            rid = str(json.loads(raw).get("id", ""))
        except (ValueError, AttributeError):
            rid = ""
        if store.REQUEST_ID_RE.match(rid):
            _result(ctx, rid, {"ok": False, "error": exc.message})
        return None
    rid = request["id"]
    return RunOptions(
        trigger="console",
        actor=request["actor"],
        scope=request["scope"],
        packages=tuple(request["packages"]),
        allow_held=request["allow_held"],
        request_id=rid,
        log=_logger(ctx, rid),
    )


def finish_run_request(ctx: AppContext, options: RunOptions, report: dict[str, Any]) -> None:
    if options.request_id is None:
        return
    _result(
        ctx,
        options.request_id,
        {
            "ok": report.get("result") in ("ok", "no-change", "notify", "dry-run"),
            "report": report.get("id"),
            "result": report.get("result"),
            "error": "; ".join(report.get("errors") or [])[:500] or None,
        },
    )


__all__ = [
    "ACTIONS",
    "RUN_SCOPES",
    "UpdateRequests",
    "apply_request",
    "changelog",
    "changelog_file",
    "configure",
    "consume_run_request",
    "finish_run_request",
    "parse_request",
    "parse_run_request",
    "pending_names",
    "reboot",
    "refresh",
]
