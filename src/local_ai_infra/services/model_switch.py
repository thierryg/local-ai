"""Switch the model served by a runtime, with health check and automatic rollback (I-3).

One use case shared by ``local-ai models switch`` and the web console
(``webadmin.operations.switch_model``)::

    switch_served_model(ctx, "qwen3-8b", runtime="llama.cpp", revision="3f2a91")

Inside ONE transaction (journaled, undoable with ``local-ai rollback <op-id>``):

1. ``models.lock``: the requested revision (or the active one) becomes active.
2. ``models.selected`` in ``/etc/local-ai/config.yaml``: when the model is not yet served by
   that runtime, it replaces the runtime's selection (the other runtimes keep theirs). A model
   already served keeps the selection unchanged (only its revision changes).
3. Runtime configuration, re-rendered from the lock and the selection, then a restart:

   ==========  ===========================================================================
   llama.cpp   router presets ``/etc/local-ai/llama.cpp/models.ini`` (the unit, which holds
               the tuning profile, is not rewritten); ``systemctl restart local-ai-llama``
   vLLM        one unit per model (``--served-model-name``, model mount) with the recorded
               tuning profile; new units enabled, changed units restarted, units of models no
               longer served disabled and removed
   Ollama      model must be in Ollama's store (``models install --source ollama``); an
               ``alias`` is created with ``ollama cp`` (undo ``ollama rm``); unit restarted
   ==========  ===========================================================================

4. Health check with retries until ``timeout``: every runtime health endpoint answers, and
   ``GET /v1/models`` (with the API token) lists the served name.

Any failure (exception, SIGINT/SIGTERM, health timeout) undoes steps 3..1 in reverse order,
then -- registered first, so it runs last -- reloads systemd and restarts the runtime on the
previous configuration. The health-timeout failure raises
:class:`~local_ai_infra.core.errors.VerificationError` (exit 8).

The steps that touch the host are behind :class:`SwitchBackend` (Strategy): the host backend
below, or the web console's service ports (:class:`PortsBackend`).
"""

from __future__ import annotations

import copy
import dataclasses
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

import httpx
import yaml

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConfigError,
    PrecheckError,
    UsageError,
    VerificationError,
)
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.models.adapters import mounts as adapter_mounts
from local_ai_infra.models.store import LockEntry, ModelLock
from local_ai_infra.runtimes import Runtime, ServedModel, get_runtime, systemd
from local_ai_infra.runtimes import base as rt_base
from local_ai_infra.runtimes.base import read_token
from local_ai_infra.services.installer import _installed_view
from local_ai_infra.settings import Settings, load_settings
from local_ai_infra.settings.models import ModelSelection

DEFAULT_HEALTH_TIMEOUT = 180.0
DEFAULT_HEALTH_INTERVAL = 3.0

Log = Callable[[str], None]


# --------------------------------------------------------------------------------------------
# Result and health wait
# --------------------------------------------------------------------------------------------


@dataclass
class SwitchResult:
    runtime: str
    requested: str
    previous: str | None
    ok: bool
    rolled_back: bool
    detail: str
    revision: str | None = None
    changed: bool = False
    op_id: str | None = None
    served_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def wait_healthy(
    check: Callable[[], bool],
    *,
    timeout: float,
    interval: float,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_retry: Callable[[int], None] | None = None,
) -> bool:
    """Call ``check`` until it returns True or ``timeout`` seconds have elapsed."""
    deadline = clock() + timeout
    attempt = 0
    while True:
        attempt += 1
        if check():
            return True
        if on_retry is not None:
            on_retry(attempt)
        if clock() >= deadline:
            return False
        sleep(interval)


# --------------------------------------------------------------------------------------------
# Strategy interface
# --------------------------------------------------------------------------------------------


class SwitchBackend(Protocol):
    """Host-touching steps of a switch (the algorithm lives in :func:`run_switch`)."""

    def served(self, runtime: str) -> str | None:
        """Model currently served by ``runtime`` (``None`` when unknown)."""

    def apply(self, tx: Transaction, runtime: str, model_id: str, revision: str | None) -> bool:
        """Write the new configuration and restart; False when nothing had to change."""

    def healthy(self, runtime: str, model_id: str) -> bool:
        """One health probe (no retries)."""

    def restore(self, runtime: str) -> None:
        """Rollback hook, run after the files were restored: restart on the old config."""


def run_switch(
    ctx: AppContext,
    backend: SwitchBackend,
    runtime: str,
    model_id: str,
    *,
    revision: str | None = None,
    tx_name: str = "models-switch",
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
    health_interval: float = DEFAULT_HEALTH_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Log | None = None,
    progress: Callable[[int, str], None] | None = None,
    on_retry: Callable[[int], None] | None = None,
) -> SwitchResult:
    """Template of every switch: transaction, apply, health wait, rollback on failure."""
    say = log or ctx.console.info
    step = progress or (lambda _pct, message: say(message))
    previous = backend.served(runtime)
    say(f"{runtime}: switching {previous or '(none)'} -> {model_id}")
    with ctx.transaction(tx_name) as tx:
        # Registered first, so it runs LAST during rollback: once every file is restored,
        # restart the runtime on the previous configuration.
        def restore_previous() -> None:
            say(f"rollback: restarting {runtime} on the previous configuration")
            backend.restore(runtime)

        tx.on_rollback(f"restart {runtime} on the previous model", restore_previous)
        hook = tx.actions[-1] if tx.actions else None
        changed = backend.apply(tx, runtime, model_id, revision)
        if not changed:
            if hook is not None and tx.actions == [hook]:
                tx.actions.clear()  # nothing changed: no journal entry
            say(f"{runtime} already serves {model_id}" + (f"@{revision}" if revision else ""))
            return SwitchResult(runtime, model_id, previous, True, False, "no change", revision)
        if ctx.dry_run:
            ctx.console.dry(f"would wait up to {health_timeout:.0f}s for {runtime} to be healthy")
            return SwitchResult(
                runtime, model_id, previous, True, False, "dry-run", revision, True, tx.op_id
            )
        step(50, "configuration updated and runtime restarted; waiting for the health check")
        healthy = wait_healthy(
            lambda: backend.healthy(runtime, model_id),
            timeout=health_timeout,
            interval=health_interval,
            sleep=sleep,
            clock=clock,
            on_retry=on_retry,
        )
        if not healthy:
            raise VerificationError(
                f"{runtime} did not become healthy with {model_id} within {health_timeout:.0f}s",
                hint=f"see 'local-ai runtime logs {runtime}'; the previous model was restored",
            )
    step(100, f"{runtime} now serves {model_id}")
    return SwitchResult(runtime, model_id, previous, True, False, "switched", revision, True,
                        tx.op_id)  # fmt: skip


# --------------------------------------------------------------------------------------------
# Host backend: models.lock + config.yaml + runtime files + systemd
# --------------------------------------------------------------------------------------------


def _with_settings(ctx: AppContext, settings: Settings) -> AppContext:
    """Copy of ``ctx`` whose ``settings`` are ``settings`` (same console, runner, paths)."""
    sub = dataclasses.replace(ctx)
    sub.__dict__["settings"] = settings  # cached_property slot
    return sub


def _listed(expected: str, ids: Sequence[str]) -> bool:
    """True when ``/v1/models`` lists ``expected`` (Ollama appends ``:latest`` to bare names)."""
    for item in ids:
        if item == expected or (":" not in expected and item == f"{expected}:latest"):
            return True
    return False


def model_ids(url: str, token: str | None, timeout: float = 5.0) -> list[str] | None:
    """``data[].id`` of an OpenAI-compatible ``/v1/models``; ``None`` when unreachable."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with rt_base.http_client(timeout) as client:
            response = client.get(url, headers=headers)
        if response.status_code != 200:
            return None
        data = response.json().get("data", [])
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    if not isinstance(data, list):
        return None
    return [str(item.get("id")) for item in data if isinstance(item, dict)]


@dataclass
class _Plan:
    runtime: Runtime
    settings: Settings
    model_id: str
    selections: list[ModelSelection]
    served: list[ServedModel]
    served_name: str
    lock_bytes: bytes
    config_text: str | None = None


class HostBackend:
    """The real host: models.lock, config.yaml, runtime files, systemd units."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.served_name: str | None = None
        self.revision: str | None = None
        self._previous_units: dict[str, list[str]] = {}
        self._lock: ModelLock | None = None

    # -- queries ------------------------------------------------------------------------------
    def resolve_runtime(self, model_id: str, runtime: str | None) -> str:
        settings = self.ctx.settings
        if runtime:
            return get_runtime(runtime).name
        for sel in settings.models.selected:
            if sel.id == model_id and sel.runtime:
                return get_runtime(sel.runtime).name
        return get_runtime(settings.runtimes.default).name

    def _selections(self, settings: Settings, runtime: str) -> list[ModelSelection]:
        default = settings.runtimes.default
        return [
            s for s in settings.models.selected if get_runtime(s.runtime or default).name == runtime
        ]

    def served(self, runtime: str) -> str | None:
        ids = [s.id for s in self._selections(self.ctx.settings, runtime)]
        return ", ".join(ids) if ids else None

    # -- apply --------------------------------------------------------------------------------
    def _lock_entry(self, lock: ModelLock, model_id: str, revision: str | None) -> LockEntry:
        if not lock.find(model_id):
            raise UsageError(
                f"{model_id} is not installed",
                hint=f"install it first: local-ai models install {model_id}",
            )
        target: LockEntry | None
        if revision is None:
            target = lock.active(model_id)
        else:
            matches = lock.find(model_id, revision)
            if len(matches) != 1:
                state = "ambiguous" if matches else "not installed"
                raise UsageError(
                    f"{model_id}@{revision}: {state}",
                    hint="see 'local-ai models list --installed' for installed revisions",
                )
            target = matches[0]
        if target is None:  # pragma: no cover - find() returned entries above
            raise UsageError(f"{model_id} is not installed")
        target.active = True
        lock.upsert(target)
        return target

    def _plan(self, runtime_name: str, model_id: str, revision: str | None) -> _Plan:
        ctx = self.ctx
        lock = ModelLock.load(ctx.paths)
        before = lock.to_bytes()
        target = self._lock_entry(lock, model_id, revision)
        self.revision = target.sha
        runtime = get_runtime(runtime_name)
        expected_source = "ollama" if runtime.name == "ollama" else "hf"
        if target.source != expected_source and not (
            target.source == "local" and expected_source == "hf"
        ):
            raise UsageError(
                f"{model_id}@{target.sha[:12]} comes from {target.source}: {runtime.name} "
                f"serves {expected_source} models",
                hint="install the other source (--source) or choose another runtime",
            )
        current = self._selections(ctx.settings, runtime.name)
        selections = list(current)
        config_text = None
        if not any(s.id == model_id for s in current):
            selections = [ModelSelection.model_validate({"id": model_id, "runtime": runtime.name})]
            config_text = self._config_with(runtime.name, selections)
        others = [s for s in ctx.settings.models.selected if s not in current]
        settings = ctx.settings.model_copy(
            update={
                "models": ctx.settings.models.model_copy(
                    update={"selected": tuple(others + selections)}
                )
            }
        )
        served = [self._served(lock, sel, runtime.name) for sel in selections]
        sel = next(s for s in selections if s.id == model_id)
        if runtime.name == "ollama":
            served_name = sel.alias or target.repo
        else:
            served_name = next(m.alias for m, s in zip(served, selections, strict=True) if s is sel)
        after = lock.to_bytes()
        self._lock = lock
        return _Plan(
            runtime,
            settings,
            model_id,
            selections,
            served,
            served_name,
            after if after != before else b"",
            config_text,
        )

    def _served(self, lock: ModelLock, sel: ModelSelection, runtime: str) -> ServedModel:
        entry = lock.active(sel.id)
        if entry is None:
            raise UsageError(
                f"{sel.id} is selected for {runtime} but not installed",
                hint=f"local-ai models install {sel.id}",
            )
        if runtime == "ollama":
            return ServedModel(sel.alias or entry.repo, (), sel.context_length)
        view = _installed_view(entry, sel.id)
        if view is None:  # pragma: no cover - only for a None entry, excluded above
            raise UsageError(f"{sel.id}: no installed files")
        return ServedModel.from_installed(view, sel.alias, sel.context_length)

    def _config_path(self) -> Path:
        return self.ctx.config_file or self.ctx.paths.config_file

    def _config_with(self, runtime: str, selections: list[ModelSelection]) -> str:
        """config.yaml text with ``runtime``'s selection replaced (validated)."""
        path = self._config_path()
        data: dict[str, Any] = {}
        if path.exists():
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(loaded, dict):
                raise ConfigError(f"{path}: top level must be a mapping")
            data = copy.deepcopy(loaded)
        default = self.ctx.settings.runtimes.default
        models = data.setdefault("models", {})
        kept = []
        for item in models.get("selected") or []:
            name = item.get("runtime") if isinstance(item, dict) else None
            if isinstance(item, dict) and get_runtime(name or default).name != runtime:
                kept.append(item)
        kept += [s.model_dump(mode="json", exclude_none=True) for s in selections]
        models["selected"] = kept
        text = (
            "# /etc/local-ai/config.yaml - managed by local-ai (install, models switch).\n"
            + yaml.safe_dump(data, sort_keys=True)
        )
        with tempfile.TemporaryDirectory(prefix="lai-switch-") as tmp:
            candidate = Path(tmp) / "config.yaml"
            candidate.write_text(text, encoding="utf-8")
            load_settings(candidate, environ={})  # raises ConfigError with every problem
        return text

    def apply(self, tx: Transaction, runtime: str, model_id: str, revision: str | None) -> bool:
        ctx = self.ctx
        plan = self._plan(runtime, model_id, revision)
        self.served_name = plan.served_name
        if not plan.lock_bytes and plan.config_text is None:
            return False
        rt = plan.runtime
        rt.apply_version_override(plan.settings, allow_unverified=True, warn=ctx.console.verbose)
        sub = _with_settings(ctx, plan.settings)
        systemd.require_systemd(ctx, f"switching the model served by {rt.name}")
        self._previous_units[rt.name] = rt.units(ctx)
        if plan.lock_bytes:
            tx.write_file(ctx.paths.models_lock, plan.lock_bytes, mode=0o644)
        if plan.config_text is not None:
            tx.mkdir(self._config_path().parent, mode=0o750)
            tx.write_file(self._config_path(), plan.config_text.encode(), mode=0o640)
        if rt.name == "llama.cpp":
            self._apply_llamacpp(sub, tx, rt, plan)
        elif rt.name == "vllm":
            self._apply_vllm(sub, tx, rt, plan)
        else:
            self._apply_ollama(sub, tx, rt, plan)
        return True

    def _apply_llamacpp(self, ctx: AppContext, tx: Transaction, rt: Any, plan: _Plan) -> None:
        unit = rt.units(ctx)[0]
        if not systemd.unit_path(ctx, unit).exists() and not ctx.dry_run:
            raise PrecheckError(
                f"{unit} is not installed", hint="install the runtime: local-ai install"
            )
        preset = rt.preset_file(ctx)
        tx.mkdir(preset.parent, mode=0o750)
        lora = adapter_mounts(plan.settings, rt.name)
        tx.write_file(preset, rt.render_presets(plan.served, lora).encode(), mode=0o640)
        tx.run(["systemctl", "restart", unit], description=f"restart {unit}",
               hint=f"journalctl -u {unit} -e")  # fmt: skip

    def _apply_vllm(self, ctx: AppContext, tx: Transaction, rt: Any, plan: _Plan) -> None:
        old_units = rt.units(ctx)
        profile = rt.recorded_profile(ctx)
        if profile:
            rt.apply_profile(SimpleNamespace(args=profile.get("args", []),
                                             env=profile.get("env", {})))  # fmt: skip
        rt.configure(ctx, tx, plan.served)
        new_units = {f"local-ai-vllm-{m.alias}.service" for m in plan.served}
        stale = [u for u in old_units if u not in new_units]
        for unit in stale:
            tx.run(["systemctl", "disable", "--now", unit],
                   undo=["systemctl", "enable", "--now", unit])  # fmt: skip
            tx.remove_file(systemd.unit_path(ctx, unit))
        if stale:
            systemd.daemon_reload(tx)
        # configure() restarts only units whose file changed: make the switch explicit.
        for unit in sorted(new_units & set(old_units)):
            tx.run(["systemctl", "restart", unit], description=f"restart {unit}")

    def _apply_ollama(self, ctx: AppContext, tx: Transaction, rt: Any, plan: _Plan) -> None:
        if ctx.cmd.which("ollama") is None:
            raise PrecheckError("ollama is not installed on this host")
        sel = next(s for s in plan.selections if s.id == plan.model_id)
        entry = self._lock.active(sel.id) if self._lock is not None else None
        if sel.alias and entry is not None and sel.alias != entry.repo:
            exists = ctx.cmd.run(["ollama", "show", sel.alias], mutating=False, check=False).ok
            tx.run(
                ["ollama", "cp", entry.repo, sel.alias],
                undo=None if exists else ["ollama", "rm", sel.alias],
                description=f"ollama alias {sel.alias} -> {entry.repo}",
            )
        unit = rt.units(ctx)[0]
        tx.run(["systemctl", "restart", unit], description=f"restart {unit}")

    # -- health and restore ----------------------------------------------------------------
    def healthy(self, runtime: str, model_id: str) -> bool:
        rt = get_runtime(runtime)
        results = rt.health(self.ctx)
        if not results or not all(r.ok for r in results):
            return False
        expected = self.served_name or model_id
        endpoints = rt.endpoints(self.ctx)
        if runtime == "vllm":
            endpoints = [e for e in endpoints if e.model == expected] or endpoints
        for endpoint in endpoints:
            ids = model_ids(
                endpoint.base_url + endpoint.models_path, read_token(endpoint.token_file)
            )
            if ids is not None and _listed(expected, ids):
                return True
        self.ctx.console.verbose(f"{runtime}: /v1/models does not list {expected} yet")
        return False

    def restore(self, runtime: str) -> None:
        run = self.ctx.cmd.run
        run(["systemctl", "daemon-reload"], check=False)
        rt = get_runtime(runtime)
        units = self._previous_units.get(rt.name) or rt.units(self.ctx)
        for unit in units:
            run(["systemctl", "restart", unit], check=False)


def switch_served_model(
    ctx: AppContext,
    model_id: str,
    *,
    runtime: str | None = None,
    revision: str | None = None,
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
    health_interval: float = DEFAULT_HEALTH_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    backend: HostBackend | None = None,
) -> SwitchResult:
    """Make ``runtime`` serve ``model_id`` (at ``revision``); roll back when unhealthy."""
    host = backend or HostBackend(ctx)
    name = host.resolve_runtime(model_id, runtime)
    ctx.require_root("switching the served model")
    ctx.start_operation_log("models-switch")
    target = f"{model_id}@{revision}" if revision else model_id
    ctx.confirm(f"Switch {name} to {target} (the runtime restarts)?")
    result = run_switch(
        ctx,
        host,
        name,
        model_id,
        revision=revision,
        tx_name=f"models-switch-{name}",
        health_timeout=health_timeout,
        health_interval=health_interval,
        sleep=sleep,
        clock=clock,
        on_retry=lambda n: ctx.console.verbose(f"health check {n}: not ready"),
    )
    result.revision = host.revision
    result.served_name = host.served_name
    if result.changed and not ctx.dry_run:
        ctx.console.ok(
            f"{name} now serves {host.served_name} ({model_id}@{(host.revision or '')[:12]})"
        )
        ctx.console.info(f"undo with: local-ai rollback {result.op_id}")
    return result


# --------------------------------------------------------------------------------------------
# Web console backend (its Services ports)
# --------------------------------------------------------------------------------------------


class PortsBackend:
    """Adapter from the web console's ``Services`` ports (demo or real) to a backend."""

    def __init__(self, ctx: AppContext, services: Any, tx_name: str) -> None:
        self.ctx = ctx
        self.services = services
        self.tx_name = tx_name

    def served(self, runtime: str) -> str | None:
        value = self.services.runtimes.served_model(runtime)
        return str(value) if value else None

    def apply(self, tx: Transaction, runtime: str, model_id: str, revision: str | None) -> bool:
        if self.served(runtime) == model_id:
            return False
        self.services.runtimes.set_served_model(tx, runtime, model_id)
        self.services.runtimes.action(tx, runtime, "restart")
        return True

    def healthy(self, runtime: str, model_id: str) -> bool:
        return bool(self.services.runtimes.health(runtime))

    def restore(self, runtime: str) -> None:
        with self.ctx.transaction(f"{self.tx_name}-restore") as tx2:
            self.services.runtimes.action(tx2, runtime, "restart")


__all__ = [
    "HostBackend",
    "PortsBackend",
    "SwitchBackend",
    "SwitchResult",
    "run_switch",
    "switch_served_model",
    "wait_healthy",
]
