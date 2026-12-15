from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, UnsupportedError
from local_ai_infra.runtimes import devices, systemd
from local_ai_infra.runtimes.base import is_loopback
from tests.conftest import FakeRunner
from tests.unit.runtimes.conftest import ANY_ADDRESS, make_dev


def test_render_rejects_newline_injection() -> None:
    with pytest.raises(ConfigError, match="control characters"):
        systemd.render_template("local-ai-llama.service", {"version": "1\nExecStartPre=/bin/evil"})


def test_render_requires_every_placeholder() -> None:
    with pytest.raises(ConfigError, match="placeholder"):
        systemd.render_template("local-ai-llama.service", {"version": "1"})


@pytest.mark.parametrize("value", ["a b", "x;y", "$(id)", "'q'", ""])
def test_safe_token_rejects(value: str) -> None:
    with pytest.raises(ConfigError):
        systemd.safe_token(value, "test")


def test_unit_name_validation(ctx: AppContext) -> None:
    with pytest.raises(ConfigError):
        systemd.unit_path(ctx, "../../etc/passwd")


def test_systemd_absent(app_ctx: AppContext) -> None:
    assert not systemd.systemd_available(app_ctx)
    with pytest.raises(UnsupportedError, match="needs systemd") as info:
        systemd.require_systemd(app_ctx, "x")
    assert "no fake service support" in (info.value.hint or "")


def test_activate_paths(ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "", "")
    with ctx.transaction("t") as tx:
        assert systemd.activate(ctx, tx, "a.service", changed=True) == "started"
        assert tx.actions[-1].details["undo"] == ["systemctl", "disable", "--now", "a.service"]
    fake_runner.script[("systemctl", "is-enabled")] = (0, "", "")
    with ctx.transaction("t") as tx:
        assert systemd.activate(ctx, tx, "a.service", changed=False) == "started"
        assert tx.actions[-1].details["argv"] == ["systemctl", "start", "a.service"]
    fake_runner.script[("systemctl", "is-active")] = (0, "", "")
    with ctx.transaction("t") as tx:
        assert systemd.activate(ctx, tx, "a.service", changed=False) == "unchanged"
        assert tx.actions == []


def test_restart_is_undone_after_files(ctx: AppContext, fake_runner: FakeRunner) -> None:
    unit = ctx.paths.systemd_units / "a.service"
    unit.parent.mkdir(parents=True)

    def failing() -> None:
        with ctx.transaction("t") as tx:
            hooks = systemd.UnitRollback(ctx, tx)
            tx.write_file(unit, b"[Service]\n")
            systemd.activate(ctx, tx, "a.service", changed=True, hooks=hooks)
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        failing()
    # The final hook ran last: reload then try-restart with the restored files.
    assert fake_runner.calls[-2:] == [
        ("systemctl", "daemon-reload"),
        ("systemctl", "try-restart", "a.service"),
    ]
    assert not unit.exists()


@pytest.mark.parametrize(
    ("nodes", "backend"),
    [
        ((), "cpu"),
        (("nvidiactl", "nvidia0"), "cuda"),
        (("kfd", "dri/renderD128"), "rocm"),
        (("dri/renderD128",), "vulkan"),
    ],
)
def test_detect_backend(
    ctx: AppContext, fake_root: Path, nodes: tuple[str, ...], backend: str
) -> None:
    make_dev(fake_root, *nodes)
    assert devices.detect_backend(ctx) == backend


def test_device_nodes_cuda(ctx: AppContext, fake_root: Path) -> None:
    make_dev(fake_root, "nvidiactl", "nvidia0", "nvidia1", "nvidia-uvm", "nvidia-caps/nvidia-cap1")
    assert devices.device_nodes(ctx, "cuda") == [
        "/dev/nvidia-caps/nvidia-cap1",
        "/dev/nvidia-uvm",
        "/dev/nvidia0",
        "/dev/nvidia1",
        "/dev/nvidiactl",
    ]


def test_device_nodes_rocm(ctx: AppContext, fake_root: Path) -> None:
    make_dev(fake_root, "kfd", "dri/renderD128", "dri/card0")
    assert devices.device_nodes(ctx, "rocm") == ["/dev/dri/renderD128", "/dev/kfd"]


@pytest.mark.parametrize(
    ("address", "loopback"),
    [("127.0.0.1", True), ("::1", True), (ANY_ADDRESS, False), ("192.168.1.2", False)],
)
def test_is_loopback(address: str, loopback: bool) -> None:
    assert is_loopback(address) is loopback
