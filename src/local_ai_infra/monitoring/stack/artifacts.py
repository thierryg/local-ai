"""Verified downloads and safe archive extraction for release-archive components.

* Downloads stream to ``/var/cache/local-ai/downloads`` and are hashed while written; a
  SHA-256 mismatch deletes the file and raises :class:`IntegrityError`.
* A component without a pinned checksum is refused unless the operator passed
  ``--allow-unverified-download`` (the computed digest is then recorded and warned about).
* Extraction goes to a staging directory next to the destination, then one atomic rename.
  Tar members go through the ``data`` filter (no absolute paths, no ``..``, no device files,
  no setuid bits); zip members are checked for traversal.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
import tarfile
import uuid
import zipfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

import httpx

from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import IntegrityError, NetworkError

MARKER = ".local-ai-install.json"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def download_verified(
    client: httpx.Client,
    url: str,
    dest: Path,
    expected_sha256: str | None,
    console: Console,
) -> str:
    """Download ``url`` to ``dest`` (reusing a verified cached copy); return its SHA-256."""
    if dest.exists() and expected_sha256 and file_sha256(dest) == expected_sha256:
        console.verbose(f"cached and verified: {dest}")
        return expected_sha256
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.part")
    digest = hashlib.sha256()
    console.step(f"downloading {url}")
    try:
        with client.stream("GET", url, follow_redirects=True) as response:
            _require_ok(response, url)
            with tmp.open("wb") as handle:
                for block in response.iter_bytes():
                    digest.update(block)
                    handle.write(block)
    except httpx.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise NetworkError(f"download failed: {url}: {exc}") from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    actual = digest.hexdigest()
    if expected_sha256 and actual != expected_sha256:
        tmp.unlink(missing_ok=True)
        raise IntegrityError(
            f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}",
            hint="the release artifact changed or the download was tampered with; do not "
            "bypass this check",
        )
    os.replace(tmp, dest)
    return actual


def _require_ok(response: httpx.Response, url: str) -> None:
    if response.status_code != 200:
        raise NetworkError(
            f"download failed: HTTP {response.status_code} for {url}",
            hint="check network access to the release host, or a proxy (HTTPS_PROXY)",
        )


def _apply_renames(archive: Path, staging: Path, rename: Mapping[str, str]) -> None:
    for old, new in rename.items():
        source = staging / old
        if not source.exists():
            raise IntegrityError(f"{archive.name}: expected member {old!r} not found")
        os.replace(source, staging / new)


def _strip(name: str, count: int) -> str | None:
    parts = PurePosixPath(name).parts[count:]
    return "/".join(parts) if parts else None


def _safe_relative(name: str) -> bool:
    path = PurePosixPath(name)
    return not path.is_absolute() and ".." not in path.parts


def extract_archive(
    archive: Path,
    dest: Path,
    *,
    strip: int = 0,
    rename: Mapping[str, str] | None = None,
    executable: str | None = None,
) -> None:
    """Extract ``archive`` (.tar.gz or .zip) into the NEW directory ``dest``.

    ``executable``: relative path of the component's binary, made 0755 whatever the archive
    records (Alloy's release zip carries no Unix modes: the binary came out 0644 and the
    unit failed with 203/EXEC)."""
    staging = dest.parent / f".{dest.name}.partial-{uuid.uuid4().hex[:8]}"
    staging.mkdir(parents=True, mode=0o755)
    try:
        if archive.name.endswith(".zip"):
            _extract_zip(archive, staging, strip)
        else:
            _extract_tar(archive, staging, strip)
        _apply_renames(archive, staging, rename or {})
        if executable:
            make_executable(staging / executable)
        os.replace(staging, dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def make_executable(path: Path) -> bool:
    """0755 on a regular file (no setuid/setgid, no group/other write). True if changed."""
    if not path.is_file() or path.is_symlink():
        return False
    mode = path.stat().st_mode & 0o7777
    if mode == 0o755:
        return False
    os.chmod(path, 0o755)  # noqa: S103 - binaries must be executable by the service accounts
    return True


def _extract_tar(archive: Path, staging: Path, strip: int) -> None:
    with tarfile.open(archive, "r:*") as tar:
        members = []
        for member in tar.getmembers():
            name = _strip(member.name, strip)
            if name is None:
                continue
            if not _safe_relative(name):
                raise IntegrityError(f"{archive.name}: unsafe member path {member.name!r}")
            member.name = name
            members.append(member)
        tar.extractall(staging, members=members, filter="data")


def _extract_zip(archive: Path, staging: Path, strip: int) -> None:
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            name = _strip(info.filename, strip)
            if name is None or info.is_dir():
                continue
            if not _safe_relative(name):
                raise IntegrityError(f"{archive.name}: unsafe member path {info.filename!r}")
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            mode = (info.external_attr >> 16) & 0o777
            mode = (mode or 0o644) & ~(stat.S_IWGRP | stat.S_IWOTH)
            os.chmod(target, mode | (0o755 if mode & stat.S_IXUSR else 0))


def read_marker(directory: Path) -> dict[str, str] | None:
    with contextlib.suppress(FileNotFoundError, json.JSONDecodeError):
        data = json.loads((directory / MARKER).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    return None


def write_marker(directory: Path, data: Mapping[str, str]) -> None:
    (directory / MARKER).write_text(json.dumps(dict(data), indent=2) + "\n", encoding="utf-8")


def point_symlink(link: Path, target: str) -> str | None:
    """Atomically point ``link`` at ``target``; return the previous target (or None)."""
    previous = os.readlink(link) if link.is_symlink() else None
    if previous == target:
        return previous
    tmp = link.with_name(f".{link.name}.{uuid.uuid4().hex[:8]}")
    os.symlink(target, tmp)
    os.replace(tmp, link)
    return previous
