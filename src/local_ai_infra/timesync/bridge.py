"""Privilege bridge of the console "Date & time" page (same model as certificate renewal).

The console runs as the unprivileged ``local-ai`` user and never gets root:

1. it validates the operator's input, writes ``request.json`` (0600) into
   ``/var/lib/local-ai/web/time-requests/`` and starts ``local-ai-time-apply.service``
   (root oneshot) through the polkit rule that lets it start ``local-ai-*`` units;
2. the root service (``local-ai time apply-request``) reads the request without following
   symbolic links (regular file, bounded size), **re-validates every field** (time zone
   from the ``zoneinfo`` allow-list, server names/addresses syntax, request age, unknown
   keys refused), deletes it, applies the change through a Transaction and writes progress
   and the result into its own root-owned ``/var/lib/local-ai-time/`` that the console only
   reads.

A request can only set a time zone and/or NTP servers (or restore the defaults); it never
installs a package (``allow_install=False``).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import LocalAIError, UsageError, VerificationError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.settings.time import MAX_SERVERS, validate_servers, validate_zone

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext

TIME_APPLY_UNIT = "local-ai-time-apply.service"
STATE_DIR = "/var/lib/local-ai-time"
REQUEST_FILE = "request.json"
MAX_REQUEST_BYTES = 4096
REQUEST_MAX_AGE = 900.0
REQUEST_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_ALLOWED_KEYS = {"id", "timezone", "servers", "default", "actor", "created"}
Log = Callable[[str], None]


def request_dir(ctx: AppContext) -> Path:
    """Written by the console user, read by the root service."""
    return ctx.paths.state / "web" / "time-requests"


def result_dir(ctx: AppContext) -> Path:
    """Written by the root service (StateDirectory, 0755), read by the console."""
    return ctx.paths.host(STATE_DIR)


def read_untrusted(path: Path, limit: int = MAX_REQUEST_BYTES) -> bytes:
    """Read a file of a directory the console user controls: no symlink, regular, bounded."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError as exc:
        raise UsageError(f"{path.name}: missing") from exc
    except OSError as exc:
        raise UsageError(f"{path.name}: refused ({exc.strerror})") from exc
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        os.close(fd)
        raise UsageError(f"{path.name}: not a regular file of at most {limit} bytes")
    with os.fdopen(fd, "rb") as handle:
        return handle.read(limit + 1)[:limit]


def validate_change(
    timezone: Any = None, servers: Any = None, default: Any = False
) -> dict[str, Any]:
    """Shared by the console (before submitting) and the root service (after reading)."""
    if default not in (True, False):
        raise UsageError("default: true or false")
    out: dict[str, Any] = {"timezone": None, "servers": None, "default": bool(default)}
    if timezone is not None:
        if not isinstance(timezone, str) or len(timezone) > 64:
            raise UsageError("timezone: an IANA name")
        try:
            out["timezone"] = validate_zone(timezone)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
    if servers is not None:
        if not isinstance(servers, list) or len(servers) > MAX_SERVERS:
            raise UsageError(f"servers: a list of at most {MAX_SERVERS} names or addresses")
        if not all(isinstance(s, str) for s in servers):
            raise UsageError("servers: strings only")
        try:
            out["servers"] = list(validate_servers(servers))
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
        if not out["servers"] and not default:
            raise UsageError("servers: at least one, or ask for the distribution defaults")
    if out["servers"] and default:
        raise UsageError("servers and default are mutually exclusive")
    if out["timezone"] is None and out["servers"] is None and not default:
        raise UsageError("nothing to change")
    return out


def parse_request(raw: bytes, *, now: float) -> dict[str, Any]:
    if len(raw) > MAX_REQUEST_BYTES:
        raise UsageError("request: too large")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise UsageError("request: invalid JSON") from exc
    if not isinstance(data, dict):
        raise UsageError("request: object expected")
    unknown = set(data) - _ALLOWED_KEYS
    if unknown:
        raise UsageError(f"request: unknown keys {sorted(unknown)}")
    rid = str(data.get("id", ""))
    if not REQUEST_ID_RE.match(rid):
        raise UsageError("request: invalid id")
    created = data.get("created")
    if not isinstance(created, int | float) or not now - REQUEST_MAX_AGE <= created <= now + 60:
        raise UsageError("request: expired or from the future")
    change = validate_change(data.get("timezone"), data.get("servers"), data.get("default", False))
    actor = str(data.get("actor", "-"))[:64]
    return {
        "id": rid,
        **change,
        "actor": re.sub(r"[^A-Za-z0-9_.:@-]", "?", actor),
        "created": float(created),
    }


def apply_request(
    ctx: AppContext,
    *,
    now: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    sync_timeout: float | None = None,
) -> dict[str, Any]:
    """``local-ai-time-apply.service``: run the pending console request (root)."""
    from local_ai_infra.timesync.service import change_time  # noqa: PLC0415

    folder = request_dir(ctx)
    req_file = folder / REQUEST_FILE
    try:
        request = parse_request(read_untrusted(req_file), now=now())
    finally:
        req_file.unlink(missing_ok=True)
    out = result_dir(ctx)
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / f"request-{request['id']}.log"

    def log(line: str) -> None:
        ctx.console.info(line)
        fd = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(time.strftime("%H:%M:%S ", time.gmtime()) + line + "\n")

    ctx.start_operation_log("time-apply")
    what = []
    if request["timezone"]:
        what.append(f"time zone {request['timezone']}")
    if request["servers"]:
        what.append("NTP servers " + " ".join(request["servers"]))
    if request["default"]:
        what.append("NTP servers: distribution defaults")
    log(f"request {request['id']} by {request['actor']}: {', '.join(what)}")
    result: dict[str, Any]
    try:
        result = change_time(
            ctx,
            timezone=request["timezone"],
            servers=request["servers"],
            default_servers=request["default"],
            allow_install=False,
            sleep=sleep,
            sync_timeout=sync_timeout,
        )
        for step in result.get("steps", []):
            if step.get("changes"):
                log(f"done: {step['description']}")
    except LocalAIError as exc:
        log(f"FAILED: {exc.message}" + (f" ({exc.hint})" if exc.hint else ""))
        result = {"ok": False, "error": exc.message, "hint": exc.hint}
    result["id"] = request["id"]
    atomic_write(out / f"request-{request['id']}.json", json.dumps(result).encode(), 0o644)
    if result.get("ok"):
        log("done")
    return result


def load_result(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


class TimeRequests:
    """Console side of the bridge: submit a request, start the root unit, follow it."""

    def __init__(
        self,
        ctx: AppContext,
        *,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 300.0,
    ) -> None:
        self.ctx = ctx
        self.sleep = sleep
        self.timeout = timeout

    def submit(
        self,
        actor: str,
        *,
        timezone: str | None = None,
        servers: list[str] | None = None,
        default: bool = False,
    ) -> str:
        change = validate_change(timezone, servers, default)
        folder = request_dir(self.ctx)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if (folder / REQUEST_FILE).exists():
            raise UsageError(
                "another date & time request is pending", hint=f"systemctl status {TIME_APPLY_UNIT}"
            )
        rid = secrets.token_hex(8)
        body = {"id": rid, **change, "actor": actor, "created": time.time()}
        atomic_write(folder / REQUEST_FILE, json.dumps(body).encode(), 0o600)
        return rid

    def start(self) -> None:
        # Allowed for the console user by the polkit rule (local-ai-* units, verb start).
        self.ctx.cmd.run(["systemctl", "start", "--no-block", TIME_APPLY_UNIT], timeout=30)

    def follow(self, rid: str, emit: Log, cancelled: Callable[[], bool]) -> dict[str, Any]:
        out = result_dir(self.ctx)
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
            result = load_result(result_path)
            if result is not None:
                return result
            if cancelled():
                raise UsageError(
                    "stopped following; the operation continues on the server",
                    hint=f"journalctl -u {TIME_APPLY_UNIT} -e",
                )
            if time.monotonic() >= deadline:
                raise VerificationError(
                    f"no result from {TIME_APPLY_UNIT} after {self.timeout:.0f} s",
                    hint=f"journalctl -u {TIME_APPLY_UNIT} -e",
                )
            self.sleep(1.0)


def time_apply_unit(*, python: str = "/opt/local-ai/venv/bin/python") -> str:
    """Root oneshot started by the console (reference copy: ``systemd/`` of the repository).

    Hardening differs from the certificate units in one documented point:
    ``ProtectSystem=full`` is not usable because the job edits NTP client files under
    ``/etc`` (``/etc/chrony*``, ``/etc/systemd/timesyncd.conf.d``, ``/etc/local-ai``), so
    ``ProtectSystem=true`` (``/usr`` and ``/boot`` read-only) is used. The time zone itself
    is changed by systemd-timedated over D-Bus, so ``ProtectClock=yes`` stays."""
    return f"""\
# Managed by local-ai-infra ("local-ai web setup"). Do not edit; see
# docs/administration/time.md (security of the console bridge).
[Unit]
Description=local-ai date and time change (console request)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=root
ExecStart={python} -m local_ai_infra.cli.main --json time apply-request
TimeoutStartSec=5min
Environment=PYTHONDONTWRITEBYTECODE=1
NoNewPrivileges=yes
ProtectSystem=true
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@mount @swap @reboot @raw-io @debug @obsolete @cpu-emulation
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
# Root-owned files of the services (journal, backups), chrony's control socket.
CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH CAP_FOWNER
StateDirectory=local-ai-time
StateDirectoryMode=0755
UMask=0022
"""


__all__ = [
    "MAX_REQUEST_BYTES",
    "STATE_DIR",
    "TIME_APPLY_UNIT",
    "TimeRequests",
    "apply_request",
    "parse_request",
    "read_untrusted",
    "request_dir",
    "result_dir",
    "time_apply_unit",
    "validate_change",
]
