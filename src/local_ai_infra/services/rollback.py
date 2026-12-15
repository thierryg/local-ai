"""``local-ai rollback``: undo a committed operation from its journal.

Every transaction persists ``/var/lib/local-ai/journal/<op-id>.json`` (see
:mod:`local_ai_infra.core.transaction`). This service replays the undo information in reverse
order, inside a new ``rollback`` transaction (itself journaled and reversible):

=============  ==============================================================================
Action kind    Replay
=============  ==============================================================================
write_file     backup present -> restore it; no backup (file was created) -> remove the file
remove_file    restore the backup
mkdir          remove the directory if it is empty
run            run the recorded ``undo`` argument vector, if any
custom         cannot be replayed (in-process callback): reported for manual action
=============  ==============================================================================

Safety: a file changed since the operation (its digest no longer matches what local-ai
wrote) is never overwritten or removed unless ``--force``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, ConflictError, UsageError
from local_ai_infra.core.transaction import ManagedFiles, Transaction, atomic_write, sha256_file

OP_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")


@dataclass(frozen=True)
class JournalEntry:
    op_id: str
    name: str
    status: str
    time: str
    actions: tuple[dict[str, Any], ...]
    path: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "op_id": self.op_id,
            "name": self.name,
            "status": self.status,
            "time": self.time,
            "actions": len(self.actions),
        }


@dataclass
class RollbackResult:
    op_id: str
    replayed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    manual: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op_id": self.op_id,
            "replayed": self.replayed,
            "skipped": self.skipped,
            "manual": self.manual,
        }


def _load(path: Path) -> JournalEntry:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return JournalEntry(
            op_id=str(data["op_id"]),
            name=str(data.get("name", "?")),
            status=str(data.get("status", "?")),
            time=str(data.get("time", "?")),
            actions=tuple(data.get("actions", [])),
            path=path,
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"unreadable journal {path}: {exc}") from exc


def list_journal(ctx: AppContext) -> list[JournalEntry]:
    directory = ctx.paths.journal
    if not directory.is_dir():
        return []
    entries = []
    for path in sorted(directory.glob("*.json")):
        if OP_ID.match(path.stem):
            entries.append(_load(path))
    return entries


def load_entry(ctx: AppContext, op_id: str) -> JournalEntry:
    if not OP_ID.match(op_id):
        raise UsageError(
            f"invalid operation id {op_id!r}", hint="list them with: local-ai rollback --list"
        )
    path = ctx.paths.journal / f"{op_id}.json"
    if not path.exists():
        raise UsageError(f"no journal for {op_id}", hint="local-ai rollback --list")
    return _load(path)


def _check_unchanged(ctx: AppContext, path: Path) -> None:
    """Refuse to touch a file modified since local-ai last wrote it (unless --force)."""
    if not path.exists() or ctx.force:
        return
    recorded = ManagedFiles(ctx.paths).digest(path)
    if recorded is not None and recorded != sha256_file(path):
        raise ConflictError(
            f"{path} was modified after the operation",
            hint="review it; re-run with --force to roll back anyway (a backup is kept)",
        )


def _replay(
    ctx: AppContext, tx: Transaction, action: dict[str, Any], result: RollbackResult
) -> None:
    kind = action.get("kind")
    details = action.get("details", {}) or {}
    description = str(action.get("description", kind))
    if kind == "write_file":
        path = Path(details["path"])
        backup = details.get("backup")
        _check_unchanged(ctx, path)
        if backup:
            data = Path(backup).read_bytes()
            mode = int(str(details.get("mode", "0o644")), 8)
            tx.write_file(path, data, mode=mode)
        else:
            tx.remove_file(path)
        result.replayed.append(f"undo: {description}")
    elif kind == "remove_file":
        path = Path(details["path"])
        if path.exists():
            result.skipped.append(f"{path} exists again: not restored")
            return
        tx.write_file(path, Path(details["backup"]).read_bytes(), mode=0o644)
        result.replayed.append(f"undo: {description}")
    elif kind == "mkdir":
        path = Path(details["path"])
        try:
            if ctx.dry_run:
                ctx.console.dry(f"would remove empty directory {path}")
            else:
                path.rmdir()
            result.replayed.append(f"undo: {description}")
        except OSError:
            result.skipped.append(f"{path} not empty or missing: kept")
    elif kind == "run":
        undo = details.get("undo")
        if undo:
            tx.run([str(a) for a in undo], description=f"undo: {description}", check=False)
            result.replayed.append(f"undo: {description}")
        else:
            result.skipped.append(f"{description}: no undo command")
    else:
        result.manual.append(description)


def rollback_operation(ctx: AppContext, op_id: str) -> RollbackResult:
    """Replay the journal of ``op_id`` in reverse order."""
    entry = load_entry(ctx, op_id)
    if entry.status == "rolled-back" and not ctx.force:
        raise ConflictError(f"{op_id} was already rolled back", hint="--force replays it again")
    ctx.require_root("local-ai rollback")
    ctx.start_operation_log("rollback")
    ctx.console.table(
        f"Rollback of {op_id} ({entry.name}, {entry.time}, status {entry.status})",
        ("#", "Kind", "Undo"),
        [
            (i, a.get("kind"), a.get("description"))
            for i, a in reversed(list(enumerate(entry.actions, 1)))
        ],
    )
    ctx.confirm(f"Undo {len(entry.actions)} recorded change(s) of {op_id}?")
    result = RollbackResult(op_id)
    with ctx.transaction("rollback") as tx:
        for action in reversed(entry.actions):
            _replay(ctx, tx, action, result)
    if not ctx.dry_run:
        data = json.loads(entry.path.read_text(encoding="utf-8"))
        data["status"] = "rolled-back"
        data["rolled_back_by"] = tx.op_id
        atomic_write(entry.path, json.dumps(data, indent=2).encode(), 0o640)
    for item in result.manual:
        ctx.console.warn(f"manual action needed (not replayable): {item}")
    for item in result.skipped:
        ctx.console.skip(item)
    ctx.console.ok(f"{op_id}: {len(result.replayed)} change(s) undone")
    return result
