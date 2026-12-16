"""Use cases behind the console's mutating actions.

* :class:`ConfigEditor` edits a **whitelist** of operator settings in
  ``/etc/local-ai/config.yaml``: validation with the real pydantic schema, unified diff for
  the confirmation dialog, write through a Transaction (backup + journal + rollback).
* :func:`switch_model` runs the shared switch use case (:mod:`local_ai_infra.services.
  model_switch`, also behind ``local-ai models switch``) as a background job: new
  configuration, restart, health check, and rollback (config + restart on the previous
  model) when the runtime does not come back healthy.
"""

from __future__ import annotations

import copy
import difflib
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from local_ai_infra.core.errors import ApplyError, ConfigError, UsageError, VerificationError
from local_ai_infra.i18n import N_
from local_ai_infra.services import model_switch as _switch
from local_ai_infra.settings import load_settings
from local_ai_infra.webadmin.services import RuntimesAdapter

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webadmin.jobs import JobHandle
    from local_ai_infra.webadmin.services import Services


@dataclass(frozen=True)
class Field:
    key: str
    kind: str  # "bool" | "int" | "float" | "str" | "choice"
    label: str
    """English message key (``N_``), translated by the template."""
    choices: tuple[str, ...] = ()


# Runtime settings an admin may change from the browser. Ports, binaries and extra_args
# stay installer/CLI-only: they change the attack surface (D-02) or need an allowlist.
RUNTIME_FIELDS: Mapping[str, tuple[str, tuple[Field, ...]]] = {
    "llama.cpp": (
        "llama_cpp",
        (
            Field("enabled", "bool", N_("Enabled")),
            Field("models_max", "int", N_("Max simultaneously loaded models (router mode)")),
            Field(
                "backend",
                "choice",
                N_("Backend"),
                ("auto", "cpu", "cuda", "rocm", "vulkan", "sycl"),
            ),
        ),
    ),
    "vllm": (
        "vllm",
        (
            Field("enabled", "bool", N_("Enabled")),
            Field("gpu_memory_utilization", "float", N_("GPU memory utilization (0.1-1.0)")),
        ),
    ),
    "ollama": (
        "ollama",
        (
            Field("enabled", "bool", N_("Enabled")),
            Field("max_loaded_models", "int", N_("Max loaded models")),
            Field("keep_alive", "str", N_("Keep-alive (e.g. 5m)")),
        ),
    ),
}


def _coerce(field: Field, raw: str | None) -> Any:
    value = (raw or "").strip()
    try:
        if field.kind == "bool":
            return value.lower() in ("1", "true", "yes", "on")
        if field.kind == "int":
            return int(value)
        if field.kind == "float":
            return float(value)
    except ValueError as exc:
        raise UsageError(f"{field.label}: not a valid {field.kind}: {value!r}") from exc
    if field.kind == "choice" and value not in field.choices:
        raise UsageError(f"{field.label}: must be one of {', '.join(field.choices)}")
    if len(value) > 64:
        raise UsageError(f"{field.label}: value too long")
    return value


@dataclass
class ConfigChange:
    path: Path
    before: str
    after: str
    data: dict[str, Any]

    @property
    def diff(self) -> str:
        return "".join(
            difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=f"{self.path} (current)",
                tofile=f"{self.path} (new)",
            )
        )

    @property
    def changed(self) -> bool:
        return self.before != self.after


class ConfigEditor:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.path = ctx.config_file or ctx.paths.config_file

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ConfigError(f"{self.path}: top level must be a mapping")
        return data

    def current_values(self, runtime: str) -> dict[str, Any]:
        section, fields = self._fields(runtime)
        settings = getattr(self.ctx.settings.runtimes, section)
        return {f.key: getattr(settings, f.key) for f in fields}

    def _fields(self, runtime: str) -> tuple[str, tuple[Field, ...]]:
        if runtime not in RUNTIME_FIELDS:
            raise UsageError(f"unknown runtime: {runtime!r}")
        return RUNTIME_FIELDS[runtime]

    def propose(self, mutate: Callable[[dict[str, Any]], None]) -> ConfigChange:
        before_data = self.load()
        before = yaml.safe_dump(before_data, sort_keys=True) if before_data else ""
        data = copy.deepcopy(before_data)
        mutate(data)
        after = yaml.safe_dump(data, sort_keys=True)
        self._validate(after)
        return ConfigChange(self.path, before, after, data)

    def propose_runtime(self, runtime: str, form: Mapping[str, str]) -> ConfigChange:
        section, fields = self._fields(runtime)
        values = {f.key: _coerce(f, form.get(f.key)) for f in fields}

        def mutate(data: dict[str, Any]) -> None:
            node = data.setdefault("runtimes", {}).setdefault(section, {})
            node.update(values)

        return self.propose(mutate)

    def _validate(self, text: str) -> None:
        with tempfile.TemporaryDirectory(prefix="lai-cfg-") as tmp:
            candidate = Path(tmp) / "config.yaml"
            candidate.write_text(text, encoding="utf-8")
            load_settings(candidate, environ={})  # raises ConfigError with every problem

    def apply(self, tx: Transaction, change: ConfigChange) -> bool:
        if not change.changed:
            return False
        tx.mkdir(change.path.parent, mode=0o755)
        return tx.write_file(change.path, change.after.encode(), mode=0o640)

    # -- specific edits ------------------------------------------------------------------
    def set_default_model(self, tx: Transaction, model_id: str) -> ConfigChange:
        change = self.propose(
            lambda d: d.setdefault("clients", {}).__setitem__("default_model", model_id)
        )
        self.apply(tx, change)
        return change

    def set_served_model(self, tx: Transaction, runtime: str, model_id: str) -> ConfigChange:
        """Fallback when the runtime has no native switch: rewrite ``models.selected``."""

        def mutate(data: dict[str, Any]) -> None:
            models = data.setdefault("models", {})
            default_rt = (data.get("runtimes") or {}).get("default", "llama.cpp")
            kept = [
                s
                for s in models.get("selected") or []
                if isinstance(s, dict) and (s.get("runtime") or default_rt) != runtime
            ]
            kept.append({"id": model_id, "runtime": runtime})
            models["selected"] = kept

        change = self.propose(mutate)
        self.apply(tx, change)
        return change


# -- model switch -----------------------------------------------------------------------
# The switch itself is the shared use case services.model_switch (also behind
# 'local-ai models switch'); this module only adapts it to background jobs.
SwitchResult = _switch.SwitchResult


def wait_healthy(
    check: Callable[[], bool],
    *,
    timeout: float,
    interval: float,
    job: JobHandle | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    def on_retry(attempt: int) -> None:
        if job is not None:
            job.check()
            job.log(f"health check {attempt}: not ready")

    return _switch.wait_healthy(
        check, timeout=timeout, interval=interval, sleep=sleep, on_retry=on_retry
    )


def _backend(ctx: AppContext, services: Services, tx_name: str) -> _switch.SwitchBackend:
    """Real host (models.lock + runtime files) for the production adapters, else the ports."""
    if isinstance(services.runtimes, RuntimesAdapter):
        return _switch.HostBackend(ctx)
    return _switch.PortsBackend(ctx, services, tx_name)


def switch_model(
    ctx: AppContext,
    services: Services,
    runtime: str,
    model_id: str,
    job: JobHandle,
    *,
    health_timeout: float = 180.0,
    health_interval: float = 3.0,
    sleep: Callable[[float], None] = time.sleep,
) -> SwitchResult:
    """Switch the model served by ``runtime``; roll back on a failed health check."""
    installed = {m["id"] for m in services.models.installed()}
    if model_id not in installed:
        raise UsageError(f"model not installed: {model_id}", hint="install it first")
    tx_name = f"web-switch-model-{runtime}"
    backend = _backend(ctx, services, tx_name)
    previous = backend.served(runtime)

    def on_retry(attempt: int) -> None:
        job.check()
        job.log(f"health check {attempt}: not ready")

    try:
        result = _switch.run_switch(
            ctx,
            backend,
            runtime,
            model_id,
            tx_name=tx_name,
            health_timeout=health_timeout,
            health_interval=health_interval,
            sleep=sleep,
            log=job.log,
            progress=job.progress,
            on_retry=on_retry,
        )
    except (VerificationError, ApplyError) as exc:
        job.log(f"rolled back: {exc.message}")
        job.set_result(rolled_back=True, previous=previous)
        raise
    if result.changed:
        job.set_result(rolled_back=False, previous=previous, current=model_id)
    return result
