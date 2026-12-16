"""Privilege bridge of component updates (same pattern as ``webadmin.certrenew``).

The console (user ``local-ai``) never gets root. It writes a request into
``/var/lib/local-ai/web/component-requests/request.json`` and starts
``local-ai-component-update.service`` (root, oneshot) through the polkit rule that already
lets it start ``local-ai-*`` units. That service:

1. reads the request strictly (no symlink, bounded size, fresh, known fields only);
2. **re-checks the component against the official source itself** (the console's cache is
   written by the unprivileged account and is not trusted) and refuses when the candidate's
   fingerprint (pin + integrity data) differs from the one the administrator reviewed;
3. plans again (security floor, disk space, license acceptance, IaC warning) and runs the
   safe-apply workflow; progress and result go to its own root-owned
   ``/var/lib/local-ai-components/`` that the console only reads.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.model import COMPONENT_ID_RE
from local_ai_infra.core.errors import LocalAIError, UsageError, VerificationError
from local_ai_infra.core.transaction import atomic_write

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext

UPDATE_UNIT = "local-ai-component-update.service"
OUT_DIR = "/var/lib/local-ai-components"
REQUEST_MAX_AGE = 900.0
MAX_REQUEST_BYTES = 8 * 1024
REQUEST_ID_RE = re.compile(r"^[a-f0-9]{16}$")
FINGERPRINT_RE = re.compile(r"^[a-f0-9]{64}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$")
ACTIONS = ("update", "rollback")
Log = Callable[[str], None]


def request_dir(ctx: AppContext) -> Path:
    """Written by the console user, read by the root service."""
    return ctx.paths.state / "web" / "component-requests"


def out_dir(ctx: AppContext) -> Path:
    return ctx.paths.host(OUT_DIR)


def _read_untrusted(path: Path, limit: int) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError as exc:
        raise UsageError(f"{path.name}: missing") from exc
    except OSError as exc:
        raise UsageError(f"{path.name}: refused ({exc.strerror})") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise UsageError(f"{path.name}: not a regular file of at most {limit} bytes")
        return handle.read(limit + 1)[:limit]


def parse_request(raw: bytes, *, now: float) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise UsageError("request: invalid JSON") from exc
    if not isinstance(data, dict):
        raise UsageError("request: object expected")
    rid, action = str(data.get("id", "")), data.get("action")
    if not REQUEST_ID_RE.match(rid):
        raise UsageError("request: invalid id")
    if action not in ACTIONS:
        raise UsageError("request: action must be update or rollback")
    component = str(data.get("component", ""))
    if not COMPONENT_ID_RE.match(component):
        raise UsageError("request: invalid component")
    version = data.get("version")
    fingerprint = data.get("fingerprint")
    if action == "update":
        if not isinstance(version, str) or not VERSION_RE.match(version):
            raise UsageError("request: invalid version")
        if not isinstance(fingerprint, str) or not FINGERPRINT_RE.match(fingerprint):
            raise UsageError("request: invalid fingerprint")
    created = data.get("created")
    if not isinstance(created, int | float) or not now - REQUEST_MAX_AGE <= created <= now + 60:
        raise UsageError("request: expired or from the future")
    actor = re.sub(r"[^A-Za-z0-9_.:@-]", "?", str(data.get("actor", "-"))[:64])
    reason = str(data.get("reason", ""))[:500].replace("\r", " ").replace("\n", " ")
    return {
        "id": rid,
        "action": action,
        "component": component,
        "version": version if action == "update" else None,
        "fingerprint": fingerprint if action == "update" else None,
        "accept_license": data.get("accept_license") is True,
        "reason": reason,
        "actor": actor,
        "created": float(created),
    }


@dataclass
class FileJob:
    """JobLike sink of the root service: lines to the request log the console follows."""

    path: Path
    id: str
    result: dict[str, Any] = field(default_factory=dict)
    echo: Log | None = None

    def log(self, line: str) -> None:
        if self.echo is not None:
            self.echo(line)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(time.strftime("%H:%M:%S ", time.gmtime()) + line + "\n")

    def progress(self, percent: float | None, message: str | None = None) -> None:
        if message:
            self.log(message)

    def check(self) -> None:
        return None

    def set_result(self, **values: Any) -> None:
        self.result.update(values)


Runner = Callable[["AppContext", dict[str, Any], FileJob], dict[str, Any]]


def run_request(ctx: AppContext, request: dict[str, Any], job: FileJob) -> dict[str, Any]:
    """Re-check from the official source, verify the fingerprint, plan, apply."""
    from local_ai_infra.components import updates  # noqa: PLC0415

    ctx.assume_yes = True  # the administrator confirmed in the console (audited)
    component = request["component"]
    if request["action"] == "rollback":
        plan = updates.plan_rollback(ctx, component)
    else:
        job.log(f"re-checking {component} against the official source")
        status = updates.check(ctx, force=True, ids=[component], log=job.log).get(component)
        if status is not None and status.error:
            raise VerificationError(f"{component}: source check failed: {status.error}")
        plan = updates.plan_update(ctx, component, request["version"])
        if plan.candidate.fingerprint != request["fingerprint"]:
            raise VerificationError(
                f"{component} {request['version']}: the pin or integrity data changed since "
                "the review (fingerprint mismatch): nothing was changed",
                hint="review the update again in the console",
            )
    return updates.apply_update(
        ctx,
        plan,
        job,
        actor=request["actor"],
        reason=request["reason"],
        source="console",
        accept_license=request["accept_license"],
    )


def apply_request(
    ctx: AppContext, *, now: Callable[[], float] = time.time, runner: Runner = run_request
) -> dict[str, Any]:
    """``local-ai-component-update.service``: run the pending console request (root)."""
    folder = request_dir(ctx)
    req_file = folder / "request.json"
    try:
        request = parse_request(_read_untrusted(req_file, MAX_REQUEST_BYTES), now=now())
    finally:
        req_file.unlink(missing_ok=True)
    out = out_dir(ctx)
    out.mkdir(parents=True, exist_ok=True)
    job = FileJob(out / f"request-{request['id']}.log", f"bridge-{request['id']}",
                  echo=ctx.console.info)  # fmt: skip
    ctx.start_operation_log(f"component-{request['action']}")
    job.log(f"request {request['id']} by {request['actor']}: {request['action']} "
            f"{request['component']} {request['version'] or ''}".rstrip())  # fmt: skip
    result: dict[str, Any]
    try:
        result = runner(ctx, request, job)
        result = {**result, "ok": True}
    except LocalAIError as exc:
        job.log(f"FAILED: {exc.message}" + (f" ({exc.hint})" if exc.hint else ""))
        result = {"ok": False, "error": exc.message, "hint": exc.hint, **job.result}
    except Exception as exc:  # noqa: BLE001 - reported to the console, never left pending
        job.log(f"FAILED: {type(exc).__name__}: {exc}")
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500], **job.result}
    result["id"] = request["id"]
    atomic_write(out / f"request-{request['id']}.json", json.dumps(result).encode(), 0o644)
    if result.get("ok"):
        job.log("done")
    return result


class ComponentRequests:
    """Console side of the bridge: submit a request, start the root unit, follow it."""

    def __init__(
        self,
        ctx: AppContext,
        *,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 7200.0,
    ) -> None:
        self.ctx = ctx
        self.sleep = sleep
        self.timeout = timeout

    def submit(self, action: str, actor: str, component: str, **fields: Any) -> str:
        folder = request_dir(self.ctx)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if (folder / "request.json").exists():
            raise UsageError("another component update is pending",
                             hint=f"systemctl status {UPDATE_UNIT}")  # fmt: skip
        rid = secrets.token_hex(8)
        body = {"id": rid, "action": action, "component": component, "actor": actor,
                "created": time.time(), **fields}  # fmt: skip
        parse_request(json.dumps(body).encode(), now=time.time())  # same validation as root
        atomic_write(folder / "request.json", json.dumps(body).encode(), 0o600)
        return rid

    def start(self) -> None:
        # Allowed for the console user by the polkit rule (local-ai-* units, verb start).
        self.ctx.cmd.run(["systemctl", "start", "--no-block", UPDATE_UNIT], timeout=30)

    def follow(self, rid: str, emit: Log, cancelled: Callable[[], bool]) -> dict[str, Any]:
        out = out_dir(self.ctx)
        log_path, result_path = out / f"request-{rid}.log", out / f"request-{rid}.json"
        seen = 0
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                lines = log_path.read_text("utf-8").splitlines()
            except OSError:
                lines = []
            for line in lines[seen:]:
                emit(line)
            seen = max(seen, len(lines))
            try:
                result: dict[str, Any] = json.loads(result_path.read_text("utf-8"))
            except (OSError, ValueError):
                result = {}
            if result:
                return result
            if cancelled():
                raise UsageError("stopped following; the update continues on the server",
                                 hint=f"journalctl -u {UPDATE_UNIT} -e")  # fmt: skip
            if time.monotonic() >= deadline:
                raise VerificationError(f"no result from {UPDATE_UNIT} after {self.timeout:.0f} s",
                                        hint=f"journalctl -u {UPDATE_UNIT} -e")  # fmt: skip
            self.sleep(1.0)


__all__ = [
    "OUT_DIR",
    "UPDATE_UNIT",
    "ComponentRequests",
    "FileJob",
    "apply_request",
    "parse_request",
    "request_dir",
    "run_request",
]
