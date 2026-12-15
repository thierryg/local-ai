"""Shared model switch (I-3): lock + config + runtime files + restart + health + rollback."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import typer
import yaml
from typer.testing import CliRunner

from local_ai_infra.cli import models as models_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, UsageError, VerificationError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import ManagedFiles, sha256_file
from local_ai_infra.models.store import LockedFile, LockEntry, ModelLock
from local_ai_infra.runtimes import base, devices
from local_ai_infra.services.model_switch import switch_served_model
from tests.conftest import FakeRunner

SHA_A = "a" * 40
SHA_B = "b" * 40
FILE_SHA = "c" * 64
LLAMA = "local-ai-llama.service"


def _write(ctx: AppContext, path: Path, data: bytes) -> None:
    """Write a file as a previous local-ai operation would have (managed, digest recorded)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    ManagedFiles(ctx.paths).record(path, sha256_file(path))


def _entry(model_id: str, sha: str, root: Path, *, active: bool, source: str = "hf") -> LockEntry:
    if source == "ollama":
        return LockEntry(id=model_id, source="ollama", repo="qwen3:8b", sha="sha256:" + "d" * 64,
                         installed_at="2026-12-15T00:00:00Z", active=active)  # fmt: skip
    store = root / "var/lib/local-ai/models" / model_id / sha
    store.mkdir(parents=True, exist_ok=True)
    return LockEntry(
        id=model_id,
        source="hf",
        repo=model_id,
        sha=sha,
        files=[LockedFile(path="tiny-Q4_K_M.gguf", size=1, sha256=FILE_SHA)],
        installed_at=f"2026-12-15T00:00:0{int(active)}Z",
        active=active,
        store_path=str(store),
    )


class Host:
    """Fake installed host: lock, config, llama.cpp unit, token, HTTP answers."""

    def __init__(self, root: Path, ctx: AppContext, runner: FakeRunner) -> None:
        self.root = root
        self.ctx = ctx
        self.runner = runner
        self.served: list[str] = ["tiny"]
        self.health = 200
        self.sleeps: list[float] = []

    @property
    def lock(self) -> ModelLock:
        return ModelLock.load(self.ctx.paths)

    @property
    def presets(self) -> Path:
        return self.root / "etc/local-ai/llama.cpp/models.ini"

    @property
    def config(self) -> Path:
        return self.root / "etc/local-ai/config.yaml"

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path in ("/health", "/api/version"):
            return httpx.Response(self.health, json={})
        if request.url.path == "/v1/models":
            assert request.headers.get("authorization", "").startswith("Bearer lai_") or (
                request.url.port == 11434
            )
            return httpx.Response(200, json={"data": [{"id": i} for i in self.served]})
        return httpx.Response(404)

    def switch(self, model_id: str, **kwargs: Any) -> Any:
        kwargs.setdefault("health_timeout", 0.0)
        kwargs.setdefault("health_interval", 0.0)
        return switch_served_model(self.ctx, model_id, sleep=self.sleeps.append, **kwargs)

    def journals(self) -> list[dict[str, Any]]:
        directory = self.root / "var/lib/local-ai/journal"
        if not directory.is_dir():
            return []
        return [json.loads(p.read_text()) for p in sorted(directory.glob("*.json"))]


@pytest.fixture
def host(
    fake_root: Path, app_ctx: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> Host:
    monkeypatch.setattr(devices, "machine_arch", lambda: "x86_64")
    fake_runner.available.update({"systemctl"})
    app_ctx.assume_yes = True
    lock = ModelLock(app_ctx.paths.models_lock)
    lock.entries = [
        _entry("acme/tiny", SHA_A, fake_root, active=True),
        _entry("acme/tiny", SHA_B, fake_root, active=False),
        _entry("acme/other", SHA_A, fake_root, active=True),
    ]
    _write(app_ctx, app_ctx.paths.models_lock, lock.to_bytes())
    config = {
        "runtimes": {"llama_cpp": {"enabled": True, "backend": "cpu"}},
        "models": {"selected": [{"id": "acme/tiny"}]},
    }
    _write(app_ctx, app_ctx.paths.config_file, yaml.safe_dump(config).encode())
    token = app_ctx.paths.etc / "tokens/api.token"
    token.parent.mkdir(parents=True)
    token.write_text("lai_" + "x" * 30 + "\n")
    unit = app_ctx.paths.systemd_units / LLAMA
    unit.parent.mkdir(parents=True)
    unit.write_text("[Unit]\n")
    h = Host(fake_root, app_ctx, fake_runner)
    monkeypatch.setattr(
        base,
        "http_client",
        lambda timeout=5.0: httpx.Client(transport=httpx.MockTransport(h.handler)),
    )
    return h


def _restarts(runner: FakeRunner, unit: str = LLAMA) -> int:
    return runner.calls.count(("systemctl", "restart", unit))


def test_switch_revision_activates_lock_and_reloads(host: Host) -> None:
    result = host.switch("acme/tiny", revision=SHA_B[:12])
    assert result.ok
    assert result.changed
    assert result.revision == SHA_B
    assert result.served_name == "tiny"
    active = host.lock.active("acme/tiny")
    assert active is not None
    assert active.sha == SHA_B
    assert SHA_B in host.presets.read_text()
    assert "[tiny]" in host.presets.read_text()
    assert _restarts(host.runner) == 1
    journal = host.journals()[-1]
    assert journal["name"] == "models-switch-llama.cpp"
    assert journal["status"] == "committed"


def test_failed_health_rolls_everything_back(host: Host) -> None:
    lock_before = host.ctx.paths.models_lock.read_bytes()
    host.health = 503
    with pytest.raises(VerificationError) as err:
        host.switch("acme/tiny", revision=SHA_B)
    assert err.value.exit_code is ExitCode.VERIFY
    assert host.ctx.paths.models_lock.read_bytes() == lock_before
    assert not host.presets.exists()  # created by the switch, removed by the rollback
    assert _restarts(host.runner) == 2  # switch, then restart on the previous config
    assert host.runner.calls[-2:] == [
        ("systemctl", "daemon-reload"),
        ("systemctl", "restart", LLAMA),
    ]
    assert host.journals()[-1]["status"] == "rolled-back"


def test_model_not_listed_by_v1_models_is_unhealthy(host: Host) -> None:
    host.served = ["something-else"]
    with pytest.raises(VerificationError):
        host.switch("acme/tiny", revision=SHA_B)
    active = host.lock.active("acme/tiny")
    assert active is not None
    assert active.sha == SHA_A


def test_health_is_retried_until_timeout(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([503, 503, 200])
    original: Callable[[httpx.Request], httpx.Response] = host.handler

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(next(answers, 200))
        return original(request)

    monkeypatch.setattr(
        base, "http_client", lambda timeout=5.0: httpx.Client(transport=httpx.MockTransport(flaky))
    )
    result = host.switch("acme/tiny", revision=SHA_B, health_timeout=60.0, health_interval=2.0)
    assert result.ok
    assert host.sleeps == [2.0, 2.0]


def test_switch_to_another_model_rewrites_selection(host: Host) -> None:
    before = host.config.read_text()
    host.served = ["other"]
    result = host.switch("acme/other", runtime="llama.cpp")
    assert result.previous == "acme/tiny"
    selected = yaml.safe_load(host.config.read_text())["models"]["selected"]
    assert selected == [{"id": "acme/other", "runtime": "llama.cpp"}]
    assert "[other]" in host.presets.read_text()
    # and the rollback of a failed switch restores the configuration
    _write(host.ctx, host.config, before.encode())
    host.ctx.__dict__.pop("settings", None)
    host.health = 500
    with pytest.raises(VerificationError):
        host.switch("acme/other", runtime="llama.cpp")
    assert host.config.read_text() == before


def test_no_change_means_no_restart_and_no_journal(host: Host) -> None:
    result = host.switch("acme/tiny")
    assert result.detail == "no change"
    assert not result.changed
    assert _restarts(host.runner) == 0
    assert host.journals() == []


def test_not_installed_and_ambiguous(host: Host) -> None:
    with pytest.raises(UsageError, match="not installed"):
        host.switch("acme/missing")
    with pytest.raises(UsageError, match="not installed"):
        host.switch("acme/tiny", revision="ffff")


def test_dry_run_changes_nothing(host: Host) -> None:
    lock_before = host.ctx.paths.models_lock.read_bytes()
    host.ctx.dry_run = True
    host.runner.dry_run = True
    result = host.switch("acme/tiny", revision=SHA_B)
    assert result.detail == "dry-run"
    assert host.ctx.paths.models_lock.read_bytes() == lock_before
    assert not host.presets.exists()
    assert _restarts(host.runner) == 0


def test_source_must_match_runtime(host: Host) -> None:
    with pytest.raises(UsageError, match="serves ollama models"):
        host.switch("acme/tiny", runtime="ollama")


def test_ollama_alias_and_restart(host: Host) -> None:
    lock = host.lock
    lock.entries.append(_entry("qwen3-8b", "", host.root, active=True, source="ollama"))
    _write(host.ctx, host.ctx.paths.models_lock, lock.to_bytes())
    data = yaml.safe_load(host.config.read_text())
    data["models"]["selected"].append({"id": "qwen3-8b", "runtime": "ollama", "alias": "coder"})
    _write(host.ctx, host.config, yaml.safe_dump(data).encode())
    host.ctx.__dict__.pop("settings", None)
    host.runner.available.add("ollama")
    host.runner.script[("ollama", "show")] = (1, "", "not found")
    host.served = ["coder:latest", "qwen3:8b"]
    # Already selected and active: no change. Force a change through the lock.
    lock = host.lock
    entry = lock.find("qwen3-8b")[0]
    entry.active = False
    _write(host.ctx, host.ctx.paths.models_lock, lock.to_bytes())
    result = host.switch("qwen3-8b")
    assert result.served_name == "coder"
    assert ("ollama", "cp", "qwen3:8b", "coder") in host.runner.calls
    assert _restarts(host.runner, "ollama.service") == 1


def test_models_switch_cli(host: Host) -> None:
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = AppContext(
            console=host.ctx.console,
            paths=Paths(host.root),
            runner=host.runner,
            assume_yes=True,
            interactive=False,
        )

    root.add_typer(models_cli.app, name="models")
    res = CliRunner().invoke(
        root, ["models", "switch", "acme/tiny", "--revision", SHA_B, "--health-timeout", "0"]
    )
    assert res.exit_code == 0, res.output
    host.health = 503
    res = CliRunner().invoke(
        root, ["models", "switch", "acme/tiny", "--revision", SHA_A, "--health-timeout", "0"]
    )
    assert res.exit_code == int(ExitCode.VERIFY)
    res = CliRunner().invoke(root, ["models", "switch", "acme/tiny", "--lock-only"])
    assert res.exit_code == int(ExitCode.USAGE)


def test_vllm_switch_replaces_unit_and_keeps_profile(host: Host) -> None:
    data = yaml.safe_load(host.config.read_text())
    data["runtimes"]["vllm"] = {"enabled": True}
    data["models"]["selected"] = [{"id": "acme/tiny", "runtime": "vllm"}]
    _write(host.ctx, host.config, yaml.safe_dump(data).encode())
    host.ctx.__dict__.pop("settings", None)
    host.runner.available.add("podman")
    units = host.ctx.paths.systemd_units
    _write(host.ctx, units / "local-ai-vllm-tiny.service", b"[Unit]\n")
    state = {
        "units": [{"unit": "local-ai-vllm-tiny.service", "port": 8000, "model": "tiny"}],
        "profile": {"args": ["--max-num-seqs", "8"], "env": {}},
    }
    _write(host.ctx, host.root / "var/lib/local-ai/runtimes/vllm.json", json.dumps(state).encode())
    host.served = ["other"]
    result = host.switch("acme/other", runtime="vllm")
    assert result.ok
    new_unit = (units / "local-ai-vllm-other.service").read_text()
    assert "--served-model-name \\\n    other" in new_unit
    assert "--max-num-seqs \\\n    8" in new_unit  # recorded tuning profile re-applied
    assert not (units / "local-ai-vllm-tiny.service").exists()
    assert ("systemctl", "disable", "--now", "local-ai-vllm-tiny.service") in host.runner.calls
    recorded = json.loads((host.root / "var/lib/local-ai/runtimes/vllm.json").read_text())
    assert recorded["units"][0]["model"] == "other"
    assert recorded["profile"]["args"] == ["--max-num-seqs", "8"]
