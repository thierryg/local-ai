"""Request limits of the API front (``limits:`` of ai-policy.yaml), in addition to the
per-token request bucket of :mod:`local_ai_infra.apifront.policy`.

Enforced per **process** (in-memory buckets; the API front runs as one process; a restart
resets them -- documented, not a cluster-wide quota):

* requests per minute and tokens per minute, per client token, per chat user, per group
  (every group of the user is checked; the strictest wins);
* concurrent requests per chat user (or per token for non-chat clients);
* maximum estimated input tokens and maximum output tokens per request;
* per-model concurrency with a bounded wait queue (length and timeout).

Refusals are HTTP 429 with ``Retry-After`` (seconds, RFC 9110 §10.2.3), or 400 for a
request that can never fit (input too long). Token counts at admission are **estimates**
(request bytes / 4, plus the requested output); the bucket is corrected with the usage
the runtime reports when the response ends.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import Field

from local_ai_infra.settings.base import StrictModel

BYTES_PER_TOKEN = 4
"""Rough estimate used before the runtime reports usage (English text, BPE tokenizers)."""


class LimitRule(StrictModel):
    """One set of limits (0 / ``None`` = unlimited)."""

    requests_per_minute: float = Field(0.0, ge=0, le=1_000_000)
    tokens_per_minute: float = Field(0.0, ge=0, le=1_000_000_000)
    max_concurrent: int = Field(0, ge=0, le=10_000)


class ModelQueue(StrictModel):
    max_concurrent: int = Field(0, ge=0, le=10_000)
    """Simultaneous requests to this model (0 = unlimited)."""
    queue_length: int = Field(0, ge=0, le=100_000)
    """Requests allowed to wait for a slot; beyond, 429."""
    queue_timeout_seconds: float = Field(30.0, gt=0, le=3600)


class LimitsSettings(StrictModel):
    per_token: LimitRule = LimitRule()
    """Default for every client token (the chat gateway is one token: see per_user)."""
    per_user: LimitRule = LimitRule()
    """Default for every chat user (web chat and personal tokens)."""
    groups: dict[str, LimitRule] = Field(default_factory=dict)
    users: dict[str, LimitRule] = Field(default_factory=dict)
    """Per-user overrides (replace ``per_user`` for that user)."""
    tokens: dict[str, LimitRule] = Field(default_factory=dict)
    """Per-token overrides by token id (replace ``per_token``)."""
    max_input_tokens: int = Field(0, ge=0, le=10_000_000)
    max_output_tokens: int = Field(0, ge=0, le=10_000_000)
    models: dict[str, ModelQueue] = Field(default_factory=dict)
    """Per served model (exact name) concurrency and queue."""


class LimitExceeded(Exception):
    def __init__(self, status: int, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after

    @property
    def headers(self) -> dict[str, str]:
        if self.retry_after is None:
            return {}
        return {"Retry-After": str(max(1, math.ceil(self.retry_after)))}


@dataclass
class _Bucket:
    level: float
    stamp: float


class Buckets:
    """Token buckets refilled continuously at ``rate`` per minute, capacity = one minute.

    The level may go negative (debt) when actual usage exceeds the estimate; admission
    needs a positive level and enough room for the estimate when ``need`` is given."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._buckets: dict[str, _Bucket] = {}

    def _refill(self, key: str, rate: float) -> _Bucket:
        now = self.clock()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = _Bucket(rate, now)
        bucket.level = min(rate, bucket.level + (now - bucket.stamp) * rate / 60.0)
        bucket.stamp = now
        return bucket

    def wait_for(self, key: str, rate: float, need: float) -> float:
        """Seconds before ``need`` units fit (0 = now). ``need`` above capacity is capped."""
        if rate <= 0:
            return 0.0
        bucket = self._refill(key, rate)
        need = min(need, rate)
        if bucket.level >= need:
            return 0.0
        return (need - bucket.level) * 60.0 / rate

    def take(self, key: str, rate: float, amount: float) -> None:
        if rate <= 0:
            return
        self._refill(key, rate).level -= amount

    def level(self, key: str, rate: float) -> float:
        return self._refill(key, rate).level if rate > 0 else math.inf


@dataclass
class Subject:
    """Who a request is charged to."""

    token: str
    user: str | None = None
    groups: tuple[str, ...] = ()

    def rules(self, cfg: LimitsSettings) -> list[tuple[str, LimitRule]]:
        rules = [(f"token:{self.token}", cfg.tokens.get(self.token, cfg.per_token))]
        if self.user:
            rules.append((f"user:{self.user}", cfg.users.get(self.user, cfg.per_user)))
            rules += [(f"group:{g}", cfg.groups[g]) for g in self.groups if g in cfg.groups]
        return rules


@dataclass
class Ticket:
    subject: Subject
    model: str | None
    charged: float
    keys: list[tuple[str, LimitRule]] = field(default_factory=list)
    concurrency_keys: list[str] = field(default_factory=list)
    model_slot: bool = False


class _ModelGate:
    def __init__(self) -> None:
        self.active = 0
        self.waiting = 0
        self.cond = asyncio.Condition()


class LimitsEngine:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.requests = Buckets(clock)
        self.tokens = Buckets(clock)
        self.active: dict[str, int] = {}
        self.gates: dict[str, _ModelGate] = {}
        self._pending: set[asyncio.Task[None]] = set()

    # -- admission --------------------------------------------------------------------------
    def check(
        self, cfg: LimitsSettings, subject: Subject, input_tokens: int, output_tokens: int | None
    ) -> list[tuple[str, LimitRule]]:
        """Synchronous checks (no waiting); raises :class:`LimitExceeded`."""
        if cfg.max_input_tokens and input_tokens > cfg.max_input_tokens:
            raise LimitExceeded(
                400,
                f"request too large: about {input_tokens} input tokens, the limit is "
                f"{cfg.max_input_tokens}",
            )
        rules = subject.rules(cfg)
        estimate = input_tokens + (output_tokens or 0)
        waits: list[tuple[float, str]] = []
        for key, rule in rules:
            what = key.split(":", 1)[0]
            if rule.max_concurrent and self.active.get(key, 0) >= rule.max_concurrent:
                raise LimitExceeded(
                    429, f"too many concurrent requests for this {what}", retry_after=1
                )
            wait = self.requests.wait_for(key, rule.requests_per_minute, 1)
            if wait > 0:
                waits.append((wait, f"request rate limit exceeded for this {what}"))
            if rule.tokens_per_minute:
                level = self.tokens.level(key, rule.tokens_per_minute)
                need = min(estimate, rule.tokens_per_minute)
                if level < need:
                    deficit = need - level
                    waits.append(
                        (
                            deficit * 60.0 / rule.tokens_per_minute,
                            f"token rate limit exceeded for this {what}",
                        )
                    )
        if waits:
            wait, message = max(waits)
            raise LimitExceeded(429, message, retry_after=wait)
        return rules

    async def admit(
        self,
        cfg: LimitsSettings,
        subject: Subject,
        *,
        model: str | None,
        input_tokens: int,
        output_tokens: int | None,
    ) -> Ticket:
        rules = self.check(cfg, subject, input_tokens, output_tokens)
        ticket = Ticket(subject, model, float(input_tokens), rules)
        queue = cfg.models.get(model or "") if model else None
        if queue is not None and queue.max_concurrent:
            await self._acquire_model(model or "", queue)
            ticket.model_slot = True
        for key, rule in rules:
            self.requests.take(key, rule.requests_per_minute, 1)
            self.tokens.take(key, rule.tokens_per_minute, input_tokens)
            self.active[key] = self.active.get(key, 0) + 1
            ticket.concurrency_keys.append(key)
        return ticket

    async def _acquire_model(self, model: str, queue: ModelQueue) -> None:
        gate = self.gates.setdefault(model, _ModelGate())
        async with gate.cond:
            if gate.active < queue.max_concurrent:
                gate.active += 1
                return
            if gate.waiting >= queue.queue_length:
                raise LimitExceeded(
                    429, f"model '{model}' is busy and its queue is full", retry_after=2
                )
            gate.waiting += 1
            try:
                await asyncio.wait_for(
                    gate.cond.wait_for(lambda: gate.active < queue.max_concurrent),
                    timeout=queue.queue_timeout_seconds,
                )
            except TimeoutError:
                raise LimitExceeded(
                    429, f"model '{model}' stayed busy: queue timeout", retry_after=5
                ) from None
            finally:
                gate.waiting -= 1
            gate.active += 1

    # -- completion ---------------------------------------------------------------------------
    def finish(self, ticket: Ticket, used_tokens: int | None) -> None:
        """Release concurrency and correct the token buckets with the actual usage."""
        if used_tokens is not None:
            delta = used_tokens - ticket.charged
            for key, rule in ticket.keys:
                self.tokens.take(key, rule.tokens_per_minute, delta)
        for key in ticket.concurrency_keys:
            current = self.active.get(key, 0) - 1
            if current <= 0:
                self.active.pop(key, None)
            else:
                self.active[key] = current
        ticket.concurrency_keys.clear()
        if ticket.model_slot and ticket.model is not None:
            ticket.model_slot = False
            gate = self.gates.get(ticket.model)
            if gate is not None:
                gate.active = max(0, gate.active - 1)
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:  # pragma: no cover - always called from the event loop
                    return
                self._pending.add(task := loop.create_task(_notify(gate)))
                task.add_done_callback(self._pending.discard)

    def snapshot(self) -> dict[str, object]:
        return {
            "active": dict(self.active),
            "models": {
                m: {"active": g.active, "waiting": g.waiting} for m, g in self.gates.items()
            },
        }


async def _notify(gate: _ModelGate) -> None:
    async with gate.cond:
        gate.cond.notify_all()


def estimate_tokens(body: bytes | None) -> int:
    return math.ceil(len(body or b"") / BYTES_PER_TOKEN)


__all__ = [
    "Buckets",
    "LimitExceeded",
    "LimitRule",
    "LimitsEngine",
    "LimitsSettings",
    "ModelQueue",
    "Subject",
    "Ticket",
    "estimate_tokens",
]
