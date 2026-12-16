"""``local-ai time`` (typer CliRunner, FakeRunner, fake root)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from local_ai_infra.cli import time as time_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.paths import Paths
from tests.unit.timesync.conftest import Host, debian_timesyncd, el_chrony


def _json(ctx: AppContext) -> Any:
    out = ctx.console._out
    assert isinstance(out, io.StringIO)
    return json.loads(out.getvalue())


def test_status_json(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    result = CliRunner().invoke(time_cli.app, ["status", "--json"], obj=ctx)
    assert result.exit_code == 0, result.output
    data = _json(ctx)
    assert data["timezone"]["name"] == "Europe/Paris"
    assert data["ntp"]["client"] == "timesyncd"
    assert data["ntp"]["synchronized"] is True
    assert host.mutating() == []


def test_status_degraded_without_client(host: Host, ctx: AppContext) -> None:
    host.distro("debian-13").tools("systemctl", "timedatectl")
    host.timedatectl("timedatectl-show-unsynced.txt")
    result = CliRunner().invoke(time_cli.app, ["status"], obj=ctx)
    assert result.exit_code == 14


def test_list_timezones(ctx: AppContext) -> None:
    result = CliRunner().invoke(time_cli.app, ["list-timezones", "--filter", "paris"], obj=ctx)
    assert result.exit_code == 0
    assert result.output.split() == ["Europe/Paris"]


def test_set_timezone(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    result = CliRunner().invoke(time_cli.app, ["set-timezone", "Asia/Tokyo"], obj=ctx)
    assert result.exit_code == 0, result.output
    assert host.mutating() == [("timedatectl", "set-timezone", "Asia/Tokyo")]
    result = CliRunner().invoke(time_cli.app, ["set-timezone", "../../etc/passwd"], obj=ctx)
    assert result.exit_code == 2


def test_set_ntp_and_plan(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    assert CliRunner().invoke(time_cli.app, ["set-ntp"], obj=ctx).exit_code == 2
    assert CliRunner().invoke(time_cli.app, ["set-ntp", "-s", "bad name"], obj=ctx).exit_code == 2
    result = CliRunner().invoke(
        time_cli.app, ["set-ntp", "-s", "ntp1.example.org,192.0.2.1"], obj=ctx
    )
    assert result.exit_code == 0, result.output
    assert (
        "NTP=ntp1.example.org 192.0.2.1"
        in host.path("/etc/systemd/timesyncd.conf.d/local-ai.conf").read_text()
    )
    result = CliRunner().invoke(time_cli.app, ["set-ntp", "--default"], obj=ctx)
    assert result.exit_code == 0, result.output
    assert "NTP=" not in host.path("/etc/systemd/timesyncd.conf.d/local-ai.conf").read_text()
    result = CliRunner().invoke(time_cli.app, ["plan"], obj=ctx)
    assert result.exit_code == 0, result.output


def test_root_required(host: Host, ctx: AppContext, monkeypatch: Any) -> None:
    debian_timesyncd(host)
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    ctx.paths = Paths(Path("/"))  # the real layout: no LOCAL_AI_ROOT relaxation
    for argv in (
        ["set-timezone", "UTC"],
        ["set-ntp", "--default"],
        ["sync-now"],
        ["apply"],
        ["apply-request"],
    ):
        result = CliRunner().invoke(time_cli.app, argv, obj=ctx)
        assert result.exit_code == 12, (argv, result.output)
    assert host.mutating() == []


def test_sync_now(host: Host, ctx: AppContext) -> None:
    el_chrony(host)
    result = CliRunner().invoke(time_cli.app, ["sync-now"], obj=ctx)
    assert result.exit_code == 0, result.output
    assert ("chronyc", "makestep") in host.runner.calls
    ctx.assume_yes = False
    result = CliRunner().invoke(time_cli.app, ["sync-now"], obj=ctx)
    assert result.exit_code == 15  # confirmation required, non-interactive
    host.unit("chronyd.service")
    result = CliRunner().invoke(time_cli.app, ["sync-now"], obj=ctx)
    assert result.exit_code == 3  # no client


def test_apply_request_cli(host: Host, ctx: AppContext) -> None:
    result = CliRunner().invoke(time_cli.app, ["apply-request"], obj=ctx)
    assert result.exit_code == 2  # no pending request
