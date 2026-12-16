"""Configuration store: validation, diff, safe apply, history, rollback, export/import.

Shared by the web console (AI pages), the CLI (``local-ai config ...``) and file-based
deployments (the Ansible collection), so every parameter editable in the console is plain,
typed, validated YAML under ``/etc/local-ai`` and every change -- whatever its source --
lands in the same history with an actor and a reason.

Every change (runtime parameters, presets, routing and limits, imports, rollbacks,
``local-ai config apply``) is a :class:`ChangeSet`: the new text of one or more **managed files**
plus the services that must be restarted. :class:`ApplyWorkflow` runs it as a background
job::

    diff preview -> Transaction (backup + journal) -> re-render units, restart
      -> health check + GET /v1/models probe (retries until the timeout)
      -> success: new version in the configuration history + audit entry
      -> failure: Transaction rollback (files restored) + restart on the previous files

The algorithm is the one of :mod:`local_ai_infra.services.model_switch` (rollback hook
registered first, so it runs last); host-touching steps are behind :class:`ApplyBackend`:
:class:`HostApplyBackend` on a real host (the web console's demo mode and tests use its
service ports: ``webadmin.ai.changes.PortsApplyBackend``).
"""

from __future__ import annotations

import dataclasses
import difflib
import json
import re
import secrets
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Protocol

import yaml

from local_ai_infra.apifront.ai_policy import parse_policy, policy_path
from local_ai_infra.apifront.config import api_front_settings_file, load_api_front_settings
from local_ai_infra.core.errors import ApplyError, ConfigError, UsageError, VerificationError
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.services import model_switch
from local_ai_infra.settings import Settings, load_settings

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

HISTORY_DIR = "config-history"
IAC_FILE = "iac.yaml"
CONFIG = "config.yaml"
POLICY = "ai-policy.yaml"
API_FRONT = "api-front.yaml"
MANAGED = (CONFIG, POLICY, API_FRONT)
RUNTIME_TARGETS = ("llama.cpp", "vllm", "ollama")
API_TARGET = "api-front"
API_UNIT = "local-ai-api.service"
SECTION = {"llama.cpp": "llama_cpp", "vllm": "vllm", "ollama": "ollama"}
_SECRET_KEY = re.compile(r"(?i)(password|passwd|secret|api_key|token)$")
REDACTED = "<redacted>"


# -- managed files ------------------------------------------------------------------------------
def managed_paths(ctx: AppContext) -> dict[str, Path]:
    return {
        CONFIG: ctx.config_file or ctx.paths.config_file,
        POLICY: policy_path(ctx.paths.etc),
        API_FRONT: api_front_settings_file(ctx.paths.etc),
    }


def read_managed(ctx: AppContext) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for name, path in managed_paths(ctx).items():
        try:
            out[name] = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            out[name] = None
    return out


def load_yaml_mapping(text: str | None, what: str) -> dict[str, Any]:
    if not text:
        return {}
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{what}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{what}: top level must be a mapping")
    return data


def config_header() -> str:
    return "# /etc/local-ai/config.yaml - managed by local-ai (installer, CLI, console).\n"


def dump_config(data: Mapping[str, Any]) -> str:
    return config_header() + yaml.safe_dump(dict(data), sort_keys=True)


def settings_from_text(text: str | None) -> Settings:
    with tempfile.TemporaryDirectory(prefix="lai-ai-") as tmp:
        path = Path(tmp) / "config.yaml"
        if text is not None:
            path.write_text(text, encoding="utf-8")
        return load_settings(path if text is not None else None, environ={})


def validate_files(files: Mapping[str, str | None]) -> Settings:
    """Validate a full set of managed files (raises ConfigError/UsageError with details)."""
    from local_ai_infra.models import adapters  # noqa: PLC0415
    from local_ai_infra.runtimes import llamacpp, params, vllm  # noqa: PLC0415

    settings = settings_from_text(files.get(CONFIG))
    rts = settings.runtimes
    llamacpp.validate_extra_args(rts.llama_cpp.extra_args)
    vllm.validate_extra_args(rts.vllm.extra_args)
    adapters.check_settings(settings)
    adapters.check_vllm_rank(settings, rts.vllm.extra_args)
    params.check_ollama_env(rts.ollama.env)
    if files.get(POLICY):
        parse_policy(str(files[POLICY]))
    if files.get(API_FRONT) is not None:
        with tempfile.TemporaryDirectory(prefix="lai-ai-") as tmp:
            etc = Path(tmp)
            api_front_settings_file(etc).write_text(str(files[API_FRONT]), encoding="utf-8")
            load_api_front_settings(etc, settings.api_front.model_dump())
    return settings


def unified_diff(name: str, before: str | None, after: str | None) -> str:
    return "".join(
        difflib.unified_diff(
            (before or "").splitlines(keepends=True),
            (after or "").splitlines(keepends=True),
            fromfile=f"{name} (current)" if before is not None else "/dev/null",
            tofile=f"{name} (new)" if after is not None else "/dev/null",
        )
    )


def affected_targets(before: Settings, after: Settings) -> list[str]:
    """Services whose configuration differs (runtimes enabled in either version, front).

    LoRA adapters (``models.adapters``): the runtime serving an affected base model is
    re-rendered and restarted, and the API front restarted (it reads the adapter names at
    start)."""
    from local_ai_infra.models import adapters  # noqa: PLC0415

    out = []
    for name, key in SECTION.items():
        old, new = getattr(before.runtimes, key), getattr(after.runtimes, key)
        lora = name in adapters.SUPPORTED and adapter_plan(before, name) != adapter_plan(
            after, name
        )
        if (old != new or lora) and (old.enabled or new.enabled):
            out.append(name)
    routes_changed = _safe_routes(before) != _safe_routes(after)
    if before.api_front != after.api_front or routes_changed:
        out.append(API_TARGET)
    return out


def adapter_plan(settings: Settings, runtime: str) -> Any:
    from local_ai_infra.models import adapters  # noqa: PLC0415

    try:
        return adapters.mounts(settings, runtime)
    except (ConfigError, UsageError):
        return None


def _safe_routes(settings: Settings) -> Any:
    from local_ai_infra.models import adapters  # noqa: PLC0415

    try:
        return adapters.routes(settings)
    except (ConfigError, UsageError):
        return None


# -- change sets ---------------------------------------------------------------------------------
@dataclass
class ChangeSet:
    kind: str
    """``runtime-params``, ``presets``, ``routing``, ``limits``, ``import``, ``rollback``."""
    summary: str
    files: dict[str, str | None]
    """New text of each changed managed file (``None`` = delete)."""
    before: dict[str, str | None]
    restart: list[str] = field(default_factory=list)
    reason: str = ""
    id: str = field(default_factory=lambda: "chg_" + secrets.token_hex(6))
    created: float = field(default_factory=time.time)
    actor: str = "-"
    source: str = "console"
    """``console``, ``cli``, ``ansible`` (or any IaC tool name), ``external``."""
    iac: list[str] = field(default_factory=list)
    """Changed keys that an IaC tool manages (``iac.yaml``): the next run reverts them."""

    @property
    def changed(self) -> bool:
        return any(self.before.get(n) != t for n, t in self.files.items())

    def diff(self) -> str:
        return "".join(
            unified_diff(name, self.before.get(name), text)
            for name, text in sorted(self.files.items())
            if self.before.get(name) != text
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "summary": self.summary,
            "reason": self.reason,
            "restart": self.restart,
            "files": sorted(self.files),
            "diff": self.diff(),
            "actor": self.actor,
            "source": self.source,
            "iac_managed_keys": self.iac,
            "created": self.created,
        }


def propose(
    ctx: AppContext,
    kind: str,
    summary: str,
    files: Mapping[str, str | None],
    *,
    reason: str = "",
    actor: str = "-",
    source: str = "console",
) -> ChangeSet:
    """Validate ``files`` (merged over the current ones) and compute what to restart."""
    current = read_managed(ctx)
    merged = {**current, **files}
    after = validate_files(merged)
    before_settings = settings_from_text(current.get(CONFIG))
    restart = affected_targets(before_settings, after) if CONFIG in files else []
    changed = {n: t for n, t in files.items() if current.get(n) != t}
    markers = load_iac(ctx)
    iac = sorted(
        {
            key
            for name, text in changed.items()
            for key in changed_keys(name, current.get(name), text)
            if markers.manages(key)
        }
    )
    return ChangeSet(
        kind,
        summary,
        changed,
        current,
        restart,
        reason.strip()[:500],
        actor=actor,
        source=source,
        iac=iac,
    )


class PendingChanges:
    """Change sets previewed but not yet applied (per process, expire after an hour)."""

    def __init__(self, ttl: float = 3600.0) -> None:
        self.ttl = ttl
        self._items: dict[str, ChangeSet] = {}

    def put(self, change: ChangeSet) -> ChangeSet:
        now = time.time()
        self._items = {k: v for k, v in self._items.items() if now - v.created < self.ttl}
        self._items[change.id] = change
        return change

    def get(self, change_id: str) -> ChangeSet:
        change = self._items.get(change_id)
        if change is None or time.time() - change.created >= self.ttl:
            raise UsageError("this preview expired or is unknown: prepare the change again")
        return change

    def discard(self, change_id: str) -> None:
        self._items.pop(change_id, None)

    def pop(self, change_id: str) -> ChangeSet:
        change = self.get(change_id)
        self._items.pop(change_id, None)
        return change


# -- history ------------------------------------------------------------------------------------
class ConfigHistory:
    """Versions of the managed files (``/var/lib/local-ai/web/config-history/``).

    Each applied change stores the **full content** of every managed file after the change
    (small YAML files), who, when, why, the diff and the services restarted. Version 0 is
    the baseline captured before the first console change. Failed attempts are recorded
    with ``status: rolled-back`` but do not become the current version."""

    def __init__(self, directory: Path, keep: int = 500) -> None:
        self.dir = directory
        self.keep = keep

    def _files(self) -> list[Path]:
        if not self.dir.is_dir():
            return []
        return sorted(self.dir.glob("v*.json"))

    def list(self) -> list[dict[str, Any]]:
        items = []
        for path in reversed(self._files()):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            data.pop("files", None)
            items.append(data)
        return items

    def get(self, version: int) -> dict[str, Any]:
        path = self.dir / f"v{version:06d}.json"
        try:
            data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise UsageError(f"unknown configuration version {version}") from None
        except (OSError, ValueError) as exc:
            raise ConfigError(f"configuration version {version} unreadable: {exc}") from exc
        return data

    def latest_applied(self) -> dict[str, Any] | None:
        for item in self.list():
            if item.get("status") == "applied":
                return item
        return None

    def _next(self) -> int:
        files = self._files()
        return int(files[-1].stem[1:]) + 1 if files else 0

    def _write(self, entry: dict[str, Any]) -> dict[str, Any]:
        # 0770: written by the console's service account and by root (CLI, Ansible).
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o770)
        path = self.dir / f"v{entry['version']:06d}.json"
        atomic_write(path, json.dumps(entry, indent=1, sort_keys=True).encode(), 0o640)
        for old in self._files()[: -self.keep]:
            old.unlink(missing_ok=True)
        return entry

    def ensure_baseline(
        self,
        files: Mapping[str, str | None],
        *,
        actor: str = "-",
        source: str = "baseline",
        reason: str = "",
    ) -> bool:
        """Version 0 = the files before the first recorded change; ``True`` if written."""
        if self._files():
            return False
        self._write(
            {
                "version": 0,
                "time": _now(),
                "actor": actor,
                "source": source,
                "kind": "baseline",
                "summary": "configuration before the first recorded change",
                "reason": reason,
                "status": "applied",
                "diff": "",
                "restart": [],
                "files": dict(files),
            }
        )
        return True

    def record(
        self,
        change: ChangeSet,
        files_after: Mapping[str, str | None],
        *,
        status: str,
        job: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        entry = {
            "version": self._next(),
            "time": _now(),
            "actor": change.actor,
            "source": change.source,
            "kind": change.kind,
            "summary": change.summary,
            "reason": change.reason,
            "status": status,
            "diff": change.diff(),
            "restart": list(change.restart),
            "job": job,
            "error": error,
            "change_id": change.id,
            "files": dict(files_after),
        }
        return self._write(entry)


def history_for(ctx: AppContext) -> ConfigHistory:
    """The single history of the host (``/var/lib/local-ai/config-history``)."""
    return ConfigHistory(ctx.paths.state / HISTORY_DIR)


def drift(ctx: AppContext, history: ConfigHistory) -> list[str]:
    """Managed files that differ from the latest applied version (changed outside a
    recorded change: hand edit, file-based deployment that did not record itself)."""
    latest = history.latest_applied()
    if latest is None:
        return []
    files = history.get(int(latest["version"])).get("files") or {}
    now = read_managed(ctx)
    return [n for n in MANAGED if n in files and files.get(n) != now.get(n)]


def record_external(
    ctx: AppContext, history: ConfigHistory, *, actor: str, reason: str, source: str
) -> dict[str, Any] | None:
    """Record the current files as a new version when they differ from the latest one
    (``local-ai config record``: after Ansible templated the files itself). ``None`` when
    nothing changed (idempotent); the first call records the baseline (version 0)."""
    now = read_managed(ctx)
    validate_files(now)
    latest = history.latest_applied()
    if latest is None:
        history.ensure_baseline(now, actor=actor, source=source, reason=reason)
        return history.latest_applied()
    before = history.get(int(latest["version"])).get("files") or {}
    changed = {n: now.get(n) for n in MANAGED if before.get(n) != now.get(n)}
    if not changed:
        return None
    change = ChangeSet(
        "external",
        f"files changed by {source}",
        changed,
        {n: before.get(n) for n in MANAGED},
        [],
        reason.strip()[:500],
        actor=actor,
        source=source,
    )
    return history.record(change, now, status="applied")


# -- key access (local-ai config get/set/unset) ------------------------------------------------
_UNSET = object()


def parse_key(key: str) -> tuple[str, list[str]]:
    """``[file:]dotted.path`` -> (file, parts). ``\\.`` escapes a dot inside a name
    (``ai-policy.yaml:presets.qwen2\\.5-7b.temperature``). Default file: config.yaml."""
    name, sep, path = key.partition(":")
    if not sep:
        name, path = CONFIG, key
    if name not in MANAGED:
        raise UsageError(f"unknown file {name!r} (one of: {', '.join(MANAGED)})")
    parts = [p.replace("\\.", ".") for p in re.split(r"(?<!\\)\.", path)] if path else []
    if any(not p for p in parts):
        raise UsageError(f"invalid key {key!r}")
    return name, parts


def get_key(ctx: AppContext, key: str) -> Any:
    name, parts = parse_key(key)
    node: Any = load_yaml_mapping(read_managed(ctx).get(name), name)
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            raise UsageError(f"{key}: not set", hint="the default applies (see config.defaults)")
        node = node[part]
    return node


def render_file(name: str, data: Mapping[str, Any]) -> str:
    """Canonical text of a managed file (the format the Ansible role renders)."""
    if name == CONFIG:
        return dump_config(data)
    if name == POLICY:
        from local_ai_infra.apifront.ai_policy import AiPolicyFile, dump_policy  # noqa: PLC0415

        return dump_policy(AiPolicyFile.model_validate(dict(data)))
    return yaml.safe_dump(dict(data), sort_keys=True)


def with_key(ctx: AppContext, key: str, value: Any = _UNSET) -> dict[str, str | None]:
    """New text of the file holding ``key`` with the value set (or removed when omitted)."""
    name, parts = parse_key(key)
    if not parts:
        raise UsageError("a key path is required (e.g. runtimes.llama_cpp.models_max)")
    data = load_yaml_mapping(read_managed(ctx).get(name), name)
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if child is None and value is not _UNSET:
            child = node[part] = {}
        if not isinstance(child, dict):
            if value is _UNSET:
                return {name: render_file(name, data)}
            raise UsageError(f"{key}: {part} is not a mapping")
        node = child
    if value is _UNSET:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value
    _prune(data)
    return {name: render_file(name, data)}


def _prune(node: dict[str, Any]) -> None:
    for key in list(node):
        if isinstance(node[key], dict):
            _prune(node[key])
            if not node[key]:
                del node[key]


def files_from_document(
    text: str, name: str | None = None, current: Mapping[str, str | None] | None = None
) -> dict[str, str | None]:
    """``local-ai config apply --file``: an export bundle (``local_ai_config_export: 1``,
    any subset of the managed files) or one managed file (``name``) -> canonical texts."""
    data = load_yaml_mapping(text, name or "input")
    if "local_ai_config_export" in data:
        return _bundle_files(data, current)
    if name not in MANAGED:
        raise UsageError(
            "not an export bundle: name the target file",
            hint=f"--target one of {', '.join(MANAGED)}",
        )
    return {name: render_file(name, data)}


# -- infrastructure as code markers ----------------------------------------------------------
@dataclass(frozen=True)
class IacMarkers:
    """``/etc/local-ai/iac.yaml``, written by the IaC tool (the Ansible role)::

        managed_by: ansible
        manage:
          - ai-policy.yaml                     # whole file
          - config.yaml:runtimes.llama_cpp.*   # keys (dotted path, fnmatch)

    The console warns before editing a managed key and needs an explicit override
    (the next IaC run would revert the edit: change the IaC variables instead)."""

    owner: str | None = None
    patterns: tuple[str, ...] = ()

    def manages(self, key: str) -> bool:
        import fnmatch  # noqa: PLC0415

        name, _, path = key.partition(":")
        for pattern in self.patterns:
            p_name, sep, p_path = pattern.partition(":")
            if p_name != name:
                continue
            if (
                not sep
                or not path
                or fnmatch.fnmatchcase(path, p_path)
                or path.startswith(p_path.rstrip("*").rstrip(".") + ".")
            ):
                return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return {"managed_by": self.owner, "manage": list(self.patterns)}


def load_iac(ctx: AppContext) -> IacMarkers:
    path = ctx.paths.etc / IAC_FILE
    try:
        data = load_yaml_mapping(path.read_text(encoding="utf-8"), IAC_FILE)
    except FileNotFoundError:
        return IacMarkers()
    except (OSError, ConfigError) as exc:
        ctx.console.warn(f"{path}: ignored ({exc})")
        return IacMarkers()
    owner = data.get("managed_by")
    manage = data.get("manage") or []
    if not isinstance(manage, list):
        return IacMarkers(str(owner) if owner else None)
    return IacMarkers(
        str(owner) if owner else None, tuple(str(m) for m in manage if isinstance(m, str))
    )


def _flatten(node: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(node, dict) and not node and not prefix:
        return {}
    if isinstance(node, dict) and node:
        out: dict[str, Any] = {}
        for key, value in node.items():
            out.update(_flatten(value, f"{prefix}.{key}" if prefix else str(key)))
        return out
    return {prefix: node}


def changed_keys(name: str, before: str | None, after: str | None) -> list[str]:
    """``file:dotted.path`` of every leaf that differs between two YAML texts."""
    try:
        old = _flatten(load_yaml_mapping(before, name))
        new = _flatten(load_yaml_mapping(after, name))
    except ConfigError:
        return [f"{name}:"]
    keys = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    return [f"{name}:{k}" for k in keys]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# -- export / import ------------------------------------------------------------------------------
def _redact(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: (REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) and v else _redact(v))
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_redact(v) for v in node]
    return node


def _restore(node: Any, current: Any) -> Any:
    if node == REDACTED:
        return current if current is not None else node  # no value to keep: refused later
    if isinstance(node, dict):
        cur = current if isinstance(current, dict) else {}
        return {k: _restore(v, cur.get(k)) for k, v in node.items()}
    return node


def export_bundle(ctx: AppContext) -> str:
    files = read_managed(ctx)
    bundle = {
        "local_ai_config_export": 1,
        "exported_at": _now(),
        "note": "secrets are excluded (values shown as <redacted> keep the target's value)",
        "files": {
            name: _redact(load_yaml_mapping(text, name))
            for name, text in files.items()
            if text is not None
        },
    }
    return yaml.safe_dump(bundle, sort_keys=True)


def _bundle_files(
    bundle: Mapping[str, Any], current: Mapping[str, str | None] | None = None
) -> dict[str, str | None]:
    if bundle.get("local_ai_config_export") != 1:
        raise UsageError("not a local-ai configuration export (local_ai_config_export: 1)")
    files = bundle.get("files")
    if not isinstance(files, dict) or not files:
        raise UsageError("the export has no files")
    unknown = sorted(set(files) - set(MANAGED))
    if unknown:
        raise UsageError(f"unknown file(s) in the export: {', '.join(unknown)}")
    out: dict[str, str | None] = {}
    for name, given in files.items():
        if not isinstance(given, dict):
            raise UsageError(f"{name}: must be a mapping")
        data = given
        if current is not None:
            data = _restore(given, load_yaml_mapping(current.get(name), name))
        if _has_redacted(data):
            raise UsageError(f"{name}: {REDACTED} value without a current value to keep")
        out[name] = render_file(name, data)
    return out


def _has_redacted(node: Any) -> bool:
    if isinstance(node, dict):
        return any(_has_redacted(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_redacted(v) for v in node)
    return bool(node == REDACTED)


def import_files(ctx: AppContext, text: str) -> dict[str, str | None]:
    """New managed file texts from an export bundle (validated by :func:`propose`);
    ``<redacted>`` values keep the target host's current value."""
    return _bundle_files(load_yaml_mapping(text, "import"), read_managed(ctx))


# -- progress sink -----------------------------------------------------------------------------
class JobLike(Protocol):
    """What :class:`ApplyWorkflow` reports to (``webadmin.jobs.JobHandle``, :class:`CliJob`)."""

    @property
    def id(self) -> str: ...
    def log(self, line: str) -> None: ...
    def progress(self, percent: float | None, message: str | None = None) -> None: ...
    def check(self) -> None: ...
    def set_result(self, **values: Any) -> None: ...


@dataclass
class CliJob:
    """Progress sink for the CLI: lines go to the console, nothing is cancellable."""

    ctx: AppContext
    id: str = field(default_factory=lambda: "cli-" + secrets.token_hex(4))
    result: dict[str, Any] = field(default_factory=dict)

    def log(self, line: str) -> None:
        self.ctx.console.verbose(line)

    def progress(self, percent: float | None, message: str | None = None) -> None:
        if message:
            self.ctx.console.step(message)

    def check(self) -> None:
        return None

    def set_result(self, **values: Any) -> None:
        self.result.update(values)


# -- apply backends --------------------------------------------------------------------------------
class ApplyBackend(Protocol):
    def apply(self, tx: Transaction, target: str, before: Settings, after: Settings) -> None:
        """Re-render what ``target`` reads at start (unit files) and restart it."""

    def healthy(self, target: str) -> bool:
        """One health probe (health endpoint + ``/v1/models``)."""

    def restore(self, targets: Sequence[str]) -> None:
        """After the files were restored: reload systemd, restart ``targets``."""


def _with_settings(ctx: AppContext, settings: Settings) -> AppContext:
    sub = dataclasses.replace(ctx)
    sub.__dict__["settings"] = settings
    return sub


_EXEC_RE = re.compile(r"^ExecStart=((?:.*\\\n)*.*)$", re.MULTILINE)


def swap_exec_args(
    text: str,
    old_tail: Sequence[str],
    new_tail: Sequence[str],
    replace: Mapping[str, str] | None = None,
) -> str:
    """Replace the trailing operator arguments of a unit's ExecStart (the tuning profile
    and every managed argument before them are kept as rendered by the installer)."""
    match = _EXEC_RE.search(text)
    if match is None:
        raise ApplyError("unit has no ExecStart line", hint="re-run 'local-ai install'")
    body = match.group(1)
    multiline = "\\\n" in body
    tokens = body.replace("\\\n", " ").split()
    tail = list(old_tail)
    if tail and tokens[-len(tail) :] != tail:
        raise ApplyError(
            "the unit's ExecStart does not end with the configured extra_args: it was "
            "edited outside local-ai",
            hint="re-run 'local-ai install' to re-render it, then retry",
        )
    head = tokens[: len(tokens) - len(tail)]
    for flag, value in (replace or {}).items():
        if flag in head:
            index = head.index(flag)
            if index + 1 < len(head):
                head[index + 1] = value
    from local_ai_infra.runtimes import systemd  # noqa: PLC0415

    new_tokens = head + [systemd.safe_token(t, "ExecStart argument") for t in new_tail]
    joined = " \\\n    ".join(new_tokens) if multiline else " ".join(new_tokens)
    return text[: match.start(1)] + joined + text[match.end(1) :]


_OLLAMA_MANAGED_ENV = {
    "OLLAMA_HOST",
    "OLLAMA_ORIGINS",
    "OLLAMA_KEEP_ALIVE",
    "OLLAMA_MAX_LOADED_MODELS",
    "OLLAMA_NO_CLOUD",
}
_ENV_LINE = re.compile(r'^Environment="([A-Z0-9_]+)=([^"]*)"$', re.MULTILINE)


class HostApplyBackend:
    """The real host: unit files re-rendered in place, ``systemctl`` restarts, probes."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.units: dict[str, list[str]] = {}

    def _runtime(self, name: str) -> Any:
        from local_ai_infra.runtimes import get_runtime  # noqa: PLC0415

        return get_runtime(name)

    def apply(self, tx: Transaction, target: str, before: Settings, after: Settings) -> None:
        from local_ai_infra.runtimes import systemd  # noqa: PLC0415

        ctx = self.ctx
        if target == API_TARGET:
            self.units[target] = [API_UNIT]
            if systemd.unit_path(ctx, API_UNIT).exists():
                tx.run(["systemctl", "restart", API_UNIT], description=f"restart {API_UNIT}")
            return
        rt = self._runtime(target)
        key = SECTION[target]
        old_cfg, new_cfg = getattr(before.runtimes, key), getattr(after.runtimes, key)
        units = [u for u in rt.units(ctx) if systemd.unit_path(ctx, u).exists()]
        if target == "ollama":
            units = [str(rt.dropin_path(ctx))] if rt.dropin_path(ctx).exists() else []
        self.units[target] = rt.units(ctx)
        if not units:
            ctx.console.info(f"{target}: not installed on this host, configuration only")
            return
        if target == "ollama":
            self._ollama(tx, rt, old_cfg, after)
        else:
            replace = (
                {"--models-max": str(new_cfg.models_max)}
                if target == "llama.cpp"
                else {"--gpu-memory-utilization": f"{new_cfg.gpu_memory_utilization:.2f}"}
            )
            for unit in units:
                path = systemd.unit_path(ctx, unit)
                text = path.read_text(encoding="utf-8")
                new = swap_exec_args(
                    text, list(old_cfg.extra_args), list(new_cfg.extra_args), replace
                )
                tx.write_file(path, new.encode(), mode=0o644)
            if adapter_plan(before, target) != adapter_plan(after, target):
                self._adapters(tx, target, rt, after)
        systemd.daemon_reload(tx)
        for unit in rt.units(ctx):
            tx.run(
                ["systemctl", "restart", unit],
                description=f"restart {unit}",
                hint=f"journalctl -u {unit} -e",
            )

    def _adapters(self, tx: Transaction, target: str, rt: Any, after: Settings) -> None:
        """Re-render what carries the LoRA adapters: llama.cpp ``models.ini``, vLLM units."""
        from local_ai_infra.models import adapters  # noqa: PLC0415
        from local_ai_infra.models.store import ModelLock  # noqa: PLC0415
        from local_ai_infra.runtimes import systemd  # noqa: PLC0415

        adapters.verify_attached(after, target)
        sub = _with_settings(self.ctx, after)
        backend = model_switch.HostBackend(sub)
        lock = ModelLock.load(sub.paths)
        served = [backend._served(lock, s, target) for s in backend._selections(after, target)]
        plan = adapters.mounts(after, target)
        if target == "llama.cpp":
            preset = rt.preset_file(sub)
            tx.write_file(preset, rt.render_presets(served, plan).encode(), mode=0o640)
            return
        profile = rt.recorded_profile(sub)
        if profile:
            rt.apply_profile(
                SimpleNamespace(args=profile.get("args", []), env=profile.get("env", {}))
            )
        ports = {str(u["model"]): int(u["port"]) for u in rt._state(sub).get("units", [])}
        engine = rt.engine(sub)
        for model in served:
            if model.alias not in ports:
                continue
            unit = f"local-ai-vllm-{model.alias}.service"
            text = rt.render_unit(sub, engine, model, ports[model.alias])
            tx.write_file(systemd.unit_path(sub, unit), text.encode(), mode=0o644)

    def _ollama(self, tx: Transaction, rt: Any, old_cfg: Any, after: Settings) -> None:
        path = rt.dropin_path(self.ctx)
        existing = dict(_ENV_LINE.findall(path.read_text(encoding="utf-8")))
        profile = {
            k: v
            for k, v in existing.items()
            if k not in _OLLAMA_MANAGED_ENV and k not in old_cfg.env
        }
        rt.apply_profile(SimpleNamespace(args=[], env=profile, notes=[]))
        text = rt.render_dropin(_with_settings(self.ctx, after))
        tx.write_file(path, text.encode(), mode=0o644)

    def healthy(self, target: str) -> bool:
        from local_ai_infra.runtimes.base import http_get, read_token  # noqa: PLC0415

        if target == API_TARGET:
            port = self.ctx.settings.api_front.internal_port
            return http_get(f"http://127.0.0.1:{port}/healthz").ok
        rt = self._runtime(target)
        results = rt.health(self.ctx)
        if not results or not all(r.ok for r in results):
            return False
        for endpoint in rt.endpoints(self.ctx):
            ids = model_switch.model_ids(
                endpoint.base_url + endpoint.models_path, read_token(endpoint.token_file)
            )
            if ids is None:
                return False
        return True

    def restore(self, targets: Sequence[str]) -> None:
        run = self.ctx.cmd.run
        run(["systemctl", "daemon-reload"], check=False)
        for target in targets:
            for unit in self.units.get(target, []):
                run(["systemctl", "restart", unit], check=False)


# -- workflow --------------------------------------------------------------------------------
@dataclass
class ApplyWorkflow:
    ctx: AppContext
    backend: ApplyBackend
    history: ConfigHistory
    health_timeout: float = 180.0
    health_interval: float = 3.0
    sleep: Callable[[float], None] = time.sleep

    def _wait(self, target: str, job: JobLike) -> bool:
        def healthy() -> bool:
            return self.backend.healthy(target)

        def on_retry(attempt: int) -> None:
            job.check()
            job.log(f"{target}: health check {attempt}: not ready")

        return model_switch.wait_healthy(
            healthy,
            timeout=self.health_timeout,
            interval=self.health_interval,
            sleep=self.sleep,
            on_retry=on_retry,
        )

    def run(self, change: ChangeSet, job: JobLike) -> dict[str, Any]:
        ctx = self.ctx
        paths = managed_paths(ctx)
        current = read_managed(ctx)
        stale = [n for n in change.files if current.get(n) != change.before.get(n)]
        if stale:
            raise UsageError(
                f"{', '.join(stale)} changed since the preview: prepare the change again"
            )
        self.history.ensure_baseline(current)
        before = settings_from_text(current.get(CONFIG))
        after_files = {**current, **change.files}
        after = validate_files(after_files)
        job.log(f"change {change.id}: {change.summary}")
        for line in change.diff().splitlines()[:200]:
            job.log(line)
        try:
            with ctx.transaction(f"config-{change.source}-{change.kind}") as tx:

                def restore_previous() -> None:
                    job.log("rollback: restarting on the previous configuration")
                    self.backend.restore(change.restart)

                if change.restart:
                    tx.on_rollback("restart on the previous configuration", restore_previous)
                for name, text in change.files.items():
                    path = paths[name]
                    if text is None:
                        tx.remove_file(path)
                    else:
                        tx.mkdir(path.parent, mode=0o750)
                        tx.write_file(path, text.encode(), mode=0o640)
                job.progress(30, "files written (backups kept, journaled)")
                for target in change.restart:
                    job.check()
                    job.log(f"{target}: re-render and restart")
                    self.backend.apply(tx, target, before, after)
                if change.restart and not ctx.dry_run:
                    job.progress(60, "restarted; waiting for health checks")
                for target in change.restart:
                    if not self._wait(target, job):
                        raise VerificationError(  # noqa: TRY301 - rolls the transaction back
                            f"{target} did not become healthy within {self.health_timeout:.0f}s",
                            hint="the previous configuration was restored; see the runtime logs",
                        )
                    job.log(f"{target}: healthy, /v1/models answers")
        except Exception as exc:
            message = getattr(exc, "message", str(exc))
            self.history.record(change, current, status="rolled-back", job=job.id, error=message)
            job.set_result(rolled_back=True, change=change.id, error=message)
            raise
        ctx.__dict__.pop("settings", None)  # next reads see the new config.yaml
        entry = self.history.record(change, after_files, status="applied", job=job.id)
        job.set_result(rolled_back=False, change=change.id, version=entry["version"])
        job.progress(100, f"applied as configuration version {entry['version']}")
        return entry


def rollback_change(  # noqa: PLR0917
    ctx: AppContext,
    history: ConfigHistory,
    version: int,
    actor: str,
    reason: str,
    source: str = "console",
) -> ChangeSet:
    """Change set restoring every managed file to ``version``."""
    entry = history.get(version)
    files = entry.get("files") or {}
    target = {n: files.get(n) for n in MANAGED if n in files}
    return propose(
        ctx,
        "rollback",
        f"roll back to configuration version {version}",
        target,
        reason=reason or f"rollback to v{version}",
        actor=actor,
        source=source,
    )


__all__ = [
    "API_FRONT",
    "API_TARGET",
    "API_UNIT",
    "CONFIG",
    "HISTORY_DIR",
    "IAC_FILE",
    "MANAGED",
    "POLICY",
    "REDACTED",
    "RUNTIME_TARGETS",
    "SECTION",
    "ApplyBackend",
    "ApplyWorkflow",
    "ChangeSet",
    "CliJob",
    "ConfigHistory",
    "HostApplyBackend",
    "IacMarkers",
    "JobLike",
    "PendingChanges",
    "Settings",
    "affected_targets",
    "changed_keys",
    "drift",
    "dump_config",
    "export_bundle",
    "files_from_document",
    "get_key",
    "history_for",
    "import_files",
    "load_iac",
    "load_yaml_mapping",
    "managed_paths",
    "parse_key",
    "propose",
    "read_managed",
    "record_external",
    "render_file",
    "rollback_change",
    "settings_from_text",
    "swap_exec_args",
    "unified_diff",
    "validate_files",
    "with_key",
]
