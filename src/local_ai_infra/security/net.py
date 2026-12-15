"""HTTP access to vulnerability feeds: cache with TTL, offline mode, throttling, retries.

* Every response is cached under ``/var/cache/local-ai/security/<source>/`` (mode 0640) with
  the time it was fetched, so offline scans can reuse it and the report can show its age.
* ``offline=True`` never touches the network: cached data is used whatever its age, and the
  report labels it with that age. A feed absent from the cache is reported as unavailable.
* Each source has a minimum interval between requests (NVD publishes strict rate limits) and
  429/5xx/transport errors are retried with exponential backoff honoring ``Retry-After``.
* API keys and tokens are passed as headers and never logged or cached (only URLs are).
* Tests inject ``httpx.MockTransport`` through :data:`TRANSPORT_FACTORY`.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from local_ai_infra import __version__
from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import NetworkError
from local_ai_infra.core.transaction import atomic_write

# No free text after the version: the CISA CDN (Akamai) rejects such UAs with 403 (2026-12-15).
USER_AGENT = f"local-ai-infra/{__version__}"
TIMEOUT = httpx.Timeout(60.0, connect=15.0)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 60.0
MAX_DOWNLOAD = 512 * 1024 * 1024

TransportFactory = Callable[[], httpx.BaseTransport | None]


def _no_transport() -> httpx.BaseTransport | None:
    return None


TRANSPORT_FACTORY: list[TransportFactory] = [_no_transport]
"""Tests: ``TRANSPORT_FACTORY[0] = lambda: httpx.MockTransport(handler)``."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class FeedUnavailable(NetworkError):
    """A feed could not be fetched and has no cached copy."""


@dataclass
class Fetched:
    data: Any
    fetched_at: str
    from_cache: bool
    stale: bool = False


@dataclass
class SourceState:
    """Freshness of one source, reported in the ``sources`` section of a scan."""

    name: str
    url: str = ""
    fetched_at: str | None = None
    from_cache: bool = False
    stale: bool = False
    requests: int = 0
    errors: list[str] = field(default_factory=list)
    status: str = "unused"
    note: str = ""

    def age_seconds(self, now: datetime | None = None) -> int | None:
        if not self.fetched_at:
            return None
        return int(((now or utc_now()) - parse_iso(self.fetched_at)).total_seconds())

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "url": self.url,
            "fetched_at": self.fetched_at,
            "age_seconds": self.age_seconds(),
            "from_cache": self.from_cache,
            "stale": self.stale,
            "requests": self.requests,
            "errors": self.errors[:5],
            "status": self.status,
            "note": self.note,
        }


class FeedClient:
    """Cached, throttled HTTP client shared by every source of a scan."""

    def __init__(
        self,
        console: Console,
        cache_dir: Path,
        *,
        offline: bool = False,
        retries: int = 3,
        backoff: float = 2.0,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.console = console
        self.cache_dir = cache_dir
        self.offline = offline
        self.retries = retries
        self.backoff = backoff
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._last: dict[str, float] = {}
        self.states: dict[str, SourceState] = {}
        self._client: httpx.Client | None = None
        self._transport = transport

    # -- lifecycle ------------------------------------------------------------------------
    def _http(self) -> httpx.Client:
        if self._client is None:
            transport = self._transport or TRANSPORT_FACTORY[0]()
            self._client = httpx.Client(
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT,
                follow_redirects=True,
                transport=transport,
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> FeedClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def state(self, source: str) -> SourceState:
        return self.states.setdefault(source, SourceState(source))

    # -- cache ------------------------------------------------------------------------------
    def _cache_path(self, source: str, key: str, suffix: str = ".json") -> Path:
        digest = hashlib.sha256(key.encode()).hexdigest()[:40]
        return self.cache_dir / source / f"{digest}{suffix}"

    def _read_cache(self, path: Path) -> tuple[Any, str] | None:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            self.console.verbose(f"ignoring unreadable cache {path}: {exc}")
            return None
        if not isinstance(doc, dict) or "fetched_at" not in doc:
            return None
        return doc.get("data"), str(doc["fetched_at"])

    def _write_cache(self, path: Path, url: str, data: Any, fetched_at: str) -> None:
        payload = {"url": url, "fetched_at": fetched_at, "data": data}
        try:
            atomic_write(path, json.dumps(payload, separators=(",", ":")).encode(), 0o640)
        except OSError as exc:
            self.console.verbose(f"cannot write cache {path}: {exc}")

    @staticmethod
    def _fresh(fetched_at: str, ttl: float) -> bool:
        return (utc_now() - parse_iso(fetched_at)).total_seconds() < ttl

    # -- network ----------------------------------------------------------------------------
    def _throttle(self, source: str, interval: float) -> None:
        if interval <= 0:
            return
        last = self._last.get(source)
        if last is not None:
            wait = interval - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last[source] = self._clock()

    def _send(
        self,
        source: str,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None,
        headers: Mapping[str, str] | None,
        json_body: object,
        data: Mapping[str, str | list[str]] | None,
        interval: float,
    ) -> httpx.Response:
        state = self.state(source)
        last_error = ""
        for attempt in range(self.retries + 1):
            self._throttle(source, interval)
            state.requests += 1
            response: httpx.Response | None = None
            try:
                self.console.debug(f"http {method} {url}")
                response = self._http().request(
                    method,
                    url,
                    params=params,
                    headers=dict(headers or {}),
                    json=json_body,
                    data=data,
                )
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code not in RETRY_STATUSES:
                    return response
                last_error = f"HTTP {response.status_code}"
            if attempt < self.retries:
                delay = self.backoff * (2**attempt)
                if response is not None:
                    value = response.headers.get("Retry-After", "")
                    if value.isdigit():
                        delay = min(float(value), MAX_RETRY_AFTER)
                self.console.verbose(f"{source}: {last_error}, retrying in {delay:.0f}s")
                self._sleep(delay)
        state.errors.append(last_error)
        raise NetworkError(
            f"{source}: {method} {url} failed after {self.retries + 1} attempt(s): {last_error}",
            hint="check network access / HTTPS_PROXY, or re-run with --offline to use the cache",
        )

    def fetch_json(
        self,
        source: str,
        url: str,
        *,
        method: str = "GET",
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        json_body: object = None,
        data: Mapping[str, str | list[str]] | None = None,
        ttl: float = 86400.0,
        interval: float = 0.0,
        cache_key: str | None = None,
        not_found_ok: bool = False,
    ) -> Fetched:
        """GET/POST JSON through the cache. 404 yields ``data=None`` when ``not_found_ok``."""
        key = cache_key or json.dumps([method, url, params, json_body, data], sort_keys=True)
        path = self._cache_path(source, key)
        state = self.state(source)
        state.url = state.url or url
        cached = self._read_cache(path)
        if cached is not None and (self.offline or self._fresh(cached[1], ttl)):
            stale = not self._fresh(cached[1], ttl)
            self._note(state, cached[1], from_cache=True, stale=stale)
            return Fetched(cached[0], cached[1], True, stale)
        if self.offline:
            state.status = "unavailable"
            raise FeedUnavailable(
                f"{source}: offline mode and no cached copy of {url}",
                hint="run one online scan first to populate /var/cache/local-ai/security",
            )
        try:
            response = self._send(
                source,
                method,
                url,
                params=params,
                headers=headers,
                json_body=json_body,
                data=data,
                interval=interval,
            )
        except NetworkError:
            if cached is not None:
                self.console.warn(f"{source}: network error, using cached copy of {cached[1]}")
                self._note(state, cached[1], from_cache=True, stale=True)
                return Fetched(cached[0], cached[1], True, True)
            state.status = "error"
            raise
        now = iso(utc_now())
        if response.status_code == 404 and not_found_ok:
            self._write_cache(path, url, None, now)
            self._note(state, now, from_cache=False, stale=False)
            return Fetched(None, now, False)
        if response.status_code >= 400:
            state.errors.append(f"HTTP {response.status_code}")
            state.status = "error"
            detail = response.text[:200].replace("\n", " ")
            raise NetworkError(f"{source}: HTTP {response.status_code} for {url}: {detail}")
        try:
            payload = response.json()
        except ValueError as exc:
            state.status = "error"
            raise NetworkError(f"{source}: {url} did not return JSON") from exc
        self._write_cache(path, url, payload, now)
        self._note(state, now, from_cache=False, stale=False)
        return Fetched(payload, now, False)

    def download(
        self,
        source: str,
        url: str,
        *,
        ttl: float = 86400.0,
        limit: int = MAX_DOWNLOAD,
        suffix: str = ".bin",
    ) -> tuple[Path, str, bool]:
        """Download a (large) file into the cache; return (path, fetched_at, stale)."""
        path = self._cache_path(source, url, suffix)
        meta = path.with_name(path.name + ".meta.json")
        state = self.state(source)
        state.url = url
        cached = self._read_cache(meta) if path.exists() else None
        if cached is not None and (self.offline or self._fresh(cached[1], ttl)):
            stale = not self._fresh(cached[1], ttl)
            self._note(state, cached[1], from_cache=True, stale=stale)
            return path, cached[1], stale
        if self.offline:
            state.status = "unavailable"
            raise FeedUnavailable(f"{source}: offline mode and no cached copy of {url}")
        tmp = path.with_name(path.name + ".part")
        path.parent.mkdir(parents=True, exist_ok=True)
        state.requests += 1
        try:
            self.console.debug(f"http GET {url}")
            self._stream_to(source, url, tmp, limit)
            tmp.chmod(0o640)
            tmp.replace(path)
        except (httpx.HTTPError, NetworkError, OSError) as exc:
            tmp.unlink(missing_ok=True)
            message = exc.message if isinstance(exc, NetworkError) else f"{type(exc).__name__}"
            state.errors.append(message)
            if cached is not None:
                self.console.warn(f"{source}: download failed, using cached copy of {cached[1]}")
                self._note(state, cached[1], from_cache=True, stale=True)
                return path, cached[1], True
            state.status = "error"
            raise NetworkError(f"{source}: download of {url} failed: {message}") from exc
        now = iso(utc_now())
        self._write_cache(meta, url, {"size": path.stat().st_size}, now)
        self._note(state, now, from_cache=False, stale=False)
        return path, now, False

    def _stream_to(self, source: str, url: str, target: Path, limit: int) -> None:
        with self._http().stream("GET", url) as response:
            if response.status_code >= 400:
                raise NetworkError(f"{source}: HTTP {response.status_code} for {url}")
            size = 0
            with target.open("wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    size += len(chunk)
                    if size > limit:
                        raise NetworkError(f"{source}: {url} exceeds {limit} bytes")
                    handle.write(chunk)

    @staticmethod
    def _note(state: SourceState, fetched_at: str, *, from_cache: bool, stale: bool) -> None:
        # Report the OLDEST data used from this source: that is what bounds freshness.
        if state.fetched_at is None or parse_iso(fetched_at) < parse_iso(state.fetched_at):
            state.fetched_at = fetched_at
        state.from_cache = state.from_cache or from_cache
        state.stale = state.stale or stale
        state.status = "ok"


def read_secret(path: Path, console: Console) -> str | None:
    """Read an API key/token file (expected mode 0600); never log its content."""
    try:
        mode = path.stat().st_mode
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except PermissionError:
        console.warn(f"cannot read {path} (permission denied): continuing without it")
        return None
    if mode & 0o077:
        console.warn(f"{path} is accessible by group/other users: chmod 0600 recommended")
    return text or None
