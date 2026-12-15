"""Resumable, verified downloads (docs/research/ai-security.md §7.3).

* Data is streamed into ``<file>.part``. When a ``.part`` exists, the download resumes with
  ``Range: bytes=<offset>-``; a server answering ``200`` instead of ``206`` restarts it.
* The SHA-256 is computed while streaming (the existing ``.part`` prefix is hashed first) and
  compared with ``lfs.oid``; small non-LFS files are checked against the git blob SHA-1.
  A mismatch deletes the ``.part`` and raises :class:`IntegrityError` (exit 10).
* The first bytes are sniffed: a pickle / zip / 7z payload is refused unless the caller
  passes ``allow_dangerous`` (an explicit ``repo@sha`` exception).
* Interruption (SIGINT) leaves only the ``.part`` file, so re-running resumes.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path

from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import IntegrityError, NetworkError
from local_ai_infra.models.http import HttpClient, raise_for_status
from local_ai_infra.models.policy import DANGEROUS_FORMATS, SNIFF_BYTES, sniff_format
from local_ai_infra.models.schema import RepoFile

CHUNK = 1 << 20
_CONTENT_RANGE = re.compile(r"^bytes (\d+)-(\d+)/(\d+|\*)$")


class _Hashers:
    def __init__(self, expected: RepoFile) -> None:
        self.sha256 = hashlib.sha256()
        self.blob = hashlib.sha1(f"blob {expected.size}\0".encode(), usedforsecurity=False)

    def update(self, data: bytes) -> None:
        self.sha256.update(data)
        self.blob.update(data)


class Downloader:
    def __init__(self, console: Console, client: HttpClient, *, attempts: int = 3) -> None:
        self.console = console
        self.client = client
        self.attempts = attempts

    def fetch(
        self,
        url: str,
        part: Path,
        expected: RepoFile,
        *,
        allow_dangerous: bool = False,
        on_bytes: Callable[[int], None] | None = None,
    ) -> str:
        """Download ``url`` into ``part`` and return the verified SHA-256 (hex)."""
        last: NetworkError | None = None
        for attempt in range(self.attempts):
            try:
                return self._fetch_once(url, part, expected, allow_dangerous, on_bytes)
            except NetworkError as exc:
                last = exc
                self.console.warn(
                    f"download of {expected.path} interrupted (attempt {attempt + 1}/"
                    f"{self.attempts}): resuming"
                )
        raise last or NetworkError(f"download of {expected.path} failed")

    def _fetch_once(
        self,
        url: str,
        part: Path,
        expected: RepoFile,
        allow_dangerous: bool,
        on_bytes: Callable[[int], None] | None,
    ) -> str:
        part.parent.mkdir(parents=True, exist_ok=True)
        offset = part.stat().st_size if part.exists() else 0
        if offset > expected.size:
            part.unlink()
            offset = 0
        hashers = _Hashers(expected)
        head = b""
        if offset:
            with part.open("rb") as handle:
                head = handle.read(SNIFF_BYTES)
                handle.seek(0)
                while block := handle.read(CHUNK):
                    hashers.update(block)
            self._check_head(head, part, expected, allow_dangerous)
            if on_bytes:
                on_bytes(offset)
        if offset < expected.size:
            headers = {"Range": f"bytes={offset}-"} if offset else {}
            with self.client.stream(url, headers=headers) as response:
                if response.status_code == 200 and offset:
                    self.console.verbose(f"{expected.path}: server ignored Range, restarting")
                    offset, hashers, head = 0, _Hashers(expected), b""
                elif response.status_code == 206:
                    self._check_range(response.headers.get("Content-Range", ""), offset)
                else:
                    raise_for_status(response)
                mode = "ab" if offset else "wb"
                with part.open(mode) as out:
                    try:
                        for block in response.iter_bytes(CHUNK):
                            if len(head) < SNIFF_BYTES:
                                head += block[: SNIFF_BYTES - len(head)]
                                if len(head) >= SNIFF_BYTES or len(head) >= expected.size:
                                    self._check_head(head, part, expected, allow_dangerous, out)
                            out.write(block)
                            hashers.update(block)
                            if on_bytes:
                                on_bytes(len(block))
                    except IntegrityError:
                        raise
                    except OSError as exc:  # transport errors are converted by the client
                        raise NetworkError(f"write to {part} failed: {exc}") from exc
                    out.flush()
                    os.fsync(out.fileno())
            if head:
                self._check_head(head, part, expected, allow_dangerous)
        return self._verify(part, expected, hashers)

    def _check_range(self, header: str, offset: int) -> None:
        match = _CONTENT_RANGE.match(header.strip())
        if match is None or int(match.group(1)) != offset:
            raise NetworkError(f"unexpected Content-Range {header!r} for resume at {offset}")

    def _check_head(
        self,
        head: bytes,
        part: Path,
        expected: RepoFile,
        allow_dangerous: bool,
        handle: object = None,
    ) -> None:
        fmt = sniff_format(head)
        if fmt in DANGEROUS_FORMATS and not allow_dangerous:
            if handle is not None:
                with contextlib.suppress(OSError):
                    handle.close()  # type: ignore[attr-defined]
            part.unlink(missing_ok=True)
            raise IntegrityError(
                f"refused {expected.path}: content is a {fmt} payload (code execution risk)",
                hint="pickle-bearing files are refused by policy; an exception needs "
                "security.allow_pickle: ['<repo>@<sha>'] (see docs/models/catalog.md)",
            )

    def _verify(self, part: Path, expected: RepoFile, hashers: _Hashers) -> str:
        size = part.stat().st_size
        digest = hashers.sha256.hexdigest()
        problem = None
        if size != expected.size:
            problem = f"size {size} != expected {expected.size}"
        elif expected.sha256 is not None and digest != expected.sha256:
            problem = f"sha256 {digest} != expected {expected.sha256}"
        elif (
            expected.sha256 is None
            and expected.blob_oid
            and hashers.blob.hexdigest() != expected.blob_oid
        ):
            problem = f"git blob sha1 {hashers.blob.hexdigest()} != expected {expected.blob_oid}"
        if problem:
            part.unlink(missing_ok=True)
            raise IntegrityError(
                f"integrity check failed for {expected.path}: {problem} (file deleted)",
                hint="retry; if it persists the source or a proxy serves altered content",
            )
        return digest


def git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
