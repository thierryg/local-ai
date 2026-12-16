# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""Pre-checks, health snapshots (before/after), in-flight requests and stale libraries.

Every probe is best effort and injectable (:class:`Probes`): tests replace them, the root
service uses the defaults. A post-check *regression* is a check that passed before the
update and fails after it; a check that was already failing is reported, not blamed on the
update.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from local_ai_infra.updates.backends import RUNTIME_UNITS, Backend

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.updates import UpdatesSettings

PM_PROCESSES = frozenset(
    {
        "apt",
        "apt-get",
        "aptitude",
        "dpkg",
        "unattended-upgr",
        "dnf",
        "dnf5",
        "yum",
        "rpm",
        "zypper",
        "pacman",
        "dnf-automatic",
        "packagekitd",
    }
)
"""``/proc/<pid>/comm`` (15 characters) of package managers that hold the database."""
LOCAL_AI_BUSY = re.compile(
    r"local_ai_infra\.cli\.main.*\b(install|uninstall|rollback|upgrade)\b|"
    r"\blocal-ai\b.*\b(install|uninstall|rollback|upgrade)\b"
)
JOURNAL_RECENT = 24 * 3600.0
API_UNIT = "local-ai-api.service"
SELF_UNITS = ("local-ai-update.service", "local-ai-update-config.service")


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


# -- pre-checks -------------------------------------------------------------------------------
def free_mb(path: Path) -> int | None:
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    return int(st.f_bavail * st.f_frsize // (1024 * 1024))


def _proc_entries(ctx: AppContext) -> list[Path]:
    proc = ctx.paths.host("/proc")
    try:
        return [p for p in proc.iterdir() if p.name.isdigit()]
    except OSError:
        return []


def busy_processes(ctx: AppContext) -> list[str]:
    """Running package managers (``name[pid]``), excluding this process tree."""
    me = {os.getpid(), os.getppid()}
    out = []
    for entry in _proc_entries(ctx):
        if int(entry.name) in me:
            continue
        try:
            comm = (entry / "comm").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if comm in PM_PROCESSES:
            out.append(f"{comm}[{entry.name}]")
    return out


def locked_files(ctx: AppContext, files: tuple[str, ...]) -> list[str]:
    """Lock files currently held (``/proc/locks`` lists the inode of every POSIX lock)."""
    try:
        text = ctx.paths.host("/proc/locks").read_text(encoding="utf-8")
    except OSError:
        return []
    inodes = set()
    for line in text.splitlines():
        parts = line.split()
        dev = next((p for p in parts if p.count(":") == 2), None)
        if dev:
            inodes.add(dev.rsplit(":", 1)[1])
    out = []
    for absolute in files:
        try:
            ino = str(ctx.paths.host(absolute).stat().st_ino)
        except OSError:
            continue
        if ino in inodes:
            out.append(absolute)
    return out


def local_ai_operations(ctx: AppContext) -> list[str]:
    """Other local-ai mutating commands running now (install, rollback...)."""
    me = {os.getpid(), os.getppid()}
    out = []
    for entry in _proc_entries(ctx):
        if int(entry.name) in me:
            continue
        try:
            cmdline = (
                (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            )
        except OSError:
            continue
        if " updates " in f" {cmdline} ":
            continue
        if LOCAL_AI_BUSY.search(cmdline):
            out.append(f"{cmdline.strip()[:80]} [{entry.name}]")
    return out


def failed_journals(ctx: AppContext, now: float) -> list[str]:
    """Recent local-ai operations left in a failed state (``core.transaction`` journal)."""
    out = []
    try:
        files = list(ctx.paths.journal.glob("*.json"))
    except OSError:
        return []
    for path in files:
        try:
            if now - path.stat().st_mtime > JOURNAL_RECENT:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("status") in (
            "rollback-failed",
            "failed-no-rollback",
        ):
            out.append(f"{data.get('name')} {data.get('op_id')} ({data.get('status')})")
    return out


def prechecks(
    ctx: AppContext,
    backend: Backend,
    settings: UpdatesSettings,
    *,
    now: float,
    space: Callable[[Path], int | None] = free_mb,
) -> list[Check]:
    checks: list[Check] = []
    for mount, need in (
        ("/", settings.min_free_mb),
        ("/var", settings.min_free_mb),
        ("/boot", 100),
    ):
        path = ctx.paths.host(mount)
        if mount != "/" and not path.is_dir():
            continue
        free = space(path)
        if free is None:
            checks.append(Check(f"free space {mount}", True, "unknown (statvfs failed)"))
        else:
            checks.append(
                Check(f"free space {mount}", free >= need, f"{free} MiB free, {need} MiB needed")
            )
    procs = busy_processes(ctx)
    locks = locked_files(ctx, backend.lock_files())
    busy = procs + locks
    checks.append(
        Check(
            "package manager idle",
            not busy,
            ("busy: " + ", ".join(busy)) if busy else "no package manager running",
        )
    )
    extra = backend.busy_extra()
    if extra:
        checks.append(Check("package database consistent", False, extra))
    ops = local_ai_operations(ctx)
    checks.append(
        Check(
            "no local-ai operation in progress",
            not ops,
            ("running: " + "; ".join(ops)) if ops else "none",
        )
    )
    journals = failed_journals(ctx, now)
    checks.append(
        Check(
            "no failed local-ai operation (24 h)",
            not journals,
            ("left failed: " + "; ".join(journals) + " (see 'local-ai rollback')")
            if journals
            else "none",
        )
    )
    return checks


# -- health snapshots ---------------------------------------------------------------------------
def active_units(ctx: AppContext) -> list[str]:
    result = ctx.cmd.run(
        [
            "systemctl",
            "list-units",
            "--type=service",
            "--state=active",
            "--no-legend",
            "--plain",
            "local-ai-*",
            "ollama.service",
        ],
        mutating=False,
        check=False,
        timeout=30,
    )
    units = []
    for line in result.stdout.splitlines():
        name = line.split()[0] if line.split() else ""
        if name.endswith(".service") and name not in SELF_UNITS:
            units.append(name)
    return sorted(set(units))


def api_port(ctx: AppContext) -> int:
    try:
        from local_ai_infra.apifront.server import front_settings_for

        return int(front_settings_for(ctx).internal_port)
    except Exception:  # noqa: BLE001 - optional subsystem, default port
        return 8081


def _http_get(url: str, timeout: float = 5.0) -> tuple[int | None, str]:
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.get(url, headers={"Host": "127.0.0.1"})
    except httpx.HTTPError as exc:
        return None, type(exc).__name__
    return response.status_code, response.text[:200_000]


def health_snapshot(ctx: AppContext) -> dict[str, Check]:
    """Checks compared before/after: units, runtimes /health, API front /readyz, GPU."""
    out: dict[str, Check] = {}
    for unit in active_units(ctx):
        out[f"unit {unit}"] = Check(f"unit {unit}", True, "active")
    try:
        from local_ai_infra.runtimes import get_runtime, runtime_names

        for name in runtime_names():
            runtime = get_runtime(name)
            if not runtime.config(ctx.settings).enabled:
                continue
            if not runtime.detect(ctx).installed:
                continue
            health = runtime.health(ctx)
            bad = [h for h in health if not h.ok]
            detail = "; ".join(f"{h.url} -> {h.status or h.detail}" for h in bad) or "healthy"
            out[f"runtime {name}"] = Check(f"runtime {name}", bool(health) and not bad, detail)
    except Exception as exc:  # noqa: BLE001 - best effort, reported
        out["runtimes"] = Check("runtimes", False, f"probe failed: {type(exc).__name__}: {exc}")
    if ctx.paths.systemd_units.joinpath(API_UNIT).exists():
        url = f"http://127.0.0.1:{api_port(ctx)}/readyz"
        status, _ = _http_get(url)
        out["api /readyz"] = Check("api /readyz", status == 200, f"{url} -> {status}")
    if ctx.cmd.which("nvidia-smi"):
        result = ctx.cmd.run(["nvidia-smi", "-L"], mutating=False, check=False, timeout=60)
        tail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
        out["gpu nvidia-smi"] = Check("gpu nvidia-smi", result.ok, tail[0][:200])
    return out


def regressions(before: dict[str, Check], after: dict[str, Check]) -> list[dict[str, Any]]:
    """Every check of either snapshot, with a ``regression`` flag."""
    rows = []
    for name in sorted(set(before) | set(after)):
        b, a = before.get(name), after.get(name)
        if a is None and b is not None and b.ok and name.startswith("unit "):
            a = Check(name, False, "no longer active")
        shown = a or b
        rows.append(
            {
                "name": name,
                "before": b.ok if b else None,
                "after": a.ok if a else None,
                "detail": shown.detail if shown else "",
                "regression": bool(b and b.ok and (a is None or not a.ok)),
            }
        )
    return rows


# -- in-flight requests ------------------------------------------------------------------
def in_flight(ctx: AppContext) -> int | None:
    """Requests being proxied by the API front (``local_ai_api_in_flight_requests``).

    ``None`` = unknown (API front absent or unreachable): callers must not reboot."""
    if not ctx.paths.systemd_units.joinpath(API_UNIT).exists():
        return None
    status, text = _http_get(f"http://127.0.0.1:{api_port(ctx)}/metrics")
    if status != 200:
        return None
    total = 0.0
    for line in text.splitlines():
        if line.startswith("local_ai_api_in_flight_requests"):
            try:
                total += float(line.rsplit(" ", 1)[1])
            except (IndexError, ValueError):
                continue
    return int(total)


# -- stale libraries, DKMS ---------------------------------------------------------------
def main_pid(ctx: AppContext, unit: str) -> int | None:
    result = ctx.cmd.run(
        ["systemctl", "show", "--property=MainPID", "--value", unit],
        mutating=False,
        check=False,
        timeout=30,
    )
    text = result.stdout.strip()
    return int(text) if text.isdigit() and int(text) > 0 else None


def uses_deleted_libraries(ctx: AppContext, pid: int) -> bool:
    try:
        maps = ctx.paths.host(f"/proc/{pid}/maps").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(".so" in line and line.endswith("(deleted)") for line in maps.splitlines())


def stale_units(ctx: AppContext, units: list[str]) -> list[str]:
    out = []
    for unit in units:
        pid = main_pid(ctx, unit)
        if pid is not None and uses_deleted_libraries(ctx, pid):
            out.append(unit)
    return out


def restartable(unit: str) -> bool:
    return unit not in RUNTIME_UNITS and unit not in SELF_UNITS


def modules_dirs(ctx: AppContext) -> set[str]:
    out: set[str] = set()
    for base in ("/lib/modules", "/usr/lib/modules"):
        path = ctx.paths.host(base)
        try:
            out.update(p.name for p in path.iterdir() if p.is_dir())
        except OSError:
            continue
    return out


def dkms_problems(ctx: AppContext, new_kernels: list[str]) -> list[str]:
    """DKMS modules installed for the running kernel but not built for a new one."""
    if not new_kernels or ctx.cmd.which("dkms") is None:
        return []
    result = ctx.cmd.run(["dkms", "status"], mutating=False, check=False, timeout=120)
    if not result.ok:
        return [f"dkms status failed (exit {result.returncode})"]
    running = os.uname().release
    installed: dict[str, set[str]] = {}
    for line in result.stdout.splitlines():
        match = re.match(r"^([^,]+),\s*([^,]+),\s*([^:]+):\s*installed", line.strip())
        if match:
            installed.setdefault(match[1].strip(), set()).add(match[2].strip())
    problems = []
    for module, kernels in installed.items():
        if running not in kernels:
            continue
        for kernel in new_kernels:
            if kernel not in kernels:
                problems.append(f"DKMS module {module} is not built for the new kernel {kernel}")
    return problems


@dataclass
class Probes:
    """Injectable probes (tests replace them)."""

    health: Callable[[AppContext], dict[str, Check]] = health_snapshot
    in_flight: Callable[[AppContext], int | None] = in_flight
    free_space: Callable[[Path], int | None] = free_mb
    stale_units: Callable[[AppContext, list[str]], list[str]] = stale_units
    extra: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "Check",
    "Probes",
    "active_units",
    "busy_processes",
    "dkms_problems",
    "failed_journals",
    "free_mb",
    "health_snapshot",
    "in_flight",
    "local_ai_operations",
    "locked_files",
    "modules_dirs",
    "prechecks",
    "regressions",
    "restartable",
    "stale_units",
]
