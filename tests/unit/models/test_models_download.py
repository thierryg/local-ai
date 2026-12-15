"""Resumable verified downloads: Range resume, checksum mismatch, magic-byte refusal."""

from __future__ import annotations

import hashlib
import pickle
from pathlib import Path

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import IntegrityError, NetworkError
from local_ai_infra.models.download import Downloader, git_blob_sha1
from local_ai_infra.models.schema import RepoFile
from tests.unit.models.conftest import HF, FakeServer, safetensors_bytes, serve_bytes

URL = "https://huggingface.co/o/r/resolve/" + "a" * 40 + "/model.safetensors"
PATH = "/o/r/resolve/" + "a" * 40 + "/model.safetensors"


def expected(content: bytes, path: str = "model.safetensors") -> RepoFile:
    return RepoFile(path=path, size=len(content), sha256=hashlib.sha256(content).hexdigest())


def test_fresh_download_verifies_sha256(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = safetensors_bytes(b"\x01" * 4096)
    server.add(HF, PATH, serve_bytes(content))
    seen: list[int] = []
    part = tmp_path / "x" / "model.safetensors.part"
    digest = Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
        URL, part, expected(content), on_bytes=seen.append
    )
    assert digest == hashlib.sha256(content).hexdigest()
    assert part.read_bytes() == content
    assert sum(seen) == len(content)
    assert "Range" not in server.requests[0].headers


def test_resume_uses_range_and_hashes_prefix(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = safetensors_bytes(b"\x02" * 10_000)
    server.add(HF, PATH, serve_bytes(content))
    part = tmp_path / "model.safetensors.part"
    part.write_bytes(content[:3000])  # left by an interrupted run
    digest = Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
        URL, part, expected(content)
    )
    assert digest == hashlib.sha256(content).hexdigest()
    assert server.requests[0].headers["Range"] == "bytes=3000-"
    assert part.read_bytes() == content


def test_server_ignoring_range_restarts(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = safetensors_bytes(b"\x03" * 2048)
    server.add(HF, PATH, serve_bytes(content, honor_range=False))
    part = tmp_path / "model.safetensors.part"
    part.write_bytes(content[:100])
    Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(URL, part, expected(content))
    assert part.read_bytes() == content


def test_complete_part_needs_no_request(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = safetensors_bytes()
    part = tmp_path / "model.safetensors.part"
    part.write_bytes(content)
    Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(URL, part, expected(content))
    assert server.requests == []


def test_checksum_mismatch_deletes_part(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = safetensors_bytes(b"\x04" * 512)
    tampered = content[:-1] + b"\xff"
    server.add(HF, PATH, serve_bytes(tampered))
    part = tmp_path / "model.safetensors.part"
    with pytest.raises(IntegrityError, match="sha256") as info:
        Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
            URL, part, expected(content)
        )
    assert info.value.exit_code == 10
    assert not part.exists()


def test_size_mismatch_deletes_part(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = safetensors_bytes(b"\x05" * 512)
    server.add(HF, PATH, serve_bytes(content[:-10]))
    part = tmp_path / "model.safetensors.part"
    with pytest.raises(IntegrityError, match="size"):
        Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
            URL, part, expected(content)
        )
    assert not part.exists()


def test_pickle_payload_refused_whatever_the_name(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    payload = pickle.dumps({"weights": list(range(100))}, protocol=4)
    server.add(HF, PATH, serve_bytes(payload))
    part = tmp_path / "model.safetensors.part"
    with pytest.raises(IntegrityError, match="pickle payload"):
        Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
            URL, part, expected(payload)
        )
    assert not part.exists()


def test_pickle_payload_allowed_with_exception(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    payload = pickle.dumps([1, 2, 3], protocol=2)
    server.add(HF, PATH, serve_bytes(payload))
    part = tmp_path / "w.bin.part"
    Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
        URL, part, expected(payload, "w.bin"), allow_dangerous=True
    )
    assert part.read_bytes() == payload


def test_resumed_pickle_part_refused(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    payload = pickle.dumps(list(range(50)), protocol=5)
    part = tmp_path / "model.safetensors.part"
    part.write_bytes(payload[:20])
    with pytest.raises(IntegrityError):
        Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
            URL, part, expected(payload)
        )
    assert not part.exists()


def test_small_non_lfs_file_checked_with_git_blob_sha1(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = b'{"model_type": "llama"}'
    path = "/o/r/resolve/" + "a" * 40 + "/config.json"
    server.add(HF, path, serve_bytes(b'{"model_type": "evil!"}'))
    ref = RepoFile(path="config.json", size=len(content), blob_oid=git_blob_sha1(content))
    with pytest.raises(IntegrityError, match="git blob"):
        Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(
            "https://huggingface.co" + path, tmp_path / "c.part", ref
        )


def test_transport_error_retries_then_resumes(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    content = safetensors_bytes(b"\x06" * 1024)
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return serve_bytes(content)(request)

    server.add(HF, PATH, flaky)
    part = tmp_path / "model.safetensors.part"
    Downloader(app_ctx.console, server.client(app_ctx.console)).fetch(URL, part, expected(content))
    assert calls["n"] == 2
    assert part.read_bytes() == content


def test_persistent_transport_error_keeps_part(
    app_ctx: AppContext, server: FakeServer, tmp_path: Path
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    server.add(HF, PATH, down)
    part = tmp_path / "model.safetensors.part"
    content = safetensors_bytes(b"\x07" * 100)
    part.write_bytes(content[:40])
    with pytest.raises(NetworkError, match="interrupted") as info:
        Downloader(app_ctx.console, server.client(app_ctx.console), attempts=2).fetch(
            URL, part, expected(content)
        )
    assert info.value.hint is not None
    assert "resumes" in info.value.hint
    assert part.read_bytes() == content[:40]  # resumable
