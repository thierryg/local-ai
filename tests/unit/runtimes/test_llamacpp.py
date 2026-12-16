from __future__ import annotations

import copy
import hashlib
import io
import json
import tarfile
import tomllib
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConfigError,
    IntegrityError,
    InterruptedOperation,
    NetworkError,
    UnsupportedError,
)
from local_ai_infra.runtimes import ServedModel, get_runtime
from local_ai_infra.runtimes.llamacpp import UNIT, LlamaCpp, validate_extra_args
from local_ai_infra.runtimes.versions import (
    RuntimeVersions,
    default_versions_path,
    parse_versions,
)
from tests.conftest import FakeRunner
from tests.unit.runtimes.conftest import ANY_ADDRESS, make_dev

Handler = Callable[[httpx.Request], httpx.Response]


def _tarball(root: str, files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _pins(files: dict[str, bytes], backend: str = "cpu") -> RuntimeVersions:
    data: dict[str, Any] = copy.deepcopy(
        tomllib.loads(default_versions_path().read_text(encoding="utf-8"))
    )
    data["llama_cpp"]["assets"] = [
        {
            "arch": "x86_64",
            "backend": backend,
            "files": [
                {"name": n, "sha256": hashlib.sha256(d).hexdigest(), "size": len(d)}
                for n, d in files.items()
            ],
        }
    ]
    return parse_versions(data)


@pytest.fixture
def release() -> dict[str, bytes]:
    return {
        "llama-b12977-bin-ubuntu-x64.tar.gz": _tarball(
            "llama-b12977", {"llama-server": b"#!bin", "libllama.so.1": b"lib"}
        ),
        "cudart-x.tar.gz": _tarball("cudart-x", {"libcudart.so.13": b"cuda"}),
    }


def _serve(files: dict[str, bytes], calls: list[str]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        calls.append(name)
        return httpx.Response(200, content=files[name])

    return handler


# -- unit rendering -----------------------------------------------------------------------


def test_unit_is_hardened_and_loopback(ctx: AppContext, fake_root: Path) -> None:
    make_dev(fake_root, "nvidiactl", "nvidia0", "nvidia-uvm")
    runtime = LlamaCpp()
    text = runtime.render_unit(ctx)
    for directive in (
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "DevicePolicy=closed",
        "DeviceAllow=/dev/nvidiactl rw",
        "DeviceAllow=/dev/nvidia0 rw",
        "DeviceAllow=/dev/nvidia-uvm rw",
        f"ReadOnlyPaths={ctx.paths.models}",
        "IPAddressDeny=any",
        "IPAddressAllow=localhost",
        "CapabilityBoundingSet=",
        "SystemCallFilter=@system-service",
        "User=local-ai",
        f"LoadCredential=api-key:{ctx.paths.etc}/tokens/api.token",
    ):
        assert directive in text, directive
    exec_line = next(line for line in text.splitlines() if line.startswith("ExecStart="))
    assert "--host 127.0.0.1 --port 9931" in exec_line
    assert "--metrics" in exec_line
    assert "--no-webui" in exec_line
    assert "--api-key-file %d/api-key" in exec_line
    assert "--models-preset" in exec_line
    assert "--models-max 4" in exec_line
    assert "$" not in text  # every placeholder substituted


def test_cpu_backend_has_no_device_allow(ctx: AppContext) -> None:
    text = LlamaCpp().render_unit(ctx)
    assert "DeviceAllow=" not in text
    assert "DevicePolicy=closed" in text
    assert "SupplementaryGroups" not in text


def test_vulkan_adds_render_group(ctx: AppContext, fake_root: Path) -> None:
    make_dev(fake_root, "dri/renderD128")
    runtime = LlamaCpp()
    assert runtime.backend(ctx) == "vulkan"
    text = runtime.render_unit(ctx)
    assert "SupplementaryGroups=render video" in text
    assert "DeviceAllow=/dev/dri/renderD128 rw" in text
    assert "vulkan-runtime" in runtime.required_packages(ctx)


def test_non_loopback_host_refused(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_AI__RUNTIMES__LLAMA_CPP__HOST", ANY_ADDRESS)
    ctx.__dict__.pop("settings", None)
    with pytest.raises(ConfigError, match="loopback"):
        LlamaCpp().render_unit(ctx)


def test_no_token_mode(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_AI__SECURITY__REQUIRE_TOKEN", "false")
    ctx.__dict__.pop("settings", None)
    text = LlamaCpp().render_unit(ctx)
    assert "LoadCredential" not in text
    assert "--api-key-file" not in text


def test_extra_args_allowlist() -> None:
    assert validate_extra_args(["--ctx-size", "8192", "-ngl", "99"]) == [
        "--ctx-size",
        "8192",
        "-ngl",
        "99",
    ]
    for bad in (["--host", ANY_ADDRESS], ["--rpc", "x:1"], ["--api-key=x"]):
        with pytest.raises(ConfigError, match="not allowed"):
            validate_extra_args(bad)


def test_profile_args_and_env(ctx: AppContext) -> None:
    profile = SimpleNamespace(
        args=["--flash-attn", "on", "-ngl", "99"],
        env={"GGML_CUDA_ENABLE_UNIFIED_MEMORY": "1"},
        notes=["test"],
    )
    runtime = LlamaCpp()
    runtime.apply_profile(profile)
    text = runtime.render_unit(ctx)
    assert "--flash-attn on -ngl 99" in text
    assert "Environment=GGML_CUDA_ENABLE_UNIFIED_MEMORY=1" in text


@pytest.mark.parametrize(
    ("args", "env"),
    [(["--host", ANY_ADDRESS], {}), ([], {"LLAMA_ARG_HOST": ANY_ADDRESS}), (["a\nb"], {})],
)
def test_profile_cannot_change_binding(args: list[str], env: dict[str, str]) -> None:
    profile = SimpleNamespace(args=args, env=env)
    with pytest.raises(ConfigError):
        LlamaCpp().apply_profile(profile)


def test_presets_render(tmp_path: Path) -> None:
    model = ServedModel(
        "qwen-7b",
        (
            tmp_path / "m-00002-of-00002.gguf",
            tmp_path / "m-00001-of-00002.gguf",
            tmp_path / "mmproj-f16.gguf",
        ),
        8192,
    )
    text = LlamaCpp().render_presets([model])
    assert "[qwen-7b]" in text
    assert f"model = {tmp_path}/m-00001-of-00002.gguf" in text
    assert f"mmproj = {tmp_path}/mmproj-f16.gguf" in text
    assert "ctx-size = 8192" in text


def test_presets_need_gguf(tmp_path: Path) -> None:
    model = ServedModel("x", (tmp_path / "model.safetensors",))
    with pytest.raises(ConfigError, match="GGUF"):
        LlamaCpp().render_presets([model])


def test_served_model_alias_is_sanitized() -> None:
    installed = SimpleNamespace(id="Qwen/Qwen3 8B[GGUF]", paths=[Path("/m/a.gguf")])
    assert ServedModel.from_installed(installed).alias == "Qwen3-8B-GGUF"


# -- install ------------------------------------------------------------------------------------


def test_integrity_refusal_without_sha256(ctx: AppContext) -> None:
    data = tomllib.loads(default_versions_path().read_text(encoding="utf-8"))
    for asset in data["llama_cpp"]["assets"]:
        for f in asset["files"]:
            f["sha256"] = ""
    runtime = LlamaCpp(parse_versions(data))
    with ctx.transaction("t") as tx, pytest.raises(IntegrityError, match="unverified"):
        runtime.install(ctx, tx)


def test_unknown_backend_asset(ctx: AppContext, release: dict[str, bytes]) -> None:
    runtime = LlamaCpp(_pins(release, backend="cpu"))
    runtime.backend_override = "rocm"
    with pytest.raises(UnsupportedError, match="no pinned"):
        runtime.asset(ctx, "rocm")


def test_install_downloads_verifies_extracts_and_switches(
    ctx: AppContext, release: dict[str, bytes], mock_http: Callable[[Handler], None]
) -> None:
    calls: list[str] = []
    mock_http(_serve(release, calls))
    runtime = LlamaCpp(_pins(release))
    with ctx.transaction("t") as tx:
        runtime.install(ctx, tx)
    target = ctx.paths.opt / "llama.cpp" / "1.1.1-cpu"
    assert (target / "llama-server").read_bytes() == b"#!bin"
    assert (target / "libcudart.so.13").exists()  # companion archive merged
    assert (ctx.paths.opt / "llama.cpp" / "current").resolve() == target.resolve()
    marker = json.loads((target / ".local-ai-release.json").read_text())
    assert marker["build"] == "b12977"
    status = runtime.detect(ctx)
    assert status.installed
    assert status.version == "1.1.1"
    # Idempotent: no second download, no change.
    calls.clear()
    with ctx.transaction("t2") as tx:
        runtime.install(ctx, tx)
        assert tx.actions == []
    assert calls == []


def test_install_rollback_removes_release_and_symlink(
    ctx: AppContext, release: dict[str, bytes], mock_http: Callable[[Handler], None]
) -> None:
    mock_http(_serve(release, []))
    runtime = LlamaCpp(_pins(release))

    def interrupted() -> None:
        with ctx.transaction("t") as tx:
            runtime.install(ctx, tx)
            raise InterruptedOperation("SIGINT")

    with pytest.raises(InterruptedOperation):
        interrupted()
    assert not (ctx.paths.opt / "llama.cpp" / "1.1.1-cpu").exists()
    assert not (ctx.paths.opt / "llama.cpp" / "current").is_symlink()


def test_sha_mismatch_is_fatal(
    ctx: AppContext, release: dict[str, bytes], mock_http: Callable[[Handler], None]
) -> None:
    tampered = dict(release)
    pins = _pins(release)
    tampered["llama-b12977-bin-ubuntu-x64.tar.gz"] = _tarball("llama-b12977", {"x": b"evil"})
    mock_http(_serve(tampered, []))
    with pytest.raises(IntegrityError, match="mismatch"), ctx.transaction("t") as tx:
        LlamaCpp(pins).install(ctx, tx)
    assert not (ctx.paths.opt / "llama.cpp" / "1.1.1-cpu").exists()


def test_network_failure(
    ctx: AppContext, release: dict[str, bytes], mock_http: Callable[[Handler], None]
) -> None:
    mock_http(lambda request: httpx.Response(404))
    with pytest.raises(NetworkError), ctx.transaction("t") as tx:
        LlamaCpp(_pins(release)).install(ctx, tx)


def test_dry_run_install_downloads_nothing(
    ctx: AppContext, release: dict[str, bytes], mock_http: Callable[[Handler], None]
) -> None:
    calls: list[str] = []
    mock_http(_serve(release, calls))
    ctx.dry_run = True
    with ctx.transaction("t") as tx:
        LlamaCpp(_pins(release)).install(ctx, tx)
    assert calls == []
    assert not ctx.paths.opt.exists()


# -- configure ------------------------------------------------------------------------------------


def test_configure_writes_and_starts(ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "", "")
    runtime = get_runtime("llama.cpp")
    with ctx.transaction("t") as tx:
        runtime.configure(ctx, tx, [])
    assert (ctx.paths.systemd_units / UNIT).exists()
    assert ("systemctl", "daemon-reload") in fake_runner.calls
    assert ("systemctl", "enable", "--now", UNIT) in fake_runner.calls
    assert oct((ctx.paths.etc / "llama.cpp" / "models.ini").stat().st_mode & 0o777) == "0o640"


def test_presets_readable_by_the_service_group(tmp_path: Path) -> None:
    """Real host: models.ini and its directory are created root:root by the root installer,
    while the unit runs as the service account -> 'Permission denied' and a restart loop.
    _ensure_group gives them root:<service group> (journaled, undoable)."""
    from local_ai_infra.runtimes import llamacpp  # noqa: PLC0415

    path = tmp_path / "models.ini"
    path.write_text("[x]\n")
    runs: list[tuple[list[str], list[str] | None]] = []
    tx = SimpleNamespace(run=lambda argv, undo=None, **_: runs.append((argv, undo)))
    host = SimpleNamespace(
        dry_run=False, paths=SimpleNamespace(root=Path("/")), is_root=lambda: True
    )
    llamacpp._ensure_group(host, tx, path, "local-ai")  # type: ignore[arg-type]
    st = path.stat()
    assert runs == [
        (["chown", "root:local-ai", str(path)], ["chown", f"{st.st_uid}:{st.st_gid}", str(path)])
    ]
    runs.clear()
    relocated = SimpleNamespace(
        dry_run=False, paths=SimpleNamespace(root=tmp_path), is_root=lambda: True
    )
    llamacpp._ensure_group(relocated, tx, path, "local-ai")  # type: ignore[arg-type]
    assert runs == []  # relocated test trees and dry runs never chown


def test_configure_restarts_on_change_only(ctx: AppContext, fake_runner: FakeRunner) -> None:
    runtime = LlamaCpp()
    with ctx.transaction("t") as tx:
        runtime.configure(ctx, tx, [])  # is-enabled/is-active rc 0 -> active, changed
    assert ("systemctl", "restart", UNIT) in fake_runner.calls
    fake_runner.calls.clear()
    with ctx.transaction("t2") as tx:
        LlamaCpp().configure(ctx, tx, [])
        assert tx.actions == []
    assert not any(c[:2] == ("systemctl", "restart") for c in fake_runner.calls)


def test_systemd_absent(app_ctx: AppContext) -> None:
    with pytest.raises(UnsupportedError, match="systemd"), app_ctx.transaction("t") as tx:
        LlamaCpp().configure(app_ctx, tx, [])


def test_uninstall(ctx: AppContext, fake_runner: FakeRunner) -> None:
    runtime = LlamaCpp()
    with ctx.transaction("t") as tx:
        runtime.configure(ctx, tx, [])
    with ctx.transaction("u") as tx:
        runtime.uninstall(ctx, tx)
    assert not (ctx.paths.systemd_units / UNIT).exists()
    assert ("systemctl", "disable", "--now", UNIT) in fake_runner.calls


def test_health(ctx: AppContext, mock_http: Callable[[Handler], None]) -> None:
    mock_http(lambda r: httpx.Response(503, text="loading"))
    [result] = LlamaCpp().health(ctx)
    assert not result.ok
    assert result.status == 503
    assert result.retryable
    mock_http(lambda r: httpx.Response(200, json={"status": "ok"}))
    assert LlamaCpp().health(ctx)[0].ok
