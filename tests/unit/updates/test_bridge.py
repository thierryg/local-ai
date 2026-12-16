"""Privilege bridge: request validation (console side and root side), dispatch."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.updates import bridge, checks, store
from local_ai_infra.updates.backends import APT_DROPIN
from tests.conftest import FakeRunner
from tests.unit.updates.conftest import fixture

Make = Callable[[str], AppContext]
PENDING = {
    "libc6": {
        "name": "libc6",
        "candidate": "2.41-12+deb13u6",
        "installed": "2.41-12+deb13u5",
        "held": False,
    },
    "nvidia-driver": {
        "name": "nvidia-driver",
        "candidate": "580.2",
        "held": True,
        "hold_reason": "GPU stack",
    },
}


def raw(**body: Any) -> bytes:
    return json.dumps({"id": "ab" * 8, "created": time.time(), "actor": "alice", **body}).encode()


def write_pending(ctx: AppContext) -> None:
    store.write_json(store.pending_file(ctx.paths), {"packages": list(PENDING.values())})


def test_run_request_validation() -> None:
    now = time.time()
    ok = bridge.parse_run_request(
        raw(scope="packages", packages=["libc6"]), now=now, pending=PENDING
    )
    assert ok["packages"] == ["libc6"]
    assert ok["allow_held"] is False
    with pytest.raises(UsageError, match="not in the pending updates list"):
        bridge.parse_run_request(
            raw(scope="packages", packages=["openssh-server"]), now=now, pending=PENDING
        )
    with pytest.raises(UsageError, match="invalid package name"):
        bridge.parse_run_request(
            raw(scope="packages", packages=["-oDebug=1"]), now=now, pending=PENDING
        )
    with pytest.raises(UsageError, match="held packages need the explicit confirmation"):
        bridge.parse_run_request(
            raw(scope="packages", packages=["nvidia-driver"]), now=now, pending=PENDING
        )
    held = bridge.parse_run_request(
        raw(scope="packages", packages=["nvidia-driver"], allow_held=True), now=now, pending=PENDING
    )
    assert held["allow_held"] is True
    with pytest.raises(UsageError, match="scope"):
        bridge.parse_run_request(raw(scope="rm -rf"), now=now, pending=PENDING)
    with pytest.raises(UsageError, match="no package selected"):
        bridge.parse_run_request(raw(scope="packages", packages=[]), now=now, pending=PENDING)
    with pytest.raises(UsageError, match="at most"):
        bridge.parse_run_request(raw(scope="packages", packages="libc6"), now=now, pending=PENDING)
    assert (
        bridge.parse_run_request(raw(scope="security", packages=["x"]), now=now, pending=PENDING)[
            "packages"
        ]
        == []
    )


def test_request_envelope() -> None:
    now = time.time()
    with pytest.raises(UsageError, match="expired"):
        bridge.parse_request(raw(action="refresh", created=now - 3600), now=now, pending=PENDING)
    with pytest.raises(UsageError, match="invalid id"):
        bridge.parse_request(raw(action="refresh", id="../../x"), now=now, pending=PENDING)
    with pytest.raises(UsageError, match="invalid JSON"):
        bridge.parse_request(b"{", now=now, pending=PENDING)
    with pytest.raises(UsageError, match="action"):
        bridge.parse_request(raw(action="shell"), now=now, pending=PENDING)
    with pytest.raises(UsageError, match="not in the pending"):
        bridge.parse_request(raw(action="changelog", package="bash"), now=now, pending=PENDING)
    with pytest.raises(UsageError, match="mode"):
        bridge.parse_request(
            raw(action="configure", settings={"mode": "yolo"}), now=now, pending=PENDING
        )
    with pytest.raises(UsageError):
        bridge.parse_request(
            raw(action="configure", settings={"extra": 1}), now=now, pending=PENDING
        )
    weird = bridge.parse_request(
        raw(action="reboot", actor="a\nb<script>", force="yes"), now=now, pending=PENDING
    )
    assert weird["actor"] == "a?b?script?"
    assert weird["force"] is False


def test_console_submit_validates_and_refuses_concurrent(
    distro: Make, fake_runner: FakeRunner
) -> None:
    ctx = distro("debian13")
    write_pending(ctx)
    requests = bridge.UpdateRequests(ctx)
    with pytest.raises(UsageError, match="not in the pending"):
        requests.submit_run("alice", "packages", ["bash"])
    with pytest.raises(UsageError, match="held"):
        requests.submit_run("alice", "packages", ["nvidia-driver"])
    rid = requests.submit_run("alice", "packages", ["nvidia-driver"], allow_held=True)
    path = store.request_dir(ctx.paths) / bridge.RUN_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text())["id"] == rid
    with pytest.raises(UsageError, match="another request is pending"):
        requests.submit_run("alice", "security")
    requests.start(bridge.UPDATE_UNIT)
    assert ("systemctl", "start", "--no-block", bridge.UPDATE_UNIT) in fake_runner.calls


def test_consume_run_request(distro: Make) -> None:
    ctx = distro("debian13")
    write_pending(ctx)
    rid = bridge.UpdateRequests(ctx).submit_run("alice", "packages", ["libc6"])
    options = bridge.consume_run_request(ctx)
    assert options is not None
    assert options.request_id == rid
    assert options.packages == ("libc6",)
    assert options.trigger == "console"
    assert options.actor == "alice"
    assert bridge.consume_run_request(ctx) is None  # consumed


def test_consume_run_request_revalidates(distro: Make) -> None:
    ctx = distro("debian13")
    write_pending(ctx)
    rid = bridge.UpdateRequests(ctx).submit_run("alice", "packages", ["libc6"])
    store.write_json(store.pending_file(ctx.paths), {"packages": []})  # list changed meanwhile
    assert bridge.consume_run_request(ctx) is None
    result = bridge.UpdateRequests(ctx).result(rid)
    assert result is not None
    assert not result["ok"]
    assert "not in the pending" in result["error"]


def test_symlink_request_is_refused(distro: Make, tmp_path: Any) -> None:
    ctx = distro("debian13")
    folder = store.request_dir(ctx.paths)
    folder.mkdir(parents=True)
    target = tmp_path / "secret"
    target.write_text("{}")
    (folder / bridge.REQUEST_FILE).symlink_to(target)
    with pytest.raises(Exception):  # noqa: B017, PT011 - O_NOFOLLOW error
        bridge.apply_request(ctx)
    assert not (folder / bridge.REQUEST_FILE).exists()
    assert target.exists()


def test_apply_refresh(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("apt", "list", "--upgradable")] = (
        0,
        fixture("apt-list-upgradable.txt"),
        "",
    )
    rid = bridge.UpdateRequests(ctx).submit("refresh", "alice")
    result = bridge.apply_request(ctx)
    assert result["ok"]
    assert result["total"] == 7
    assert ("apt-get", "update", "-q") in fake_runner.calls
    assert bridge.UpdateRequests(ctx).result(rid)["total"] == 7  # type: ignore[index]
    lines: list[str] = []
    follow = bridge.UpdateRequests(ctx).follow(
        rid, lines.append, lambda: False, timeout=5, unit="x"
    )
    assert follow["ok"]
    assert any("pending update" in line for line in lines)


def test_apply_changelog(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    write_pending(ctx)
    fake_runner.script[("apt-get", "changelog")] = (0, fixture("debian-changelog-libc6.txt"), "")
    bridge.UpdateRequests(ctx).submit("changelog", "alice", package="libc6")
    result = bridge.apply_request(ctx)
    assert not result["ok"]
    assert "newer" in result["error"]
    pending = {**PENDING, "libc6": {**PENDING["libc6"], "installed": "2.41-12+deb13u4"}}
    store.write_json(store.pending_file(ctx.paths), {"packages": list(pending.values())})
    bridge.UpdateRequests(ctx).submit("changelog", "alice", package="libc6")
    assert bridge.apply_request(ctx)["ok"]
    cached = store.read_json(bridge.changelog_file(ctx, "libc6"))
    assert cached is not None
    assert "deb13u5" in cached["text"]
    assert cached["filtered"]


def test_apply_configure(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    bridge.UpdateRequests(ctx).submit(
        "configure", "alice", settings={"mode": "all", "hold": ["postgresql*"]}
    )
    result = bridge.apply_request(ctx)
    assert result["ok"], result
    assert "postgresql" in ctx.paths.host(APT_DROPIN).read_text()
    assert "mode: all" in (ctx.paths.etc / "updates.yaml").read_text()


def test_apply_configure_missing_tool(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.available.discard("unattended-upgrade")
    bridge.UpdateRequests(ctx).submit("configure", "alice", settings={"mode": "security"})
    result = bridge.apply_request(ctx)
    assert not result["ok"]
    assert "not installed" in result["error"]


@pytest.mark.parametrize(
    ("in_flight", "force", "ok"),
    [(0, False, True), (3, False, False), (None, False, False), (3, True, True)],
)
def test_apply_reboot(  # noqa: PLR0917 - parametrized
    distro: Make,
    fake_runner: FakeRunner,
    monkeypatch: pytest.MonkeyPatch,
    in_flight: int | None,
    force: bool,
    ok: bool,
) -> None:
    ctx = distro("debian13")
    monkeypatch.setattr(checks, "in_flight", lambda _ctx: in_flight)
    bridge.UpdateRequests(ctx).submit("reboot", "alice", force=force)
    result = bridge.apply_request(ctx)
    assert result["ok"] is ok
    assert any(c[:3] == ("shutdown", "-r", "+1") for c in fake_runner.calls) is ok


def test_apply_without_request(distro: Make) -> None:
    with pytest.raises(UsageError, match="no pending"):
        bridge.apply_request(distro("debian13"))
