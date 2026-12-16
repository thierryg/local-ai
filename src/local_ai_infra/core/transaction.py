"""Transactional changes with backup, journal and rollback (Command pattern).

Every mutating step of an operation is recorded as an :class:`Action` that knows how to
undo itself. If any step fails, or SIGINT/SIGTERM arrives, the :class:`Transaction` undoes
the completed actions in reverse order. The journal is also persisted to
``/var/lib/local-ai/journal/<op-id>.json`` so ``local-ai rollback <op-id>`` can undo a
committed operation later.

File safety policy
------------------
* Writes are atomic (temporary file in the same directory, ``fsync``, ``rename``).
* An existing file is always copied to ``/var/backups/local-ai/<op-id>/`` before change.
* A file the tool did not write (or that an operator edited since) is **never overwritten
  silently**: :class:`~local_ai_infra.core.errors.ConflictError` is raised unless the caller
  passes ``overwrite=True`` (the ``--force`` option, which still backs the file up).
* Managed files are tracked with the SHA-256 of what the tool last wrote
  (``/var/lib/local-ai/managed-files.json``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import signal
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import FrameType
from typing import Any, Literal

from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import (
    ConflictError,
    InterruptedOperation,
    LocalAIError,
    RollbackError,
)
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.runner import CommandRunner


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Write ``data`` to ``path`` atomically with permissions ``mode``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


class ManagedFiles:
    """Registry of files written by the tool, keyed by absolute path."""

    def __init__(self, paths: Paths) -> None:
        self._file = paths.state / "managed-files.json"

    def readable(self) -> bool:
        """False for a process that may not read the registry (the console's service
        account: the registry is root's safety net against overwriting foreign files)."""
        return not self._file.exists() or os.access(self._file, os.R_OK)

    def load(self) -> dict[str, str]:
        if not self._file.exists():
            return {}
        try:
            text = self._file.read_text(encoding="utf-8")
        except PermissionError:
            return {}
        data: dict[str, str] = json.loads(text)
        return data

    def digest(self, path: Path) -> str | None:
        return self.load().get(str(path))

    def record(self, path: Path, digest: str | None) -> None:
        data = self.load()
        if digest is None:
            data.pop(str(path), None)
        else:
            data[str(path)] = digest
        if not self.readable():
            return  # not ours to update (see readable)
        try:
            atomic_write(self._file, json.dumps(data, indent=2, sort_keys=True).encode(), 0o640)
        except PermissionError:
            return


@dataclass
class Action:
    """One undoable step. ``undo`` is not serialized; ``kind``/``details`` are."""

    kind: str
    description: str
    details: dict[str, Any] = field(default_factory=dict)
    undo: Callable[[], None] | None = field(default=None, repr=False)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("undo", None)
        return data


class Transaction:
    """Context manager grouping undoable actions of one operation.

    Usage::

        with Transaction(ctx_paths, console, runner, name="install") as tx:
            tx.write_file(unit_path, text.encode(), mode=0o644)
            tx.run(["systemctl", "daemon-reload"])
            tx.run(["systemctl", "enable", "--now", "x"],
                   undo=["systemctl", "disable", "--now", "x"])
    """

    def __init__(
        self,
        paths: Paths,
        console: Console,
        runner: CommandRunner,
        *,
        name: str,
        dry_run: bool = False,
        overwrite: bool = False,
        rollback_on_error: bool = True,
    ) -> None:
        self.paths = paths
        self.console = console
        self.runner = runner
        self.name = name
        self.dry_run = dry_run
        self.overwrite = overwrite
        self.rollback_on_error = rollback_on_error
        self.op_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + uuid.uuid4().hex[:6]
        self.actions: list[Action] = []
        self.managed = ManagedFiles(paths)
        self._old_handlers: dict[int, Any] = {}

    # -- context management -----------------------------------------------------------
    def __enter__(self) -> Transaction:
        self.console.debug(f"transaction {self.name} op-id={self.op_id}")
        for signum in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(ValueError):  # not in main thread
                self._old_handlers[signum] = signal.signal(signum, self._on_signal)
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> Literal[False]:
        for signum, handler in self._old_handlers.items():
            signal.signal(signum, handler)
        if exc is None:
            self._persist("committed")
            if self.actions and not self.dry_run:
                self.console.verbose(
                    f"operation {self.op_id} committed ({len(self.actions)} steps)"
                )
            return False
        if self.dry_run or not self.rollback_on_error:
            if not self.dry_run:
                self._persist("failed-no-rollback")
                self.console.warn(
                    f"rollback disabled: changes of {self.op_id} were left in place "
                    f"(undo later with: local-ai rollback {self.op_id})"
                )
            return False
        self.console.warn(f"operation failed, rolling back {len(self.actions)} step(s)")
        self.rollback()
        return False

    def _on_signal(self, signum: int, _frame: FrameType | None) -> None:
        raise InterruptedOperation(f"received signal {signal.Signals(signum).name}")

    # -- journal ------------------------------------------------------------------------
    def _persist(self, status: str) -> None:
        if self.dry_run or not self.actions:
            return
        record = {
            "op_id": self.op_id,
            "name": self.name,
            "status": status,
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "actions": [a.to_json() for a in self.actions],
        }
        atomic_write(
            self.paths.journal / f"{self.op_id}.json",
            json.dumps(record, indent=2).encode(),
            0o640,
        )

    def rollback(self) -> None:
        """Undo completed actions in reverse order; raise RollbackError if any undo fails."""
        failures: list[str] = []
        for action in reversed(self.actions):
            if action.undo is None:
                continue
            try:
                action.undo()
                self.console.info(f"undone: {action.description}")
            except (OSError, LocalAIError) as exc:
                failures.append(f"{action.description}: {exc}")
                self.console.fail(f"undo failed: {action.description}: {exc}")
        self._persist("rolled-back" if not failures else "rollback-failed")
        if failures:
            raise RollbackError(
                f"rollback of {self.op_id} incomplete ({len(failures)} step(s) failed)",
                hint=f"inspect {self.paths.journal / (self.op_id + '.json')} and the backups in "
                f"{self.paths.backups / self.op_id}",
            )

    # -- actions ------------------------------------------------------------------------
    def _backup(self, path: Path) -> Path:
        dest = self.paths.backups / self.op_id / path.relative_to(self.paths.root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        os.chmod(dest, 0o600)
        return dest

    def write_file(
        self, path: Path, data: bytes, *, mode: int = 0o644, inherit_owner: bool = False
    ) -> bool:
        """Write a managed file. Returns ``False`` when content is already identical.

        A rewritten file keeps its owner. ``inherit_owner``: a file *created* by root takes the
        owner of its directory (stores shared by root CLI commands and the ``local-ai``
        services); without it a new file belongs to the writer.

        The overwrite check ("modified since") protects configuration an administrator may
        edit by hand. A shared store (``inherit_owner``: catalog, account and token stores,
        tuning state) is a database both root and the services rewrite: the services cannot
        record their writes in the root-only registry, so a later root write found it
        "modified since" and the install rolled back after a console "Refresh catalog"."""
        new_digest = sha256_bytes(data)
        existed = path.exists()
        if existed:
            current = sha256_file(path)
            if current == new_digest:
                self.console.verbose(f"unchanged: {path}")
                if self.managed.digest(path) is None and not self.dry_run:
                    self.managed.record(path, new_digest)
                return False
            recorded = self.managed.digest(path)
            if (
                recorded != current
                and not self.overwrite
                and not inherit_owner
                and self.managed.readable()
            ):
                origin = "not created by local-ai" if recorded is None else "modified since"
                raise ConflictError(
                    f"refusing to overwrite {path} ({origin})",
                    hint="review the file; re-run with --force to replace it "
                    "(a backup is always kept)",
                )
        if self.dry_run:
            self.console.dry(f"would {'update' if existed else 'create'} {path} (mode {mode:o})")
            return True
        backup = self._backup(path) if existed else None
        owner_source = path if existed else (path.parent if inherit_owner else None)
        owner = _owner_of(owner_source) if owner_source is not None else None
        previous_digest = self.managed.digest(path)
        atomic_write(path, data, mode)
        _restore_owner(path, owner)
        self.managed.record(path, new_digest)

        def undo() -> None:
            if backup is not None:
                shutil.copy2(backup, path)
                _restore_owner(path, owner)
                self.managed.record(path, previous_digest)
            else:
                path.unlink(missing_ok=True)
                self.managed.record(path, None)

        self.actions.append(
            Action(
                "write_file",
                f"{'update' if existed else 'create'} {path}",
                {"path": str(path), "backup": str(backup) if backup else None, "mode": oct(mode)},
                undo,
            )
        )
        self.console.ok(f"{'updated' if existed else 'created'} {path}")
        return True

    def remove_file(self, path: Path) -> bool:
        if not path.exists():
            return False
        if self.dry_run:
            self.console.dry(f"would remove {path}")
            return True
        backup = self._backup(path)
        previous_digest = self.managed.digest(path)
        path.unlink()
        self.managed.record(path, None)

        def undo() -> None:
            shutil.copy2(backup, path)
            self.managed.record(path, previous_digest)

        self.actions.append(
            Action(
                "remove_file", f"remove {path}", {"path": str(path), "backup": str(backup)}, undo
            )
        )
        self.console.ok(f"removed {path} (backup {backup})")
        return True

    def mkdir(self, path: Path, *, mode: int = 0o755) -> bool:
        if path.is_dir():
            return False
        if self.dry_run:
            self.console.dry(f"would create directory {path} (mode {mode:o})")
            return True
        missing = [p for p in (path, *path.parents) if not p.exists()]
        # exist_ok: another process (console vs chat service) may create it concurrently.
        path.mkdir(parents=True, mode=mode, exist_ok=True)
        os.chmod(path, mode)

        def undo() -> None:
            for directory in missing:  # deepest first
                with contextlib.suppress(OSError):
                    directory.rmdir()  # only if still empty

        self.actions.append(Action("mkdir", f"create directory {path}", {"path": str(path)}, undo))
        return True

    def run(
        self,
        argv: Sequence[str],
        *,
        undo: Sequence[str] | None = None,
        description: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Run a mutating command; register ``undo`` (argv) to revert it."""
        result = self.runner.run(argv, **kwargs)
        if result.dry_run:
            return
        undo_argv = list(undo) if undo else None

        def do_undo() -> None:
            if undo_argv:
                self.runner.run(undo_argv)

        self.actions.append(
            Action(
                "run",
                description or " ".join(argv),
                {"argv": list(argv), "undo": undo_argv},
                do_undo if undo_argv else None,
            )
        )

    def on_rollback(self, description: str, undo: Callable[[], None]) -> None:
        """Register an arbitrary undo callback for a step performed by the caller."""
        if not self.dry_run:
            self.actions.append(Action("custom", description, {}, undo))


def _owner_of(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_uid, st.st_gid


def _restore_owner(path: Path, owner: tuple[int, int] | None) -> None:
    """Keep the owner of a rewritten file.

    An atomic write creates a new inode owned by the writer: a root CLI command rewriting a
    file the services own (``users.json``, ``api-tokens.json``...) would otherwise lock the
    ``local-ai`` services out of it. Only root can give a file away; elsewhere this is a no-op
    (the writer already owns what it may rewrite)."""
    if owner is None or os.geteuid() != 0:
        return
    st = path.stat()
    if (st.st_uid, st.st_gid) != owner:
        os.chown(path, *owner)
