"""Hardware inventory for the console: cache, change detection, scheduler, reports.

* The inventory is collected by :mod:`local_ai_infra.hardware` (through
  :class:`~local_ai_infra.webadmin.services.SystemPort`) in a background job, never in a
  request: collection reads sysfs, runs ``nvidia-smi``/``lspci`` and takes seconds.
* The result is cached in ``/var/lib/local-ai/inventory.json`` with ``collected_at``. It is
  a cache of observed facts, not configuration, so it is written atomically but not
  journaled (an hourly refresh would flood the change journal).
* Every refresh is compared with the previous one; changes (GPU disappeared, driver
  updated, RAM changed...) are stored with the cache and shown as dashboard alerts for
  :data:`CHANGE_ALERT_SECONDS`.
* :class:`InventoryScheduler` refreshes at service start and every
  ``web.inventory_refresh_minutes`` (0 = off); its clock is injectable for tests.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.i18n import N_, format_decimal, gettext, ngettext

if TYPE_CHECKING:
    from local_ai_infra.webadmin.jobs import Job, JobHandle, JobManager
    from local_ai_infra.webadmin.services import SystemPort

CHANGE_ALERT_SECONDS = 24 * 3600
GIB = 1024**3

# Display order of the machine sheet (sections absent from an older cache are reported as
# "not collected yet"). Titles and labels are message keys (``N_``): the console translates
# them, the Markdown report stays English.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("platform", N_("Platform")),
    ("os", N_("Operating system")),
    ("cpu", N_("CPU")),
    ("memory", N_("Memory")),
    ("accelerators", N_("Accelerators")),
    ("storage", N_("Storage")),
    ("network", N_("Network")),
    ("software", N_("Software")),
    ("config", N_("local-ai configuration")),
)
VERDICTS = {
    "ready": N_("ready"),
    "ready_with_warnings": N_("ready with warnings"),
    "not_ready": N_("not ready"),
}
"""Readiness verdicts (message keys)."""
ACCELERATOR_KINDS: tuple[tuple[str, str], ...] = (
    ("gpu", N_("GPU")),
    ("npu", N_("NPU")),
    ("tpu", N_("TPU")),
    ("lpu", N_("LPU")),
    ("dpu", N_("DPU")),
    ("other", N_("Other")),
    ("cpu", N_("CPU (inference fallback)")),
)


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def age_text(seconds: float | None) -> str:
    """Age of the inventory for the console (current request's language)."""
    if seconds is None:
        return gettext("unknown age")
    seconds = max(0.0, seconds)
    if seconds < 90:
        return gettext("%(seconds)s s ago", seconds=format_decimal(seconds))
    if seconds < 5400:
        return gettext("%(minutes)s min ago", minutes=format_decimal(seconds / 60))
    if seconds < 172800:
        return gettext("%(hours)s h ago", hours=format_decimal(seconds / 3600, 1))
    days = round(seconds / 86400)
    return ngettext("%(num)d day ago", "%(num)d days ago", days)


# -- change detection ---------------------------------------------------------------------
def _get(data: Mapping[str, Any] | None, *path: str) -> Any:
    node: Any = data
    for key in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node


def _accel_key(acc: Mapping[str, Any], index: int) -> str:
    return str(acc.get("pci_address") or f"{acc.get('kind')}:{acc.get('model')}:{index}")


def _accelerators(inv: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    items = inv.get("accelerators") or []
    return {
        _accel_key(a, i): a
        for i, a in enumerate(items)
        if isinstance(a, Mapping) and a.get("kind") != "cpu"
    }


def diff_inventories(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> list[dict[str, str]]:
    """Changes that matter to an operator, each ``{severity, summary}``."""
    if not old:
        return []
    changes: list[dict[str, str]] = []

    def add(severity: str, summary: str) -> None:
        changes.append({"severity": severity, "summary": summary})

    before, after = _accelerators(old), _accelerators(new)
    for key, acc in before.items():
        if key not in after:
            add(
                "critical",
                f"{str(acc.get('kind', '?')).upper()} disappeared: {acc.get('model')} ({key})",
            )
    for key, acc in after.items():
        if key not in before:
            add("info", f"new {str(acc.get('kind', '?')).upper()}: {acc.get('model')} ({key})")
            continue
        prev = before[key]
        for field, label, severity in (
            ("driver_version", "driver version", "warning"),
            ("cuda_version", "CUDA version", "warning"),
            ("memory_bytes", "memory", "warning"),
            ("usable_for_inference", "usable for inference", "critical"),
            ("pcie_link", "PCIe link", "warning"),
        ):
            if prev.get(field) != acc.get(field) and (field in prev or field in acc):
                add(
                    severity,
                    f"{acc.get('model')} ({key}): {label} changed "
                    f"{_fmt(prev.get(field))} -> {_fmt(acc.get(field))}",
                )
    for path, label, severity in (
        (("memory", "total_bytes"), "RAM", "warning"),
        (("cpu", "model"), "CPU model", "warning"),
        (("cpu", "threads"), "CPU threads", "warning"),
        (("software", "kernel"), "kernel", "info"),
        (("os", "kernel", "release"), "kernel", "info"),
        (("storage", "model_store_total_bytes"), "model store size", "info"),
    ):
        a, b = _get(old, *path), _get(new, *path)
        if a != b and a is not None and b is not None:
            add(severity, f"{label} changed: {_fmt(a)} -> {_fmt(b)}")
    seen: set[str] = set()
    unique = []
    for change in changes:
        if change["summary"] not in seen:
            seen.add(change["summary"])
            unique.append(change)
    return unique


def _fmt(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return str(value).lower() if value is not None else "none"
    if isinstance(value, int) and value >= GIB:
        return f"{value / GIB:.1f} GiB"
    return str(value)


# -- cache --------------------------------------------------------------------------------
class InventoryCache:
    """``/var/lib/local-ai/inventory.json``: last inventory, readiness and detected changes."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError):
            return {"error": f"{self.path} is unreadable; click Refresh to rebuild it"}
        return data if isinstance(data, dict) else {}

    def store(self, collected: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            previous = self.load()
            inventory = dict(collected.get("inventory") or {})
            changes = diff_inventories(previous.get("inventory"), inventory)
            record: dict[str, Any] = {
                "version": 1,
                "collected_at": collected.get("collected_at")
                or inventory.get("collected_at")
                or utc_now_iso(),
                "inventory": inventory,
                "readiness": collected.get("readiness") or {},
                "changes": changes or previous.get("changes", []),
                "changes_detected_at": utc_now_iso()
                if changes
                else previous.get("changes_detected_at"),
                "last_changes_count": len(changes),
            }
            atomic_write(self.path, json.dumps(record, indent=1, default=str).encode(), 0o640)
            return record

    def age(self, data: Mapping[str, Any] | None = None) -> float | None:
        stamp = parse_iso((data or self.load()).get("collected_at"))
        return None if stamp is None else self.clock() - stamp

    def recent_changes(self, data: Mapping[str, Any] | None = None) -> list[dict[str, str]]:
        data = data if data is not None else self.load()
        detected = parse_iso(data.get("changes_detected_at"))
        if detected is None or self.clock() - detected > CHANGE_ALERT_SECONDS:
            return []
        return list(data.get("changes") or [])


# -- jobs and scheduling -------------------------------------------------------------------
class InventoryRefresher:
    """Single-flight refresh: a new request while a refresh runs returns the running job."""

    def __init__(self, system: SystemPort, cache: InventoryCache, jobs: JobManager) -> None:
        self.system = system
        self.cache = cache
        self.jobs = jobs
        self._lock = threading.Lock()
        self._current: str | None = None

    def work(self, job: JobHandle) -> None:
        job.progress(5, "collecting the hardware inventory (read-only)")
        collected = self.system.collect()
        job.check()
        job.progress(80, "evaluating readiness and comparing with the previous inventory")
        record = self.cache.store(collected)
        job.set_result(
            collected_at=record["collected_at"],
            changes=record["last_changes_count"],
            verdict=_get(record, "readiness", "verdict"),
        )
        job.progress(100, f"inventory refreshed ({record['last_changes_count']} change(s))")

    def refresh(
        self, actor: str, wrap: Callable[[Callable[[JobHandle], None]], Any] | None = None
    ) -> Job:
        with self._lock:
            if self._current is not None:
                running = self.jobs.get(self._current)
                if running is not None and running.active:
                    return running
            fn = wrap(self.work) if wrap is not None else self.work
            job = self.jobs.submit("inventory-refresh", "Refresh hardware inventory", actor, fn)
            self._current = job.id
            return job


class InventoryScheduler:
    """Refresh at start, then every ``interval_minutes`` (0 disables the periodic part)."""

    def __init__(
        self,
        refresher: InventoryRefresher,
        interval_minutes: int,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.refresher = refresher
        self.interval = interval_minutes * 60
        self.clock = clock
        self.last_run: float | None = None
        self._stop = threading.Event()

    def due(self) -> bool:
        if self.last_run is None:
            return True
        return self.interval > 0 and self.clock() - self.last_run >= self.interval

    def tick(self) -> str | None:
        """Submit a refresh when due; return its job id."""
        if not self.due():
            return None
        self.last_run = self.clock()
        return self.refresher.refresh("scheduler").id

    def run(self, poll_seconds: float = 30.0) -> None:
        self.tick()
        while not self._stop.wait(poll_seconds):
            self.tick()

    def stop(self) -> None:
        self._stop.set()


# -- presentation helpers -------------------------------------------------------------------
def accelerators_by_kind(inv: Mapping[str, Any]) -> list[tuple[str, list[Mapping[str, Any]]]]:
    items = [a for a in inv.get("accelerators") or [] if isinstance(a, Mapping)]
    groups = []
    for kind, label in ACCELERATOR_KINDS:
        members = [a for a in items if str(a.get("kind", "other")) == kind]
        if members:
            groups.append((label, members))
    known = {k for k, _ in ACCELERATOR_KINDS}
    others = [a for a in items if str(a.get("kind")) not in known]
    if others:
        groups.append((N_("Unclassified"), others))
    return groups


def _same(text: str) -> str:
    return text


def summary(
    record: Mapping[str, Any], translate: Callable[[str], str] = _same
) -> list[tuple[str, str]]:
    """One-screen overview, tolerant of missing sections.

    Labels are English message keys (the console translates them where it shows them);
    ``translate`` (``gettext`` in the console, identity for the Markdown report) applies to
    the words of the values."""
    inv = record.get("inventory") or {}
    rows: list[tuple[str, str]] = []

    def first(*paths: tuple[str, ...]) -> Any:
        for path in paths:
            value = _get(inv, *path)
            if value not in (None, "", [], {}):
                return value
        return None

    host = first(("platform", "hostname"), ("os", "hostname"), ("network", "hostname"))
    product = " ".join(
        str(v)
        for v in (
            first(("platform", "vendor"), ("platform", "sys_vendor")),
            first(("platform", "product"), ("platform", "product_name")),
        )
        if v
    )
    os_name = first(
        ("os", "pretty_name"),
        ("os", "os_release", "PRETTY_NAME"),
        ("os", "distribution", "pretty_name"),
    )
    kernel = first(("os", "kernel", "release"), ("os", "kernel"), ("software", "kernel"))
    cpu = inv.get("cpu") or {}
    mem = first(("memory", "total_bytes"))
    tr = translate
    accels = [
        f"{str(a.get('kind', '?')).upper()}: {a.get('model')}"
        + (f" ({_fmt(a.get('memory_bytes'))})" if a.get("memory_bytes") else "")
        for a in inv.get("accelerators") or []
        if isinstance(a, Mapping) and a.get("kind") != "cpu"
    ]
    store_free = first(("storage", "model_store_free_bytes"))
    store_total = first(("storage", "model_store_total_bytes"))
    verdict = _get(record, "readiness", "verdict")
    cpu_text = (
        tr(N_("%(model)s (%(cores)s cores / %(threads)s threads, %(arch)s)"))
        % {
            "model": cpu.get("model") or tr(N_("unknown")),
            "cores": cpu.get("physical_cores") or "?",
            "threads": cpu.get("threads") or "?",
            "arch": cpu.get("arch") or "?",
        }
        if cpu
        else None
    )
    store_text = (
        tr(N_("%(free)s free of %(total)s"))
        % {"free": _fmt(store_free), "total": _fmt(store_total)}
        if store_total
        else None
    )
    verdict_text = (
        tr(VERDICTS[str(verdict)]) if str(verdict) in VERDICTS else str(verdict).replace("_", " ")
    )
    for label, value in (
        (N_("Host"), host),
        (N_("Product"), product or None),
        (N_("Operating system"), " / ".join(str(v) for v in (os_name, kernel) if v) or None),
        ("CPU", cpu_text),
        (N_("Memory"), _fmt(mem) if mem else None),
        (
            N_("Accelerators"),
            ", ".join(accels) if accels else tr(N_("none detected (CPU inference)")),
        ),
        (N_("Model store"), store_text),
        (N_("Readiness"), verdict_text if verdict else None),
    ):
        rows.append((label, str(value) if value not in (None, "") else tr(N_("not collected yet"))))
    return rows


def markdown_report(record: Mapping[str, Any]) -> str:
    """Plain Markdown machine sheet (download)."""
    lines = [
        "# local-ai machine inventory",
        "",
        f"Collected at: {record.get('collected_at', 'unknown')} (UTC)",
        "",
        "## Summary",
        "",
        "| Item | Value |",
        "|---|---|",
    ]
    lines += [f"| {k} | {_md(v)} |" for k, v in summary(record)]
    inv = record.get("inventory") or {}
    for key, title in SECTIONS:
        lines += ["", f"## {title}", ""]
        value = inv.get(key)
        if value in (None, {}, []):
            lines.append("Not collected yet.")
        else:
            lines += list(_md_value(value, 0))
    readiness = record.get("readiness") or {}
    lines += ["", "## Readiness", "", f"Verdict: **{readiness.get('verdict', 'unknown')}**", ""]
    checks = readiness.get("checks") or []
    if checks:
        lines += ["| Status | Check | Detail | Remediation |", "|---|---|---|---|"]
        lines += [
            f"| {str(c.get('status', '?')).upper()} | {_md(c.get('title'))} | "
            f"{_md(c.get('detail'))} | {_md(c.get('remediation') or '')} |"
            for c in checks
            if isinstance(c, Mapping)
        ]
    rec = readiness.get("recommendation") or {}
    if rec:
        lines += ["", "## Recommendation (estimates, not guarantees)", ""]
        lines += list(_md_value({k: v for k, v in rec.items() if k != "formula"}, 0))
    changes = record.get("changes") or []
    if changes:
        lines += ["", "## Changes detected at the last refresh", ""]
        lines += [f"- {c.get('severity')}: {c.get('summary')}" for c in changes]
    return "\n".join(lines) + "\n"


def _md(value: Any) -> str:
    return str(value if value is not None else "-").replace("|", "\\|").replace("\n", " ")


def _md_value(value: Any, depth: int) -> Iterable[str]:
    pad = "  " * depth
    if isinstance(value, Mapping):
        for k, v in value.items():
            if isinstance(v, (Mapping, list)) and v:
                yield f"{pad}- **{k}**:"
                yield from _md_value(v, depth + 1)
            else:
                shown = _fmt(v) if isinstance(v, int) and "bytes" in k else v
                yield f"{pad}- **{k}**: {_md(shown)}"
    elif isinstance(value, list):
        for i, item in enumerate(value):
            if isinstance(item, (Mapping, list)):
                yield f"{pad}- item {i + 1}:"
                yield from _md_value(item, depth + 1)
            else:
                yield f"{pad}- {_md(item)}"
    else:
        yield f"{pad}{_md(value)}"
