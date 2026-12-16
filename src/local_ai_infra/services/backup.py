"""``local-ai backup``: archives of configuration and state, verification and restore.

Archive format
--------------
``local-ai-backup-<UTC stamp>.tar.gz`` (optionally ``.age`` or ``.gpg`` when encrypted), built
with :mod:`tarfile` (no shell, no ``tar`` binary), mode 0600, written atomically (temporary
file in the output directory + ``rename``). Default output directory:
``/var/backups/local-ai/archives`` (``Paths.backups / "archives"``).

Members are stored with paths relative to the installation root (``etc/local-ai/config.yaml``)
so ``LOCAL_AI_ROOT`` relocation works for tests and containers. The first member is
``MANIFEST.json``::

    {"format": 1, "tool_version": "...", "created": "2026-12-15T10:00:00Z", "host": "...",
     "root": "/", "include_models": false, "secrets_included": true, "encrypted": "age",
     "files": [{"path": "etc/local-ai/config.yaml", "type": "file", "size": 812,
                "sha256": "...", "mode": "0o640", "category": "config", "secret": false}]}

Scope
-----
=====================================  ========================================================
``etc/local-ai/``                      configuration, tokens, runtime presets, monitoring and
                                       Grafana provisioning, Caddy and web console settings
``var/lib/local-ai/``                  ``models.lock``, catalog, journal, ``managed-files.json``,
                                       security results, tuning record, runtime and web state.
                                       Monitoring data (Prometheus, Loki, Grafana databases)
                                       and ``runtime-cache`` are not archived; ``models/`` only
                                       with ``--include-models`` (never ``.incomplete``/``.trash``)
``var/lib/local-ai-caddy/``            certificates issued by Caddy (keys are secrets)
``etc/local-ai/chat/``                 web chat: ``users.json`` (password hashes, secret), session
                                       key, front-end secrets; gateway and personal tokens live
                                       in ``etc/local-ai/tokens/``
``var/lib/local-ai/chat/``             web chat data: built-in history (``history.db``) and the
                                       third-party front ends' data directories
``var/lib/local-ai/updates/``          automatic OS updates: ``state.json`` and the run reports
                                       (``history/``); caches (``changelogs/``) and request
                                       queues are not archived. Time settings are the ``time:``
                                       section of ``config.yaml`` (the host's ``/etc/localtime``
                                       and NTP client files are never archived)
``var/lib/local-ai/components/``       model/component updates: ``updates.json`` (history of
                                       pins applied, rolled back) and the check cache; the
                                       console's ``web/component-requests/`` are not archived
``etc/systemd/system/``                ``local-ai*.service|timer|socket`` and ``*.d/*local-ai*``
                                       drop-ins (for example ``ollama.service.d/50-local-ai.conf``)
=====================================  ========================================================

Binaries under ``/opt/local-ai`` and caches are never archived: they are re-installed from pins.

Web chat consistency
--------------------
Live databases are never copied file by file:

* SQLite databases under ``var/lib/local-ai/chat/`` (built-in ``history.db`` in WAL mode, Open
  WebUI's ``webui.db``) are archived from an online snapshot made with SQLite's backup API
  (consistent, no downtime); ``-wal``/``-shm``/``-journal`` side files are not archived.
* A third-party front end (``openwebui``, ``librechat`` and its MongoDB) is **stopped** while
  the archive is written (its units from the chat plan, only those active), then started
  again, even when the backup fails: a short chat outage, documented in
  ``docs/operations/backup.md``. MongoDB files copied while ``mongod`` runs are not a backup.

Restore keeps chat accounts and credentials together: when ``--only`` selects
``etc/local-ai/chat/users.json`` or ``etc/local-ai/tokens/api-tokens.json`` (personal tokens
are owned by chat users), both are restored (see :data:`COUPLED`).

Secrets
-------
Files under ``etc/local-ai/tokens/``, ``*.env``, ``*.token``, ``*.key``, ``*key*.pem``, names
containing ``password``/``secret``, the console admin store and session key. A **plaintext**
archive that contains secrets is refused unless ``--i-understand-plaintext-secrets``; use
``--encrypt-to AGE_RECIPIENT`` / ``--gpg-recipient ID`` or ``--exclude-secrets`` instead.

Restore
-------
The archive is verified first (manifest digests, no unlisted member, no unsafe member:
absolute path, ``..``, device, FIFO, hard link, symbolic link escaping the scope). Files are
written through ONE ``backup-restore`` transaction (backup of every replaced file, journal),
so ``local-ai rollback <op-id>`` undoes a restore.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import io
import json
import os
import posixpath
import re
import shutil
import socket
import sqlite3
import stat
import tarfile
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any

from local_ai_infra import __version__
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ApplyError,
    IntegrityError,
    LocalAIError,
    PermissionDeniedError,
    PrecheckError,
    ResourceError,
    UsageError,
)
from local_ai_infra.core.transaction import Transaction, sha256_file
from local_ai_infra.runtimes.systemd import systemd_available

FORMAT = 1
MANIFEST = "MANIFEST.json"
DEFAULT_KEEP = 10
ARCHIVE_RE = re.compile(r"^local-ai-backup-\d{8}T\d{6}Z(?:-\d+)?\.tar\.gz(?:\.age|\.gpg)?$")
CATEGORIES = ("config", "tokens", "state", "runtime", "monitoring", "web", "chat", "models")
ENCRYPTIONS = ("none", "age", "gpg")

# Archived trees, relative to the installation root.
ETC = "etc/local-ai"
STATE = "var/lib/local-ai"
CADDY_STATE = "var/lib/local-ai-caddy"
CHAT_ETC = f"{ETC}/chat"
CHAT_STATE = f"{STATE}/chat"
CHAT_USERS = f"{CHAT_ETC}/users.json"
API_TOKENS = f"{ETC}/tokens/api-tokens.json"
COUPLED: tuple[frozenset[str], ...] = (frozenset({CHAT_USERS, API_TOKENS}),)
"""Members restored together (personal API tokens belong to chat users, C-9)."""
SECRET_FILES = frozenset(
    {
        f"{ETC}/web/admins.json",
        f"{ETC}/web/admins-mfa.json",  # console admins' TOTP secrets
        f"{ETC}/web/session.key",
        CHAT_USERS,  # password hashes
        f"{CHAT_ETC}/links.json",  # invitation / reset link digests
        f"{CHAT_ETC}/mfa.json",  # chat users' TOTP secrets
    }
)
"""Credentials besides ``tokens/``, ``secrets/`` (SMTP password) and the name patterns."""
GROUP_READABLE_SECRETS = frozenset({CHAT_USERS})
"""Secrets restored 0640 (read by the service group), not 0600."""
SERVICE_OWNED = (
    f"{CHAT_ETC}/", f"{CHAT_STATE}/", API_TOKENS, f"{ETC}/web/", f"{ETC}/secrets/",
    f"{ETC}/security/nvd-api-key", f"{ETC}/security/github-token",
    f"{STATE}/security/",  # scan reports, cve-alerts.json (0640): console and scan timer
)  # fmt: skip
"""Written by the console / chat service (service account): ownership restored to it."""
SQLITE_SUFFIXES = (".db", ".sqlite", ".sqlite3")
SQLITE_SIDE_FILES = ("-wal", "-shm", "-journal")
CHAT_UNIT_RE = re.compile(r"^local-ai-(?:chat|openwebui|librechat)[A-Za-z0-9_.@-]*\.service$")
"""local-ai-chat.service and the third-party front ends' units (Open WebUI, LibreChat,
LibreChat's MongoDB)."""
UNITS = "etc/systemd/system"
SCOPE = (ETC, STATE, CADDY_STATE, UNITS)
# Large or re-creatable data under the state directory (monitoring databases, caches).
STATE_EXCLUDED = frozenset(
    {"loki", "grafana", "prometheus", "alertmanager", "alloy", "runtime-cache"}
)
MODELS_EXCLUDED = frozenset({".incomplete", ".trash"})
# Transient data of the updates and time subsystems (caches, console request queues).
NESTED_EXCLUDED: dict[str, frozenset[str]] = {
    "updates": frozenset({"changelogs", "requests"}),
    "web": frozenset({"time-requests", "update-requests", "component-requests"}),
}
UNIT_FILE_RE = re.compile(r"^local-ai[A-Za-z0-9:_.@-]*\.(?:service|timer|socket|path)$")
WEB_UNITS = frozenset({"local-ai-web.service", "local-ai-caddy.service"})
RUNTIME_UNIT_RE = re.compile(
    r"^(?:local-ai-llama\.service|local-ai-vllm-.+\.service|ollama\.service\.d)$"
)
MONITORING_UNIT_RE = re.compile(
    r"^local-ai-(?:node-exporter|smartctl-exporter|dcgm-exporter|amd-metrics-exporter|agent|"
    r"prometheus|alertmanager|loki|alloy|grafana)\.service$"
)
_SAFE_ARG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._+:/=-]{0,511}$")
STREAM_THRESHOLD = 64 * 1024 * 1024
"""Files larger than this (model weights) are streamed instead of read into memory."""


# --------------------------------------------------------------------------------------------
# Classification
# --------------------------------------------------------------------------------------------


def is_secret(rel: str) -> bool:
    """True when a member path is a credential (token, key, password, session key...)."""
    name = posixpath.basename(rel).lower()
    if rel.startswith(f"{ETC}/tokens/"):
        return True
    if rel in SECRET_FILES or rel.startswith(f"{ETC}/secrets/"):
        return True
    if name.endswith((".env", ".token", ".key")) or (name.endswith(".pem") and "key" in name):
        return True
    words = ("password", "passwd", "secret", "hf_token", "hf-token", "api-key", "api_key",
             "github-token")  # fmt: skip
    return any(word in name for word in words)


def category_of(rel: str, secret: bool | None = None) -> str:
    """Restore category of a member path (see ``backup restore --only``)."""
    if rel == CHAT_USERS:  # secret, but restored with the chat (and api-tokens.json, COUPLED)
        return "chat"
    if is_secret(rel) if secret is None else secret:
        return "tokens"
    if rel.startswith(f"{STATE}/models/"):
        return "models"
    if rel.startswith(f"{UNITS}/"):
        unit = rel[len(UNITS) + 1 :].split("/", 1)[0]
        if unit in WEB_UNITS:
            return "web"
        if CHAT_UNIT_RE.match(unit):
            return "chat"
        if MONITORING_UNIT_RE.match(unit):
            return "monitoring"
        if RUNTIME_UNIT_RE.match(unit):
            return "runtime"
        return "config"
    if rel.startswith(f"{ETC}/monitoring/"):
        return "monitoring"
    if rel.startswith((f"{CHAT_ETC}/", f"{CHAT_STATE}/", f"{ETC}/caddy/conf.d/chat")):
        return "chat"
    if rel.startswith((f"{ETC}/caddy/", f"{ETC}/web/", f"{STATE}/web/", f"{CADDY_STATE}/")):
        return "web"
    if rel == f"{ETC}/web.yaml":
        return "web"
    if rel.startswith(
        (f"{ETC}/llama.cpp/", f"{ETC}/vllm/", f"{ETC}/ollama/", f"{STATE}/runtimes/")
    ):
        return "runtime"
    if rel.startswith(f"{STATE}/"):
        return "state"
    return "config"


def in_scope(rel: str) -> bool:
    return any(rel == s or rel.startswith(s + "/") for s in SCOPE)


def unsafe_reason(name: str) -> str | None:
    """Why a member name may not be extracted (``None`` when safe)."""
    if not name or name.startswith("/") or "\\" in name or "\x00" in name:
        return "absolute or malformed path"
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return "path with '..', '.' or empty component"
    if not in_scope(name):
        return "outside the backup scope"
    return None


def link_target_ok(rel: str, target: str) -> bool:
    """A symbolic link may only point inside the backup scope."""
    if not target or "\x00" in target:
        return False
    if target.startswith("/"):
        resolved = posixpath.normpath(target).lstrip("/")
    else:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
    if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"):
        return False
    return in_scope(resolved)


# --------------------------------------------------------------------------------------------
# Data types
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    rel: str
    path: Path
    kind: str  # "file" | "symlink"
    size: int
    mode: int
    target: str | None = None

    @property
    def secret(self) -> bool:
        return is_secret(self.rel)

    @property
    def category(self) -> str:
        return category_of(self.rel)


@dataclass
class CreateOptions:
    output: Path | None = None
    include_models: bool = False
    encrypt_to: str | None = None
    gpg_recipient: str | None = None
    plaintext_secrets: bool = False
    exclude_secrets: bool = False
    keep: int = DEFAULT_KEEP


@dataclass
class CreateReport:
    path: str | None
    size: int
    sha256: str | None
    files: int
    secrets_included: bool
    encrypted: str
    removed_by_retention: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
            "files": self.files,
            "secrets_included": self.secrets_included,
            "encrypted": self.encrypted,
            "removed_by_retention": self.removed_by_retention,
            "skipped": self.skipped,
            "dry_run": self.dry_run,
        }


@dataclass(frozen=True)
class ArchiveInfo:
    name: str
    path: Path
    size: int
    created: str
    encrypted: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": str(self.path),
            "size": self.size,
            "created": self.created,
            "encrypted": self.encrypted,
        }


@dataclass
class VerifyReport:
    archive: str
    ok: bool
    manifest: dict[str, Any]
    files: int
    problems: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "archive": self.archive,
            "files": self.files,
            "created": self.manifest.get("created"),
            "host": self.manifest.get("host"),
            "tool_version": self.manifest.get("tool_version"),
            "secrets_included": self.manifest.get("secrets_included"),
            "include_models": self.manifest.get("include_models"),
            "problems": self.problems,
        }


@dataclass
class RestoreReport:
    archive: str
    op_id: str | None = None
    created: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "archive": self.archive,
            "op_id": self.op_id,
            "created": self.created,
            "replaced": self.replaced,
            "unchanged": self.unchanged,
            "hints": self.hints,
            "dry_run": self.dry_run,
        }


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------


def default_dir(ctx: AppContext) -> Path:
    return ctx.paths.backups / "archives"


def encryption_of(name: str) -> str:
    if name.endswith(".age"):
        return "age"
    if name.endswith(".gpg"):
        return "gpg"
    return "none"


def _rel(ctx: AppContext, path: Path) -> str:
    return path.relative_to(ctx.paths.root).as_posix()


def _safe_arg(value: str, what: str) -> str:
    if not _SAFE_ARG.match(value):
        raise UsageError(f"invalid {what}: {value!r}", hint="no spaces, no leading '-'")
    return value


def _require_tool(ctx: AppContext, program: str) -> None:
    if ctx.cmd.which(program) is None:
        raise PrecheckError(
            f"{program} is not installed: cannot handle {program}-encrypted archives",
            hint=f"install the '{program}' package of your distribution, then re-run",
        )


def _free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def _utc(stamp: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


# --------------------------------------------------------------------------------------------
# Collection
# --------------------------------------------------------------------------------------------


def _walk(ctx: AppContext, base: Path, skip_dir: Any) -> Iterator[Path]:
    def onerror(exc: OSError) -> None:
        raise PermissionDeniedError(
            f"cannot read {exc.filename}: {exc.strerror}",
            hint="run 'sudo local-ai backup create' (tokens and state are root-only)",
        )

    for dirpath, dirnames, filenames in os.walk(base, onerror=onerror, followlinks=False):
        current = Path(dirpath)
        kept = []
        for d in sorted(dirnames):
            full = current / d
            if full.is_symlink():
                yield full  # directory symlinks are archived as links, not followed
            elif not skip_dir(full):
                kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            yield current / name


def collect(ctx: AppContext, *, include_models: bool, skipped: list[str]) -> list[Candidate]:
    """Files and symbolic links of the backup scope (sorted, deterministic)."""
    root = ctx.paths.root
    state = root / STATE
    models = ctx.paths.models

    def skip_dir(path: Path) -> bool:
        if path.parent == state and path.name in STATE_EXCLUDED:
            return True
        if path.parent.parent == state and path.name in NESTED_EXCLUDED.get(
            path.parent.name, frozenset()
        ):
            return True
        if path == models and not include_models:
            return True
        return path.parent == models and path.name in MODELS_EXCLUDED

    paths: list[Path] = []
    for tree in (ETC, STATE, CADDY_STATE):
        base = root / tree
        if base.is_dir():
            paths += list(_walk(ctx, base, skip_dir))
    units = root / UNITS
    if units.is_dir():
        for entry in sorted(units.iterdir()):
            if UNIT_FILE_RE.match(entry.name) and (entry.is_file() or entry.is_symlink()):
                paths.append(entry)
            elif entry.name.endswith(".d") and entry.is_dir() and not entry.is_symlink():
                for dropin in sorted(entry.iterdir()):
                    if "local-ai" in dropin.name and dropin.is_file():
                        paths.append(dropin)
    result: list[Candidate] = []
    for path in paths:
        rel = _rel(ctx, path)
        if _sqlite_side_file(rel):
            ctx.console.verbose(f"not archived (SQLite side file, snapshot used): {rel}")
            continue
        try:
            st = path.lstat()
        except OSError as exc:
            raise PermissionDeniedError(f"cannot read {path}: {exc}") from exc
        if stat.S_ISLNK(st.st_mode):
            target = os.readlink(path)
            if not link_target_ok(rel, target):
                ctx.console.warn(f"skipped symbolic link leaving the backup scope: {rel}")
                skipped.append(rel)
                continue
            result.append(Candidate(rel, path, "symlink", 0, 0o777, target))
        elif stat.S_ISREG(st.st_mode):
            if not os.access(path, os.R_OK):
                raise PermissionDeniedError(
                    f"cannot read {path}", hint="run 'sudo local-ai backup create'"
                )
            result.append(Candidate(rel, path, "file", st.st_size, stat.S_IMODE(st.st_mode)))
        else:
            skipped.append(rel)
            ctx.console.verbose(f"skipped special file: {rel}")
    return result


# --------------------------------------------------------------------------------------------
# Web chat: consistent copies of live data
# --------------------------------------------------------------------------------------------


def _chat_sqlite(rel: str) -> bool:
    return rel.startswith(f"{CHAT_STATE}/") and rel.endswith(SQLITE_SUFFIXES)


def _sqlite_side_file(rel: str) -> bool:
    return any(rel.endswith(side) and _chat_sqlite(rel[: -len(side)]) for side in SQLITE_SIDE_FILES)


def _sqlite_snapshot(source: Path, target: Path) -> None:
    """Consistent copy of a live SQLite database (backup API, read-only source).

    The source is opened read-only so root never creates ``-wal``/``-shm`` files the service
    account could not open afterwards. Without a ``-wal`` file no write is in progress and a
    plain copy is consistent: used when SQLite refuses the read-only open."""
    try:
        src = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except sqlite3.Error as exc:
        if Path(f"{source}-wal").exists():
            raise ApplyError(
                f"cannot snapshot {source}: {exc}",
                hint="stop the chat service ('systemctl stop local-ai-chat.service') and retry",
            ) from exc
        target.unlink(missing_ok=True)
        shutil.copyfile(source, target)
    os.chmod(target, 0o600)


def snapshot_sqlite(ctx: AppContext, files: Sequence[Candidate], workdir: Path) -> list[Candidate]:
    """Replace the chat's SQLite databases by online snapshots taken in ``workdir``."""
    result: list[Candidate] = []
    for index, cand in enumerate(files):
        if cand.kind != "file" or not _chat_sqlite(cand.rel):
            result.append(cand)
            continue
        target = workdir / f"{index}-{cand.path.name}"
        _sqlite_snapshot(cand.path, target)
        ctx.console.verbose(f"{cand.rel}: online SQLite snapshot")
        result.append(replace(cand, path=target, size=target.stat().st_size))
    return result


def chat_units_to_stop(ctx: AppContext) -> list[str]:
    """Units of a third-party chat front end (container + database) to stop during a backup.

    From the chat plan (``webchat.deploy.plan_chat``); when it is unavailable, the installed
    front-end units (:data:`CHAT_UNIT_RE`). ``builtin`` needs none (SQLite snapshot)."""
    try:
        chat = ctx.settings.chat
    except LocalAIError:
        return []
    if not chat.enabled or chat.frontend == "builtin":
        return []
    units: list[str] = []
    try:
        deploy: Any = importlib.import_module("local_ai_infra.webchat.deploy")  # optional
        plan = deploy.plan_chat(ctx, chat, None)
        units = list(plan.units)
        for directory in plan.data_dirs:
            rel = _rel(ctx, ctx.paths.root / str(directory).lstrip("/"))
            if not in_scope(rel):
                ctx.console.warn(f"chat data {directory} is outside the backup scope")
    except (ImportError, LocalAIError) as exc:
        ctx.console.verbose(f"chat plan unavailable ({exc}); using the installed units")
        directory = ctx.paths.systemd_units
        if directory.is_dir():
            # Application before its database (local-ai-librechat before -mongodb).
            units = sorted(
                (
                    p.name
                    for p in directory.iterdir()
                    if CHAT_UNIT_RE.match(p.name) and p.name != "local-ai-chat.service"
                ),
                key=lambda name: (len(name), name),
            )
    # local-ai-chat.service keeps running: its SQLite history is snapshotted online.
    return [
        u for u in units if u != "local-ai-chat.service" and (ctx.paths.systemd_units / u).exists()
    ]


@contextlib.contextmanager
def chat_quiesced(ctx: AppContext) -> Iterator[list[str]]:
    """Stop the active third-party chat units, start them again afterwards (even on error)."""
    stopped: list[str] = []
    try:
        if systemd_available(ctx):
            for unit in chat_units_to_stop(ctx):
                state = ctx.cmd.run(
                    ["systemctl", "is-active", unit], mutating=False, check=False, timeout=10
                ).stdout.strip()
                if state != "active":
                    continue
                ctx.cmd.run(
                    ["systemctl", "stop", unit], timeout=120, hint=f"journalctl -u {unit} -e"
                )
                stopped.append(unit)
        if stopped:
            ctx.console.info(f"chat front end stopped during the backup: {', '.join(stopped)}")
        yield stopped
    finally:
        for unit in reversed(stopped):
            result = ctx.cmd.run(["systemctl", "start", unit], check=False, timeout=120)
            if result.ok:
                ctx.console.ok(f"{unit} started again")
            else:
                ctx.console.fail(f"{unit} did not start again", hint=f"journalctl -u {unit} -e")


# --------------------------------------------------------------------------------------------
# Create
# --------------------------------------------------------------------------------------------


class _HashingReader(io.RawIOBase):
    """File wrapper hashing what ``tarfile`` reads (detects files changed during backup)."""

    def __init__(self, handle: IO[bytes]) -> None:
        self._handle = handle
        self.digest = hashlib.sha256()

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        data = self._handle.read(size)
        self.digest.update(data)
        return data


def _manifest(
    ctx: AppContext, files: Sequence[Candidate], digests: dict[str, str], opts: CreateOptions
) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for c in files:
        entry: dict[str, Any] = {
            "path": c.rel,
            "type": c.kind,
            "category": c.category,
            "secret": c.secret,
        }
        if c.kind == "file":
            entry |= {"size": c.size, "sha256": digests[c.rel], "mode": oct(c.mode)}
        else:
            entry["target"] = c.target
        entries.append(entry)
    return {
        "format": FORMAT,
        "tool_version": __version__,
        "created": _utc(),
        "host": socket.gethostname(),
        "root": str(ctx.paths.root),
        "include_models": opts.include_models,
        "secrets_included": any(c.secret for c in files),
        "encrypted": _encryption(opts),
        "files": entries,
    }


def _encryption(opts: CreateOptions) -> str:
    if opts.encrypt_to:
        return "age"
    if opts.gpg_recipient:
        return "gpg"
    return "none"


def _archive_name(directory: Path, suffix: str) -> Path:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    candidate = directory / f"local-ai-backup-{stamp}.tar.gz{suffix}"
    index = 1
    while candidate.exists():
        candidate = directory / f"local-ai-backup-{stamp}-{index}.tar.gz{suffix}"
        index += 1
    return candidate


def _write_tar(handle: IO[bytes], files: Sequence[Candidate], manifest: dict[str, Any]) -> None:
    expected = {e["path"]: e.get("sha256") for e in manifest["files"]}
    with tarfile.open(fileobj=handle, mode="w:gz") as tar:
        data = json.dumps(manifest, indent=2, sort_keys=True).encode()
        info = tarfile.TarInfo(MANIFEST)
        info.size = len(data)
        info.mode = 0o600
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(data))
        for c in files:
            info = tarfile.TarInfo(c.rel)
            info.mtime = int(c.path.lstat().st_mtime)
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            if c.kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = c.target or ""
                info.mode = 0o777
                tar.addfile(info)
                continue
            info.size = c.size
            info.mode = c.mode
            with c.path.open("rb") as raw:
                reader = _HashingReader(raw)
                tar.addfile(info, reader)
            if reader.digest.hexdigest() != expected[c.rel]:
                raise ApplyError(
                    f"{c.rel} changed while the backup was written",
                    hint="stop the services writing it (or retry), then run the backup again",
                )


def create_backup(ctx: AppContext, opts: CreateOptions) -> CreateReport:
    """Build an archive of configuration and state (see module docstring)."""
    if opts.encrypt_to and opts.gpg_recipient:
        raise UsageError("--encrypt-to and --gpg-recipient are mutually exclusive")
    if opts.keep < 1:
        raise UsageError("--keep must be at least 1")
    encryption = _encryption(opts)
    for value, what in ((opts.encrypt_to, "age recipient"), (opts.gpg_recipient, "gpg id")):
        if value:
            _safe_arg(value, what)
    output = (opts.output or default_dir(ctx)).resolve()
    with contextlib.suppress(ValueError):
        if in_scope(output.relative_to(ctx.paths.root).as_posix()):
            raise UsageError(
                f"{output} is inside the backed-up tree", hint="choose another --output directory"
            )
    ctx.require_root("local-ai backup create")
    if ctx.dry_run:
        for unit in chat_units_to_stop(ctx):
            ctx.console.dry(f"would stop {unit} while the archive is written (chat data)")
        return _create(ctx, opts, output, encryption)
    with chat_quiesced(ctx):
        return _create(ctx, opts, output, encryption)


def _create(ctx: AppContext, opts: CreateOptions, output: Path, encryption: str) -> CreateReport:
    skipped: list[str] = []
    files = collect(ctx, include_models=opts.include_models, skipped=skipped)
    if opts.exclude_secrets:
        dropped = [c.rel for c in files if c.secret]
        files = [c for c in files if not c.secret]
        for rel in dropped:
            ctx.console.verbose(f"secret excluded: {rel}")
        if dropped:
            ctx.console.info(f"{len(dropped)} secret file(s) excluded (--exclude-secrets)")
    secrets_included = any(c.secret for c in files)
    if secrets_included and encryption == "none" and not opts.plaintext_secrets:
        names = ", ".join([c.rel for c in files if c.secret][:5])
        raise UsageError(
            f"refusing a plaintext archive containing secrets ({names}...)",
            hint="encrypt it (--encrypt-to AGE_RECIPIENT or --gpg-recipient ID), drop them "
            "(--exclude-secrets), or pass --i-understand-plaintext-secrets",
        )
    if encryption != "none":
        _require_tool(ctx, encryption)
    total = sum(c.size for c in files)
    ctx.console.info(
        f"{len(files)} file(s), {total / 2**20:.1f} MiB to archive"
        + (" (models included)" if opts.include_models else "")
        + (f", encryption {encryption}" if encryption != "none" else "")
    )
    if secrets_included and encryption == "none":
        ctx.console.warn("PLAINTEXT archive containing secrets (--i-understand-plaintext-secrets)")
    report = CreateReport(None, 0, None, len(files), secrets_included, encryption, skipped=skipped)
    if ctx.dry_run:
        report.dry_run = True
        by_cat: dict[str, int] = {}
        for c in files:
            by_cat[c.category] = by_cat.get(c.category, 0) + 1
        ctx.console.dry(
            f"would write an archive into {output}: "
            + ", ".join(f"{k} {v}" for k, v in sorted(by_cat.items()))
        )
        return report
    need = total * (2 if encryption != "none" else 1) + 1024 * 1024
    free = _free_bytes(output)
    if free < need:
        raise ResourceError(
            f"not enough disk space in {output}: {need / 2**20:.0f} MiB needed, "
            f"{free / 2**20:.0f} MiB free",
            hint="free space, choose another --output, or leave models out",
        )
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=".local-ai-snapshot-", dir=output) as snapshots:
        files = snapshot_sqlite(ctx, files, Path(snapshots))
        digests = {c.rel: sha256_file(c.path) for c in files if c.kind == "file"}
        manifest = _manifest(ctx, files, digests, opts)
        final = _write_archive(ctx, files, manifest, output, opts)
    report.path = str(final)
    report.size = final.stat().st_size
    report.sha256 = sha256_file(final)
    ctx.console.ok(f"backup written: {final} ({report.size / 2**20:.1f} MiB, mode 0600)")
    report.removed_by_retention = apply_retention(ctx, output, opts.keep, protect=final)
    return report


def _write_archive(
    ctx: AppContext,
    files: Sequence[Candidate],
    manifest: dict[str, Any],
    output: Path,
    opts: CreateOptions,
) -> Path:
    """Write the tar (0600 temp file), encrypt it if asked, rename it into place."""
    encryption = _encryption(opts)
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    final = _archive_name(output, "" if encryption == "none" else f".{encryption}")
    fd, tmp_name = tempfile.mkstemp(prefix=".local-ai-backup-", suffix=".tar.gz", dir=output)
    plain = Path(tmp_name)
    encrypted_tmp = plain.with_name(plain.name + ".enc")
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            _write_tar(handle, files, manifest)
            handle.flush()
            os.fsync(handle.fileno())
        source = plain
        if encryption == "age":
            ctx.cmd.run(
                ["age", "-r", opts.encrypt_to or "", "-o", str(encrypted_tmp), str(plain)],
                timeout=3600,
                hint="check the age recipient (age1...)",
            )
            source = encrypted_tmp
        elif encryption == "gpg":
            ctx.cmd.run(
                ["gpg", "--batch", "--yes", "--encrypt", "--recipient", opts.gpg_recipient or "",
                 "--output", str(encrypted_tmp), str(plain)],
                timeout=3600,
                hint="import the recipient's public key and mark it trusted (gpg --edit-key)",
            )  # fmt: skip
            source = encrypted_tmp
        if not source.exists():
            raise ApplyError(f"{encryption} produced no output file")
        os.chmod(source, 0o600)
        os.replace(source, final)
    finally:
        plain.unlink(missing_ok=True)
        encrypted_tmp.unlink(missing_ok=True)
    return final


def apply_retention(ctx: AppContext, directory: Path, keep: int, *, protect: Path) -> list[str]:
    """Delete the oldest ``local-ai-backup-*`` archives beyond ``keep`` (others untouched)."""
    archives = [a.path for a in list_archives(ctx, directory)]
    removed: list[str] = []
    excess = len(archives) - keep
    for path in archives:
        if excess <= 0:
            break
        if path == protect:
            continue
        path.unlink(missing_ok=True)
        removed.append(str(path))
        ctx.console.info(f"retention: removed {path.name}")
        excess -= 1
    return removed


def list_archives(ctx: AppContext, directory: Path | None = None) -> list[ArchiveInfo]:
    """Archives of ``directory`` (default: ``/var/backups/local-ai/archives``), oldest first."""
    directory = directory or default_dir(ctx)
    if not directory.is_dir():
        return []
    result: list[ArchiveInfo] = []
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        if not ARCHIVE_RE.match(path.name) or not path.is_file() or path.is_symlink():
            continue
        st = path.stat()
        result.append(
            ArchiveInfo(path.name, path, st.st_size, _utc(st.st_mtime), encryption_of(path.name))
        )
    return result


# --------------------------------------------------------------------------------------------
# Verify
# --------------------------------------------------------------------------------------------


@contextlib.contextmanager
def plaintext(ctx: AppContext, archive: Path, identity: Path | None = None) -> Iterator[Path]:
    """Yield a readable ``.tar.gz`` path (decrypted into a private temp dir when needed)."""
    if not archive.is_file():
        raise UsageError(f"no such archive: {archive}")
    encryption = encryption_of(archive.name)
    if encryption == "none":
        yield archive
        return
    _require_tool(ctx, encryption)
    tmpdir = Path(tempfile.mkdtemp(prefix="local-ai-restore-"))  # mode 0700
    out = tmpdir / "archive.tar.gz"
    try:
        if encryption == "age":
            if identity is None:
                raise UsageError(
                    "an age-encrypted archive needs --identity FILE (the age private key)"
                )
            argv = ["age", "--decrypt", "-i", str(identity), "-o", str(out), str(archive)]
        else:
            argv = ["gpg", "--batch", "--yes", "--decrypt", "--output", str(out), str(archive)]
        # Decryption only writes a private temporary file: it also runs in dry-run mode.
        ctx.cmd.run(argv, mutating=False, timeout=3600, hint="check the decryption key")
        if not out.exists():
            raise IntegrityError(f"{encryption} produced no output for {archive}")
        os.chmod(out, 0o600)
        yield out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _read_manifest(tar: tarfile.TarFile, problems: list[str]) -> dict[str, Any]:
    first = tar.next()
    if first is None or first.name != MANIFEST or not first.isfile():
        raise IntegrityError("not a local-ai backup: MANIFEST.json is not the first member")
    handle = tar.extractfile(first)
    if handle is None or first.size > 64 * 1024 * 1024:
        raise IntegrityError("unreadable MANIFEST.json")
    try:
        manifest = json.loads(handle.read())
    except ValueError as exc:
        raise IntegrityError(f"MANIFEST.json is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise IntegrityError(f"unsupported manifest format {manifest.get('format')!r}")
    if not isinstance(manifest.get("files"), list):
        raise IntegrityError("MANIFEST.json has no file list")
    return manifest


def verify_archive(ctx: AppContext, archive: Path, identity: Path | None = None) -> VerifyReport:
    """Check manifest digests and member safety; raise IntegrityError on any problem."""
    with plaintext(ctx, archive, identity) as plain:
        report = _verify_plain(plain, str(archive))
    if report.problems:
        for problem in report.problems[:20]:
            ctx.console.fail(problem)
        raise IntegrityError(
            f"{archive.name}: {len(report.problems)} problem(s) found",
            hint="do not restore from this archive; use another one (local-ai backup list)",
        )
    ctx.console.ok(f"{archive.name}: {report.files} file(s) match the manifest")
    return report


def _verify_plain(plain: Path, label: str) -> VerifyReport:
    problems: list[str] = []
    try:
        with tarfile.open(plain, "r:gz") as tar:
            manifest = _read_manifest(tar, problems)
            expected: dict[str, dict[str, Any]] = {}
            for entry in manifest["files"]:
                path = str(entry.get("path", "")) if isinstance(entry, dict) else ""
                if path in expected:
                    problems.append(f"duplicate manifest entry {path}")
                expected[path] = entry if isinstance(entry, dict) else {}
                reason = unsafe_reason(path)
                if reason:
                    problems.append(f"unsafe manifest path {path!r}: {reason}")
            seen: set[str] = set()
            for index, member in enumerate(tar):
                if index == 0:  # MANIFEST.json, read above
                    continue
                problems += _check_member(tar, member, expected.get(member.name), seen)
            for path in expected:
                if path not in seen:
                    problems.append(f"missing from archive: {path}")
    except (tarfile.TarError, OSError, EOFError) as exc:
        problems.append(f"unreadable archive: {exc}")
        manifest = {}
    return VerifyReport(label, not problems, manifest, len(manifest.get("files", [])), problems)


def _check_member(
    tar: tarfile.TarFile, member: tarfile.TarInfo, entry: dict[str, Any] | None, seen: set[str]
) -> list[str]:
    name = member.name
    reason = unsafe_reason(name)
    if reason:
        return [f"unsafe member {name!r}: {reason}"]
    if name in seen:
        return [f"duplicate member {name}"]
    seen.add(name)
    if entry is None:
        return [f"member not listed in the manifest: {name}"]
    if member.issym():
        if not link_target_ok(name, member.linkname):
            return [f"symbolic link escaping the scope: {name} -> {member.linkname}"]
        if entry.get("type") != "symlink" or entry.get("target") != member.linkname:
            return [f"symbolic link differs from the manifest: {name}"]
        return []
    if not member.isreg():
        return [f"unsupported member type (link, device or FIFO): {name}"]
    if entry.get("type") != "file":
        return [f"member type differs from the manifest: {name}"]
    if member.size != entry.get("size"):
        return [f"size mismatch: {name}"]
    handle = tar.extractfile(member)
    if handle is None:
        return [f"unreadable member: {name}"]
    digest = hashlib.sha256()
    while block := handle.read(1 << 20):
        digest.update(block)
    if digest.hexdigest() != entry.get("sha256"):
        return [f"sha256 mismatch: {name}"]
    return []


# --------------------------------------------------------------------------------------------
# Restore
# --------------------------------------------------------------------------------------------


def safe_mode(raw: Any, secret: bool) -> int:
    """Mode from the manifest without setuid/setgid/sticky, capped to 0755 (0600 for secrets)."""
    try:
        mode = int(str(raw), 8) if isinstance(raw, str) else int(raw)
    except (TypeError, ValueError):
        mode = 0o640
    mode &= 0o755
    return mode & 0o600 if secret else mode


def _plan(ctx: AppContext, entries: Sequence[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    plan: list[tuple[dict[str, Any], str]] = []
    for entry in entries:
        target = ctx.paths.root / entry["path"]
        if entry.get("type") == "symlink":
            if target.is_symlink() and os.readlink(target) == entry.get("target"):
                action = "unchanged"
            else:
                action = "replace" if target.exists() or target.is_symlink() else "create"
        elif target.is_symlink() or (target.exists() and not target.is_file()):
            raise UsageError(
                f"{target} exists and is not a regular file: refusing to restore over it",
                hint="move it away, then re-run the restore",
            )
        elif not target.exists():
            action = "create"
        elif target.stat().st_size == entry.get("size") and sha256_file(target) == entry.get(
            "sha256"
        ):
            action = "unchanged"
        else:
            action = "replace"
        plan.append((entry, action))
    return plan


def _dir_mode(rel: str) -> int:
    if rel.startswith(f"{ETC}/tokens"):
        return 0o700
    if rel.startswith(UNITS):
        return 0o755
    return 0o750


def _ensure_parents(ctx: AppContext, tx: Transaction, target: Path) -> None:
    missing = [p for p in target.parents if not p.exists() and ctx.paths.root in p.parents]
    for directory in reversed(missing):
        tx.mkdir(directory, mode=_dir_mode(_rel(ctx, directory)))


def _restore_link(ctx: AppContext, tx: Transaction, target: Path, link: str) -> None:
    if ctx.dry_run:
        ctx.console.dry(f"would point {target} -> {link}")
        return
    previous = os.readlink(target) if target.is_symlink() else None
    backup: Path | None = None
    if target.exists() and not target.is_symlink():
        backup = ctx.paths.backups / tx.op_id / _rel(ctx, target)
        backup.parent.mkdir(parents=True, exist_ok=True)
        os.replace(target, backup)
    target.unlink(missing_ok=True)
    os.symlink(link, target)

    def undo() -> None:
        target.unlink(missing_ok=True)
        if previous is not None:
            os.symlink(previous, target)
        elif backup is not None:
            os.replace(backup, target)

    tx.on_rollback(f"restore link {target}", undo)
    ctx.console.ok(f"{target} -> {link}")


def _restore_large(
    ctx: AppContext, tx: Transaction, target: Path, handle: IO[bytes], mode: int
) -> None:
    """Stream a large file (model weights) instead of reading it into memory."""
    if ctx.dry_run:
        ctx.console.dry(f"would write {target} (streamed)")
        return
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), mode)
            shutil.copyfileobj(handle, out, 1 << 20)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    backup: Path | None = None
    if target.exists():
        backup = ctx.paths.backups / tx.op_id / _rel(ctx, target)
        backup.parent.mkdir(parents=True, exist_ok=True)
        os.replace(target, backup)
    os.replace(tmp, target)

    def undo() -> None:
        if backup is not None:
            os.replace(backup, target)
        else:
            target.unlink(missing_ok=True)

    tx.on_rollback(f"restore {target}", undo)
    ctx.console.ok(f"restored {target} (streamed)")


def restore_backup(
    ctx: AppContext,
    archive: Path,
    *,
    only: Sequence[str] = (),
    identity: Path | None = None,
) -> RestoreReport:
    """Verify ``archive`` then restore (a subset of) it through one journaled transaction."""
    unknown = sorted(set(only) - set(CATEGORIES))
    if unknown:
        raise UsageError(
            f"unknown --only value(s): {', '.join(unknown)}", hint=f"use: {', '.join(CATEGORIES)}"
        )
    ctx.require_root("local-ai backup restore")
    ctx.start_operation_log("backup-restore")
    report = RestoreReport(str(archive), dry_run=ctx.dry_run)
    with plaintext(ctx, archive, identity) as plain:
        verified = _verify_plain(plain, str(archive))
        if verified.problems:
            for problem in verified.problems[:20]:
                ctx.console.fail(problem)
            raise IntegrityError(
                f"{archive.name} failed verification: nothing was restored",
                hint="use another archive (local-ai backup list)",
            )
        ctx.console.ok(f"{archive.name}: verified ({verified.files} file(s))")
        entries = _coupled(
            ctx,
            verified.manifest["files"],
            [
                e
                for e in verified.manifest["files"]
                if not only or category_of(e["path"], bool(e.get("secret"))) in only
            ],
        )
        plan = _plan(ctx, entries)
        ctx.console.table(
            f"Restore from {archive.name}",
            ("File", "Category", "Action"),
            [(e["path"], category_of(e["path"], bool(e.get("secret"))), a) for e, a in plan],
        )
        changes = [(e, a) for e, a in plan if a != "unchanged"]
        report.unchanged = [e["path"] for e, a in plan if a == "unchanged"]
        if not changes:
            ctx.console.ok("nothing to restore: every file already matches the archive")
            return report
        replaced = sum(1 for _, a in changes if a == "replace")
        ctx.confirm(
            f"Restore {len(changes)} file(s) from {archive.name} "
            f"({replaced} replaced; backups of replaced files are kept)?"
        )
        secrets = [e["path"] for e, _ in changes if e.get("secret") or is_secret(e["path"])]
        if secrets:
            ctx.confirm(
                f"The restore writes {len(secrets)} secret file(s) (API tokens, keys, "
                "passwords): tokens issued since the backup stop working. Continue?",
                critical=True,
            )
        report.op_id = _apply_restore(ctx, plain, changes, report)
    if any(p.startswith(f"{UNITS}/") for p in report.created + report.replaced):
        report.hints.append("systemd units restored: restart the affected services")
    if any(
        category_of(p) in ("runtime", "monitoring", "web", "chat")
        for p in report.created + report.replaced
    ):
        report.hints.append(
            "restart the affected services, e.g. 'sudo local-ai runtime restart llama.cpp'"
        )
    for hint in report.hints:
        ctx.console.info(hint)
    if report.op_id and not ctx.dry_run:
        ctx.console.info(f"undo this restore with: local-ai rollback {report.op_id}")
    return report


def _owner_applies(ctx: AppContext) -> bool:
    """chown only on the real root (a relocated root has no service account)."""
    return ctx.paths.root == Path("/") and not ctx.dry_run


def _coupled(
    ctx: AppContext, everything: Sequence[dict[str, Any]], chosen: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Add the members restored together with a chosen one (:data:`COUPLED`)."""
    names = {e["path"] for e in chosen}
    extra: set[str] = set()
    for group in COUPLED:
        if names & group:
            extra |= group - names
    added = [e for e in everything if e["path"] in extra]
    for entry in added:
        ctx.console.info(f"also restored (kept consistent with the selection): {entry['path']}")
    return chosen + added


def _apply_restore(
    ctx: AppContext,
    plain: Path,
    changes: Sequence[tuple[dict[str, Any], str]],
    report: RestoreReport,
) -> str:
    wanted = {e["path"]: (e, a) for e, a in changes}
    units_changed = False
    # overwrite=True: the operator confirmed the replacement of the listed files; every
    # replaced file is still copied to /var/backups/local-ai/<op-id>/ and journaled.
    tx = Transaction(
        ctx.paths,
        ctx.console,
        ctx.cmd,
        name="backup-restore",
        dry_run=ctx.dry_run,
        overwrite=True,
        rollback_on_error=ctx.rollback,
    )
    with tx, tarfile.open(plain, "r:gz") as tar:
        for member in tar:
            item = wanted.get(member.name)
            if item is None:
                continue
            entry, action = item
            target = ctx.paths.root / member.name
            _ensure_parents(ctx, tx, target)
            if member.issym():
                _restore_link(ctx, tx, target, member.linkname)
            else:
                secret = bool(entry.get("secret")) or is_secret(member.name)
                mode = safe_mode(entry.get("mode"), secret)
                if member.name in GROUP_READABLE_SECRETS:
                    mode = safe_mode(entry.get("mode"), False) & 0o640
                handle = tar.extractfile(member)
                if handle is None:  # pragma: no cover - verified before
                    raise IntegrityError(f"unreadable member {member.name}")
                if member.size > STREAM_THRESHOLD:
                    _restore_large(ctx, tx, target, handle, mode)
                else:
                    tx.write_file(target, handle.read(), mode=mode)
            (report.created if action == "create" else report.replaced).append(member.name)
            units_changed |= member.name.startswith(f"{UNITS}/")
            if member.name.startswith(SERVICE_OWNED) and _owner_applies(ctx):
                server = ctx.settings.server
                tx.run(
                    ["chown", "-h", f"{server.service_user}:{server.service_group}", str(target)],
                    description=f"{member.name} owned by the service account",
                )
        if units_changed and systemd_available(ctx):
            tx.run(["systemctl", "daemon-reload"], description="systemctl daemon-reload")
    return tx.op_id


__all__ = [
    "CATEGORIES",
    "ArchiveInfo",
    "CreateOptions",
    "CreateReport",
    "RestoreReport",
    "VerifyReport",
    "apply_retention",
    "category_of",
    "create_backup",
    "default_dir",
    "is_secret",
    "list_archives",
    "restore_backup",
    "verify_archive",
]
