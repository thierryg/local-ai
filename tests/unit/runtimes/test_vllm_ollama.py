from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_ai_infra.configstore import _with_settings
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConfigError,
    IntegrityError,
    PrecheckError,
    UnsupportedError,
    UsageError,
)
from local_ai_infra.runtimes import ServedModel, get_runtime, runtime_names
from local_ai_infra.runtimes.ollama import DROPIN_NAME, Ollama
from local_ai_infra.runtimes.versions import RuntimeVersions, VllmPin, load_versions
from local_ai_infra.runtimes.vllm import Vllm
from local_ai_infra.settings import Settings
from tests.conftest import FakeRunner
from tests.unit.runtimes.conftest import ANY_ADDRESS, make_dev


def test_registry() -> None:
    assert runtime_names() == ["llama.cpp", "vllm", "ollama"]
    assert get_runtime("LlamaCpp").name == "llama.cpp"
    with pytest.raises(UsageError, match="unknown runtime"):
        get_runtime("tgi")


# -- vLLM ------------------------------------------------------------------------------------


@pytest.fixture
def nvidia(ctx: AppContext, fake_root: Path) -> AppContext:
    make_dev(fake_root, "nvidiactl", "nvidia0")
    cdi = fake_root / "var/run/cdi/nvidia.yaml"
    cdi.parent.mkdir(parents=True)
    cdi.touch()
    return ctx


def _model(tmp_path: Path) -> ServedModel:
    d = tmp_path / "store" / "Qwen3-8B" / "abc"
    return ServedModel("qwen3-8b", (d / "model.safetensors", d / "config.json"), 16384)


def test_vllm_container_is_loopback_offline_readonly(nvidia: AppContext, tmp_path: Path) -> None:
    argv = Vllm().container_argv(nvidia, "/usr/bin/podman", _model(tmp_path), 8000)
    assert "--publish=127.0.0.1:8000:8000" in argv
    assert "--env=HF_HUB_OFFLINE=1" in argv
    assert f"--volume={tmp_path}/store/Qwen3-8B/abc:/models/qwen3-8b:ro" in argv
    assert "--read-only" in argv
    assert "--cap-drop=ALL" in argv
    assert "--device=nvidia.com/gpu=all" in argv
    assert any(a.startswith("docker.io/vllm/vllm-openai@sha256:") for a in argv)
    assert "--trust-remote-code" not in argv
    assert argv[argv.index("--max-model-len") + 1] == "16384"
    assert any(a.startswith("--env-file=") for a in argv)


def test_vllm_docker_uses_gpus_flag(nvidia: AppContext, tmp_path: Path) -> None:
    argv = Vllm().container_argv(nvidia, "/usr/bin/docker", _model(tmp_path), 8001)
    assert "--gpus=all" in argv
    assert "--publish=127.0.0.1:8001:8000" in argv


def test_vllm_refuses_non_nvidia(ctx: AppContext) -> None:
    ctx.runner.available.add("podman")  # type: ignore[union-attr]
    with pytest.raises(UnsupportedError, match="NVIDIA"), ctx.transaction("t") as tx:
        Vllm().install(ctx, tx)


def test_vllm_needs_engine(nvidia: AppContext) -> None:
    with pytest.raises(PrecheckError, match="container engine"), nvidia.transaction("t") as tx:
        Vllm().install(nvidia, tx)


def test_vllm_needs_digest(nvidia: AppContext) -> None:
    nvidia.runner.available.add("podman")  # type: ignore[union-attr]
    pins = load_versions()
    unpinned = RuntimeVersions(
        pins.llama_cpp, VllmPin("0.35.0", "0.35.0", "docker.io/vllm/vllm-openai", ""), pins.ollama
    )
    with pytest.raises(IntegrityError, match="digest"), nvidia.transaction("t") as tx:
        Vllm(unpinned).install(nvidia, tx)


def test_vllm_pull_and_units(nvidia: AppContext, fake_runner: FakeRunner, tmp_path: Path) -> None:
    fake_runner.available.add("podman")
    fake_runner.script[("/usr/bin/podman", "image", "inspect")] = (1, "", "")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "", "")
    token = nvidia.paths.etc / "tokens" / "api.token"
    token.parent.mkdir(parents=True)
    token.write_text("lai_secret\n")
    runtime = Vllm()
    with nvidia.transaction("t") as tx:
        runtime.install(nvidia, tx)
        runtime.configure(nvidia, tx, [_model(tmp_path)])
    assert fake_runner.calls.count(("/usr/bin/podman", "pull", load_versions().vllm.reference)) == 1
    unit = nvidia.paths.systemd_units / "local-ai-vllm-qwen3-8b.service"
    text = unit.read_text()
    assert "--publish=127.0.0.1:8000:8000" in text
    assert "TimeoutStartSec=900" in text
    env = nvidia.paths.etc / "tokens" / "vllm.env"
    assert oct(env.stat().st_mode & 0o777) == "0o600"
    assert runtime.units(nvidia) == ["local-ai-vllm-qwen3-8b.service"]
    assert runtime.endpoints(nvidia)[0].port == 8000
    assert json.loads(runtime.state_file(nvidia).read_text())["units"][0]["model"] == "qwen3-8b"


def test_vllm_extra_args_allowlist(
    nvidia: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_AI__RUNTIMES__VLLM__EXTRA_ARGS", "['--trust-remote-code']")
    nvidia.__dict__.pop("settings", None)
    with pytest.raises(ConfigError, match="not allowed"):
        Vllm().container_argv(nvidia, "/usr/bin/podman", _model(tmp_path), 8000)


# -- Ollama ------------------------------------------------------------------------------------


def _ollama(fake_runner: FakeRunner, version: str) -> None:
    fake_runner.available.add("ollama")
    fake_runner.script[("ollama", "--version")] = (0, f"ollama version is {version}\n", "")


def test_ollama_dropin(ctx: AppContext, fake_runner: FakeRunner) -> None:
    _ollama(fake_runner, "0.40.22")
    runtime = Ollama()
    with ctx.transaction("t") as tx:
        runtime.install(ctx, tx)
        runtime.configure(ctx, tx, [])
    dropin = ctx.paths.systemd_units / "ollama.service.d" / DROPIN_NAME
    text = dropin.read_text()
    assert 'Environment="OLLAMA_HOST=127.0.0.1:11434"' in text
    assert 'Environment="OLLAMA_NO_CLOUD=1"' in text
    assert 'Environment="OLLAMA_KEEP_ALIVE=5m"' in text
    assert 'Environment="OLLAMA_MAX_LOADED_MODELS=2"' in text
    assert "OLLAMA_ORIGINS=http://127.0.0.1:11434,http://localhost:11434" in text
    assert "NoNewPrivileges=yes" in text
    assert ("systemctl", "daemon-reload") in fake_runner.calls
    assert ("systemctl", "restart", "ollama.service") in fake_runner.calls
    status = runtime.detect(ctx)
    assert status.version == "0.40.22"
    assert status.detail == "hardened"


def test_ollama_profile_env(ctx: AppContext, fake_runner: FakeRunner) -> None:
    profile = SimpleNamespace(
        args=[], env={"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KEEP_ALIVE": "30m"}
    )

    runtime = Ollama()
    runtime.apply_profile(profile)
    text = runtime.render_dropin(ctx)
    assert 'Environment="OLLAMA_FLASH_ATTENTION=1"' in text
    assert text.count("OLLAMA_KEEP_ALIVE") == 1  # settings value wins, no duplicate


def test_ollama_profile_cannot_rebind() -> None:
    profile = SimpleNamespace(args=[], env={"OLLAMA_HOST": f"{ANY_ADDRESS}:11434"})

    with pytest.raises(ConfigError):
        Ollama().apply_profile(profile)


def test_ollama_below_minimum_refused(ctx: AppContext, fake_runner: FakeRunner) -> None:
    _ollama(fake_runner, "0.6.2")
    with pytest.raises(PrecheckError, match="CVE-2026-103663"), ctx.transaction("t") as tx:
        Ollama().install(ctx, tx)
    assert "BELOW minimum" in Ollama().detect(ctx).detail


def test_ollama_below_minimum_allowed_when_not_enforced(
    ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ollama(fake_runner, "0.6.2")
    monkeypatch.setenv("LOCAL_AI__SECURITY__ENFORCE_MIN_VERSIONS", "false")
    ctx.__dict__.pop("settings", None)
    with ctx.transaction("t") as tx:
        Ollama().install(ctx, tx)


def test_ollama_never_runs_install_script(
    ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_AI__RUNTIMES__OLLAMA__INSTALL_METHOD", "official-script")
    ctx.__dict__.pop("settings", None)
    with pytest.raises(UnsupportedError, match="curl"), ctx.transaction("t") as tx:
        Ollama().install(ctx, tx)
    assert not any("curl" in c or "sh" in c for c in fake_runner.calls)


def test_ollama_missing(ctx: AppContext) -> None:
    with pytest.raises(PrecheckError, match="not installed"), ctx.transaction("t") as tx:
        Ollama().install(ctx, tx)


def test_ollama_without_unit(ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("systemctl", "cat")] = (1, "", "No files found")
    with pytest.raises(PrecheckError, match="no systemd unit"), ctx.transaction("t") as tx:
        Ollama().configure(ctx, tx, [])


def test_vllm_container_serves_attached_lora_adapters(nvidia: AppContext, tmp_path: Path) -> None:
    settings = Settings.model_validate({
        "runtimes": {"default": "vllm"},
        "models": {
            "selected": [{"id": "qwen3-8b", "alias": "qwen3-8b"}],
            "adapters": [{"name": "sql", "base": "qwen3-8b", "format": "peft",
                          "path": "/srv/models/sql", "rank": 32, "attached": True,
                          "files": {"adapter_config.json": "a" * 64}}],
        },
    })  # fmt: skip
    ctx = _with_settings(nvidia, settings)
    argv = Vllm().container_argv(ctx, "/usr/bin/podman", _model(tmp_path), 8000)
    assert "--volume=/srv/models/sql:/adapters/sql:ro" in argv
    assert "--enable-lora" in argv
    assert argv[argv.index("--max-lora-rank") + 1] == "32"
    assert argv[argv.index("--lora-modules") + 1] == "qwen3-8b+sql=/adapters/sql"
    image = next(i for i, a in enumerate(argv) if a.startswith("docker.io/vllm/"))
    assert (
        argv.index("--volume=/srv/models/sql:/adapters/sql:ro")
        < image
        < argv.index("--enable-lora")
    )
