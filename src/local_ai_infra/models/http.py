"""HTTP access to model sources: timeouts, retries with backoff, token handling.

* User-Agent is ``local-ai-infra/<version>``: no host name, user name or other personal data.
* Retries on HTTP 429 and 5xx and on transport errors, with exponential backoff that honors
  ``Retry-After`` (capped).
* The Hugging Face token (``HF_TOKEN`` or ``/etc/local-ai/tokens/hf_token``) is only sent to
  the configured HF endpoint; httpx drops ``Authorization`` on cross-origin redirects (CDN).
  The token is never logged: requests are logged by method and URL only.
* Tests inject an ``httpx.MockTransport`` through :data:`TRANSPORT_FACTORY`.
"""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

import httpx

from local_ai_infra import __version__
from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import NetworkError

USER_AGENT = f"local-ai-infra/{__version__}"
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
DOWNLOAD_TIMEOUT = httpx.Timeout(60.0, connect=15.0)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 30.0

TransportFactory = Callable[[], httpx.BaseTransport | None]


def _default_transport() -> httpx.BaseTransport | None:
    return None


TRANSPORT_FACTORY: list[TransportFactory] = [_default_transport]
"""Indirection used by tests: ``TRANSPORT_FACTORY[0] = lambda: httpx.MockTransport(...)``."""


def load_hf_token(
    etc: Path, environ: Mapping[str, str], console: Console | None = None
) -> str | None:
    """Return the HF token from ``HF_TOKEN`` or ``<etc>/tokens/hf_token`` (never printed)."""
    token = environ.get("HF_TOKEN", "").strip()
    if token:
        return token
    path = etc / "tokens" / "hf_token"
    try:
        mode = path.stat().st_mode
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except PermissionError:
        if console is not None:
            console.warn(f"cannot read {path} (permission denied): continuing anonymously")
        return None
    if console is not None and mode & (stat.S_IRWXG | stat.S_IRWXO) & ~stat.S_IRGRP:
        console.warn(f"{path} is readable by other users: chmod 0600 (or 0640) recommended")
    return text or None


class HttpClient:
    """Small wrapper over :class:`httpx.Client` with retries and safe logging."""

    def __init__(
        self,
        console: Console,
        *,
        token: str | None = None,
        token_host: str | None = None,
        retries: int = 4,
        backoff: float = 1.0,
        sleep: Callable[[float], None] | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    ) -> None:
        self.console = console
        self._token = token
        self._token_host = token_host
        self.retries = retries
        self.backoff = backoff
        self._sleep = sleep or time.sleep
        if transport is None:
            transport = TRANSPORT_FACTORY[0]()
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def has_token(self) -> bool:
        return self._token is not None

    def _headers(self, url: str, extra: Mapping[str, str] | None) -> dict[str, str]:
        headers = dict(extra or {})
        if self._token and self._token_host and httpx.URL(url).host == self._token_host:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None:
            value = response.headers.get("Retry-After", "")
            if value.isdigit():
                return min(float(value), MAX_RETRY_AFTER)
        return float(self.backoff * (2**attempt))

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | list[str]] | None = None,
        headers: Mapping[str, str] | None = None,
        json_body: object = None,
    ) -> httpx.Response:
        """Send a request, retrying 429/5xx/transport errors; raise NetworkError at the end."""
        last_error = ""
        for attempt in range(self.retries + 1):
            response: httpx.Response | None = None
            try:
                self.console.debug(f"http {method} {url}")
                response = self._client.request(
                    method,
                    url,
                    params=params,
                    headers=self._headers(url, headers),
                    json=json_body,
                )
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code not in RETRY_STATUSES:
                    return response
                last_error = f"HTTP {response.status_code}"
            if attempt < self.retries:
                delay = self._delay(attempt, response)
                self.console.verbose(f"{method} {url}: {last_error}, retrying in {delay:.0f}s")
                self._sleep(delay)
        raise NetworkError(
            f"{method} {url} failed after {self.retries + 1} attempt(s): {last_error}",
            hint="check network access and proxy settings (HTTPS_PROXY), then retry",
        )

    def get_json(
        self,
        url: str,
        *,
        params: Mapping[str, str | list[str]] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        response = self.request("GET", url, params=params, headers=headers)
        raise_for_status(response)
        try:
            return response.json()
        except ValueError as exc:
            raise NetworkError(f"GET {url}: response is not valid JSON") from exc

    @contextmanager
    def stream(
        self, url: str, headers: Mapping[str, str] | None = None
    ) -> Iterator[httpx.Response]:
        """Stream a GET (downloads). Retries are handled by the caller (resume with Range)."""
        try:
            with self._client.stream(
                "GET", url, headers=self._headers(url, headers), timeout=DOWNLOAD_TIMEOUT
            ) as response:
                yield response
        except httpx.TransportError as exc:
            raise NetworkError(
                f"download of {url} interrupted: {type(exc).__name__}",
                hint="re-run the same command: the download resumes from the .part file",
            ) from exc


def raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    url = str(response.request.url)
    if status in (401, 403):
        raise NetworkError(
            f"access denied ({status}) for {url}",
            hint="gated repository: accept the terms on the Hugging Face website, then set "
            "HF_TOKEN or write the token to /etc/local-ai/tokens/hf_token (mode 0600)",
        )
    if status == 404:
        raise NetworkError(
            f"not found (404): {url}",
            hint="check the repository id / revision (organizations get renamed)",
        )
    raise NetworkError(f"HTTP {status} for {url}")


def env() -> Mapping[str, str]:
    """Process environment (isolated here so services stay testable)."""
    return os.environ
