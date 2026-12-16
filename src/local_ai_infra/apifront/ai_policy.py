"""AI policy of the API front: model presets, routing switches and limits, hot-reloaded.

The console writes ``/etc/local-ai/ai-policy.yaml`` (through a Transaction, versioned in
the configuration history); the API front re-reads it when its modification time, size or
inode changes (checked at most every :data:`RELOAD_INTERVAL` seconds), so presets and
limits apply to the next request without a restart. A file that does not validate is
ignored with a warning and the last good policy is kept (the console validates before
writing, so this only happens after a hand edit).

Hook points in :mod:`local_ai_infra.apifront.app` (kept to three lines there):

* ``visible(model)`` filters ``GET /v1/models``;
* ``await admit(call, runtime, users)`` after the routing decision: disabled model (404),
  limits (429/400), presets and the output cap (payload rewritten);
* ``finish(call)`` when the response ends (releases concurrency, corrects token buckets).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, ValidationError, field_validator

from local_ai_infra.apifront.limits import (
    LimitExceeded,
    LimitsEngine,
    LimitsSettings,
    Subject,
    Ticket,
    estimate_tokens,
)
from local_ai_infra.apifront.presets import (
    ModelPreset,
    apply_preset,
    cap_output,
    clamp_ranges,
    find_preset,
    requested_output,
    strip_client_only,
)
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.base import StrictModel

log = logging.getLogger("local_ai.apifront")

POLICY_FILE = "ai-policy.yaml"
RELOAD_INTERVAL = 2.0
_MODEL_KEY = r"^[A-Za-z0-9*?\[\]][A-Za-z0-9._:/@+*?\[\]-]{0,199}$"


class RoutingPolicy(StrictModel):
    disabled_models: tuple[str, ...] = ()
    """Served models hidden from ``/v1/models`` and refused (404) for every client."""


class AiPolicyFile(StrictModel):
    """Schema of ``/etc/local-ai/ai-policy.yaml``."""

    version: int = Field(1, ge=1, le=1)
    presets: dict[str, ModelPreset] = Field(default_factory=dict)
    routing: RoutingPolicy = RoutingPolicy()
    limits: LimitsSettings = LimitsSettings()

    @field_validator("presets")
    @classmethod
    def _keys(cls, value: dict[str, ModelPreset]) -> dict[str, ModelPreset]:
        import re  # noqa: PLC0415

        for key in value:
            if not re.match(_MODEL_KEY, key):
                raise ValueError(f"presets: invalid model name or pattern {key!r}")
        return value


def policy_path(etc: Path) -> Path:
    return etc / POLICY_FILE


def parse_policy(text: str, *, source: str = POLICY_FILE) -> AiPolicyFile:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{source}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: top level must be a mapping")
    try:
        return AiPolicyFile.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}" for err in exc.errors()
        )
        raise ConfigError(f"{source}: {problems}") from exc


def load_policy(path: Path) -> AiPolicyFile:
    if not path.exists():
        return AiPolicyFile()
    return parse_policy(path.read_text(encoding="utf-8"), source=str(path))


def dump_policy(policy: AiPolicyFile) -> str:
    data = policy.model_dump(mode="json", exclude_defaults=True)
    data["version"] = 1
    return (
        "# /etc/local-ai/ai-policy.yaml - managed by the local-ai console (presets, routing,\n"
        "# limits). Hot-reloaded by the API front. Edit through the console to keep history.\n"
        + yaml.safe_dump(data, sort_keys=True)
    )


class PolicyRejected(Exception):
    def __init__(self, status: int, message: str, headers: Mapping[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = dict(headers or {})


@dataclass
class _Stamp:
    key: tuple[int, int, int] | None = None
    checked: float = 0.0


@dataclass
class AiPolicy:
    """Hot-reloaded policy + the in-memory limits engine (per process)."""

    path: Path | None
    clock: Callable[[], float] = time.monotonic
    policy: AiPolicyFile = field(default_factory=AiPolicyFile)
    engine: LimitsEngine = field(default_factory=LimitsEngine)
    tickets: dict[str, Ticket] = field(default_factory=dict)
    on_clamp: Callable[[str, str], None] | None = None
    """Called with (model, key) for every client value clamped into a preset range."""
    _stamp: _Stamp = field(default_factory=_Stamp)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def for_etc(cls, etc: Path) -> AiPolicy:
        return cls(policy_path(etc))

    def current(self) -> AiPolicyFile:
        if self.path is None:
            return self.policy
        now = self.clock()
        with self._lock:
            if now - self._stamp.checked < RELOAD_INTERVAL and self._stamp.checked:
                return self.policy
            self._stamp.checked = now
            try:
                st = os.stat(self.path)
                key: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
            except FileNotFoundError:
                key = None
            except OSError as exc:
                log.warning("ai policy not readable: %s", exc)
                return self.policy
            if key == self._stamp.key:
                return self.policy
            try:
                self.policy = load_policy(self.path) if key else AiPolicyFile()
                self._stamp.key = key
                log.info("ai policy loaded (%d preset(s))", len(self.policy.presets))
            except (ConfigError, OSError) as exc:
                self._stamp.key = key
                log.warning("ai policy rejected, keeping the previous one: %s", exc)
            return self.policy

    # -- hook points --------------------------------------------------------------------------
    def visible(self, model: str) -> bool:
        return model not in self.current().routing.disabled_models

    async def admit(self, call: Any, runtime: str, users: Any = None) -> None:
        """Apply routing switches, limits and presets to a routed ``/v1`` call."""
        policy = self.current()
        target = call.target or call.requested
        if target in policy.routing.disabled_models or (
            call.requested in policy.routing.disabled_models
        ):
            raise PolicyRejected(404, f"model '{target}' is disabled by the administrator")
        identity = call.identity
        subject = Subject(
            token=getattr(identity, "id", "-"),
            user=getattr(identity, "user", None) or getattr(identity, "owner", None),
        )
        if subject.user and users is not None:
            subject.groups = _groups_of(users, subject.user)
        endpoint = call.route.template if call.route is not None else ""
        payload = call.payload
        changed = False
        if payload is not None and strip_client_only(payload):
            changed = True  # ignore_eos is reserved to the administrator (presets)
        found = find_preset(policy.presets, call.target, call.requested)
        if payload is not None and found is not None:
            _, preset = found
            payload, applied = apply_preset(payload, preset, endpoint=endpoint, runtime=runtime)
            clamped = clamp_ranges(payload, preset, endpoint=endpoint, runtime=runtime)
            for key in clamped:
                log.info("preset range: %s clamped for model %s", key, target)
                if self.on_clamp is not None:
                    self.on_clamp(str(target), key)
            changed = changed or bool(applied) or bool(clamped)
            if preset.context_length:
                approx = estimate_tokens(call.body)
                if approx > preset.context_length:
                    raise PolicyRejected(
                        400,
                        f"prompt too long for '{target}': about {approx} tokens, the "
                        f"configured context is {preset.context_length}",
                    )
        cap = policy.limits.max_output_tokens
        if payload is not None and cap:
            changed = cap_output(payload, cap, endpoint=endpoint) or changed
        if changed and payload is not None:
            call.payload = payload
            call.body = json.dumps(payload).encode("utf-8")
        try:
            ticket = await self.engine.admit(
                policy.limits,
                subject,
                model=target,
                input_tokens=estimate_tokens(call.body),
                output_tokens=requested_output(payload or {}),
            )
        except LimitExceeded as exc:
            raise PolicyRejected(exc.status, exc.message, exc.headers) from None
        self.tickets[call.record.request_id] = ticket

    def finish(self, call: Any) -> None:
        ticket = self.tickets.pop(call.record.request_id, None)
        if ticket is None:
            return
        record = call.record
        used = None
        if record.prompt_tokens or record.completion_tokens:
            used = int(record.prompt_tokens or 0) + int(record.completion_tokens or 0)
        self.engine.finish(ticket, used)


def _groups_of(users: Any, username: str) -> tuple[str, ...]:
    try:
        known, _groups = users.snapshot()
    except (AttributeError, OSError, ConfigError):
        return ()
    user = known.get(username)
    return tuple(getattr(user, "groups", ()) or ()) if user is not None else ()


__all__ = [
    "POLICY_FILE",
    "AiPolicy",
    "AiPolicyFile",
    "PolicyRejected",
    "RoutingPolicy",
    "dump_policy",
    "load_policy",
    "parse_policy",
    "policy_path",
]
