"""Per-token policy: token-bucket rate limit and concurrent stream cap.

Both live in the single event loop of the process (no locks needed); limits are per client
token id, so one noisy client cannot starve the others.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    stamp: float


class RateLimiter:
    """``rate_per_minute`` refill, ``burst`` capacity. ``rate_per_minute <= 0`` disables."""

    def __init__(
        self, rate_per_minute: float, burst: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.rate = rate_per_minute / 60.0
        self.burst = float(burst)
        self.clock = clock
        self._buckets: dict[str, _Bucket] = {}

    def acquire(self, key: str) -> float:
        """0 when allowed, else the seconds to wait before retrying."""
        if self.rate <= 0:
            return 0.0
        now = self.clock()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = _Bucket(self.burst, now)
        bucket.tokens = min(self.burst, bucket.tokens + (now - bucket.stamp) * self.rate)
        bucket.stamp = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return 0.0
        return (1.0 - bucket.tokens) / self.rate


def retry_after(seconds: float) -> str:
    return str(max(1, math.ceil(seconds)))


class StreamLimiter:
    """At most ``limit`` simultaneous streams per key (``limit <= 0`` disables)."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._active: dict[str, int] = {}

    def try_acquire(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        current = self._active.get(key, 0)
        if current >= self.limit:
            return False
        self._active[key] = current + 1
        return True

    def release(self, key: str) -> None:
        if self.limit <= 0:
            return
        current = self._active.get(key, 0) - 1
        if current <= 0:
            self._active.pop(key, None)
        else:
            self._active[key] = current

    def active(self, key: str) -> int:
        return self._active.get(key, 0)
