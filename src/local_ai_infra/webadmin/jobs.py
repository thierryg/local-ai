"""Background job manager for long admin operations (model download, model switch...).

* Bounded: a fixed thread pool (``workers``) and at most ``max_jobs`` retained records.
* Observable: each job has a status, an optional percentage and the last log lines; the
  UI polls ``/admin/jobs/<id>`` with htmx.
* Cancellable: cooperative, through :meth:`JobHandle.cancelled` checked by the work.
* Persisted (minimal): a JSON summary in ``/var/lib/local-ai/web/jobs.json`` so the job
  list survives a restart; jobs still running at shutdown are reported ``interrupted``.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.console import redact
from local_ai_infra.core.errors import LocalAIError, UsageError
from local_ai_infra.core.transaction import atomic_write

ACTIVE = ("queued", "running")
FINAL = ("succeeded", "failed", "cancelled", "interrupted")


class JobCancelled(LocalAIError):
    """Raised by :meth:`JobHandle.check` when cancellation was requested."""


@dataclass
class Job:
    id: str
    kind: str
    title: str
    actor: str
    status: str = "queued"
    progress: float | None = None
    message: str = ""
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=400))
    result: dict[str, Any] = field(default_factory=dict)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def active(self) -> bool:
        return self.status in ACTIVE

    def to_dict(self, *, with_lines: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "actor": self.actor,
            "status": self.status,
            "progress": self.progress,
            "message": self.message,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "result": self.result,
            "cancel_requested": self.cancel_event.is_set(),
        }
        if with_lines:
            data["lines"] = list(self.lines)
        return data


class JobHandle:
    """What a job function receives: progress reporting and cancellation checks."""

    def __init__(self, job: Job, on_change: Callable[[], None]) -> None:
        self._job = job
        self._on_change = on_change

    @property
    def id(self) -> str:
        return self._job.id

    def log(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S", time.gmtime())
        for part in redact(str(line)).splitlines() or [""]:
            self._job.lines.append(f"{stamp} {part}")
        self._job.message = redact(str(line)).splitlines()[-1] if line else self._job.message

    def progress(self, percent: float | None, message: str | None = None) -> None:
        if percent is not None:
            self._job.progress = max(0.0, min(100.0, float(percent)))
        if message:
            self.log(message)

    def cancelled(self) -> bool:
        return self._job.cancel_event.is_set()

    def check(self) -> None:
        if self.cancelled():
            raise JobCancelled("cancelled by operator")

    def set_result(self, **values: Any) -> None:
        self._job.result.update(values)


JobFunction = Callable[[JobHandle], None]


class JobManager:
    def __init__(
        self,
        *,
        workers: int = 2,
        max_jobs: int = 100,
        state_file: Path | None = None,
    ) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="lai-job")
        self.max_jobs = max_jobs
        self.state_file = state_file
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._load()

    # -- persistence ----------------------------------------------------------------------
    def _load(self) -> None:
        if self.state_file is None or not self.state_file.exists():
            return
        try:
            items = json.loads(self.state_file.read_text(encoding="utf-8")).get("jobs", [])
        except (OSError, json.JSONDecodeError, AttributeError):
            return  # a corrupt summary is not worth refusing to start; it is rewritten
        for item in items[-self.max_jobs :]:
            job = Job(
                id=str(item["id"]),
                kind=str(item.get("kind", "?")),
                title=str(item.get("title", "")),
                actor=str(item.get("actor", "-")),
                status=str(item.get("status", "interrupted")),
                progress=item.get("progress"),
                message=str(item.get("message", "")),
                created=float(item.get("created") or 0),
                started=item.get("started"),
                finished=item.get("finished"),
                result=dict(item.get("result") or {}),
            )
            job.lines.extend(str(x) for x in item.get("lines", []))
            if job.status in ACTIVE:
                job.status = "interrupted"
                job.message = "console restarted while the job was running"
            self._jobs[job.id] = job

    def _persist(self) -> None:
        if self.state_file is None:
            return
        with self._lock:
            items = [j.to_dict() for j in self._jobs.values()]
        for item in items:
            item["lines"] = item["lines"][-20:]
        try:
            atomic_write(self.state_file, json.dumps({"jobs": items}).encode(), 0o600)
        except OSError:
            # State persistence is best effort: the job itself already ran or failed.
            return

    # -- API --------------------------------------------------------------------------------
    def submit(self, kind: str, title: str, actor: str, fn: JobFunction) -> Job:
        with self._lock:
            running = [j for j in self._jobs.values() if j.active]
            if len(running) >= self.max_jobs // 2:
                raise UsageError("too many jobs in progress", hint="wait for jobs to finish")
            job = Job(id=secrets.token_hex(8), kind=kind, title=title, actor=actor)
            self._jobs[job.id] = job
            self._trim()
        self._persist()
        self._pool.submit(self._run, job, fn)
        return job

    def _trim(self) -> None:
        while len(self._jobs) > self.max_jobs:
            victim = next((k for k, j in self._jobs.items() if not j.active), None)
            if victim is None:
                break
            del self._jobs[victim]

    def _run(self, job: Job, fn: JobFunction) -> None:
        handle = JobHandle(job, self._persist)
        if job.cancel_event.is_set():
            job.status, job.finished = "cancelled", time.time()
            self._persist()
            return
        job.status, job.started = "running", time.time()
        self._persist()
        try:
            fn(handle)
        except JobCancelled as exc:
            job.status = "cancelled"
            handle.log(str(exc))
        except LocalAIError as exc:
            job.status = "failed"
            handle.log(f"error: {exc.message}" + (f" (hint: {exc.hint})" if exc.hint else ""))
        except Exception as exc:  # noqa: BLE001 - a job must never kill the worker silently
            job.status = "failed"
            handle.log(f"unexpected error: {type(exc).__name__}: {exc}")
        else:
            job.status = "cancelled" if handle.cancelled() else "succeeded"
            if job.status == "succeeded" and job.progress is not None:
                job.progress = 100.0
        job.finished = time.time()
        self._persist()

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        with self._lock:
            return list(reversed(self._jobs.values()))

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or not job.active:
            return False
        job.cancel_event.set()
        return True

    def wait(self, job_id: str, timeout: float = 10.0) -> Job | None:
        """Block until the job is final (tests and CLI)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.get(job_id)
            if job is None or not job.active:
                return job
            time.sleep(0.01)
        return self.get(job_id)

    def shutdown(self) -> None:
        for job in self.list():
            if job.active:
                job.cancel_event.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._persist()
