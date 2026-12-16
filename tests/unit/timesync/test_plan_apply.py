"""plan_time / apply_time / rollback per distribution, with FakeRunner and a fake root.

Debian/Ubuntu (systemd-timesyncd), EL (chrony, include line), Arch (timesyncd enabled with
timedatectl), Alpine (tier 3: detect only). No test touches the host clock or time zone.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import pytest
import yaml

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError, ConflictError, PrecheckError, RollbackError
from local_ai_infra.core.transaction import ManagedFiles
from local_ai_infra.distributions.packages import APT_LOCK_WAIT
from local_ai_infra.settings.time import NtpSettings, TimeSettings
from local_ai_infra.timesync import PlannedTimeStep, apply_time, plan_time, verify_time
from local_ai_infra.timesync.detect import probe_host
from local_ai_infra.timesync.service import change_time, wait_for_sync
from tests.unit.timesync.conftest import Host, debian_timesyncd, el_chrony, fixture

NO_WAIT: dict[str, Any] = {"sleep": lambda _s: None, "sync_timeout": 0.0}


def apply_then_fail(
    ctx: AppContext, plan: list[PlannedTimeStep], during: Callable[[], None] | None = None
) -> None:
    """Apply, then fail like a later installer step: the Transaction rolls everything back."""
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
        if during is not None:
            during()
        raise RuntimeError("a later step failed")


def kinds(plan: list) -> list[str]:  # type: ignore[type-arg]
    return [s.kind for s in plan if s.changes]


# -- detection ----------------------------------------------------------------------------------
def test_probe_debian_timesyncd(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    state = probe_host(ctx)
    assert (state.timezone, state.tz_source) == ("Europe/Paris", "timedatectl")
    assert state.active_client == "timesyncd"
    assert state.synchronized is True
    assert state.sample.offset_ms == pytest.approx(4.72)
    assert (state.family, state.tier) == ("debian", "tier1")
    assert state.local_rtc is False


def test_probe_el_chrony_and_ntpd(host: Host, ctx: AppContext) -> None:
    el_chrony(host)
    state = probe_host(ctx)
    assert state.active_client == "chrony"
    assert state.sample.source == "192.0.2.1"
    assert len(state.sample.sources) == 4
    host.unit("chronyd.service").unit("ntpd.service", active=True, enabled=True).tools("ntpq")
    host.script("ntpq", "-pn", out=fixture("ntpq-peers-synced.txt"))
    state = probe_host(ctx)
    assert state.active_client == "ntpd"
    assert state.sample.source == "192.0.2.10"


def test_probe_no_client_unsynced(host: Host, ctx: AppContext) -> None:
    host.distro("debian-13").tools("systemctl", "timedatectl")
    host.timedatectl("timedatectl-show-unsynced.txt")
    state = probe_host(ctx)
    assert state.active_client is None
    assert state.synchronized is False
    assert state.timezone == "Etc/UTC"
    checks = {c.name: c for c in verify_time(ctx, host=state)}
    assert checks["ntp-client"].status == "warn"
    assert checks["sync"].status == "warn"
    assert checks["rtc"].status == "warn"


def test_probe_files_fallback(host: Host, ctx: AppContext) -> None:
    host.distro("debian-13")
    host.link("/etc/localtime", "/usr/share/zoneinfo/Asia/Tokyo")
    assert probe_host(ctx).timezone == "Asia/Tokyo"
    host.path("/etc/localtime").unlink()
    host.write("/etc/timezone", "America/Chicago\n")
    state = probe_host(ctx)
    assert (state.timezone, state.tz_source) == ("America/Chicago", "/etc/timezone")


# -- Debian / Ubuntu: systemd-timesyncd ------------------------------------------------------------
def test_debian_plan_apply(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    settings = TimeSettings(
        timezone="America/New_York", ntp=NtpSettings(servers=("ntp1.example.org", "192.0.2.5"))
    )
    plan = plan_time(ctx, settings)
    assert kinds(plan) == ["set-timezone", "write-config", "restart-client", "wait-sync"]
    assert host.mutating() == []  # planning is read-only
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    assert host.mutating() == [
        ("timedatectl", "set-timezone", "America/New_York"),
        ("systemctl", "restart", "systemd-timesyncd.service"),
    ]
    dropin = host.path("/etc/systemd/timesyncd.conf.d/local-ai.conf").read_text()
    assert dropin.endswith("[Time]\nNTP=\nNTP=ntp1.example.org 192.0.2.5\n")
    # Idempotent: same settings again -> nothing to change but the wait.
    host.script(
        "timedatectl",
        "show",
        out=fixture("timedatectl-show-synced.txt").replace("Europe/Paris", "America/New_York"),
    )
    assert kinds(plan_time(ctx, settings)) == ["wait-sync"]


def test_debian_rollback_restores_zone_and_dropin(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    settings = TimeSettings(timezone="Asia/Tokyo", ntp=NtpSettings(servers=("ntp1.example.org",)))
    plan = plan_time(ctx, settings)
    with pytest.raises(RuntimeError, match="later step"):
        apply_then_fail(ctx, plan)
    # Reverse order: drop-in removed, client restarted on it, then the previous zone.
    assert host.mutating()[-2:] == [
        ("systemctl", "restart", "systemd-timesyncd.service"),
        ("timedatectl", "set-timezone", "Europe/Paris"),
    ]
    assert not host.path("/etc/systemd/timesyncd.conf.d/local-ai.conf").exists()


def test_failed_restart_is_reported(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    host.script("systemctl", "restart", "systemd-timesyncd.service", rc=1, err="boom")
    plan = plan_time(ctx, TimeSettings(ntp=NtpSettings(servers=("ntp1.example.org",))))
    with pytest.raises((CommandError, RollbackError)), ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    assert not host.path("/etc/systemd/timesyncd.conf.d/local-ai.conf").exists()


def test_debian_default_servers_and_ntp_unmanaged(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    plan = plan_time(ctx, TimeSettings())
    assert kinds(plan) == ["wait-sync"]  # nothing written without servers
    plan = plan_time(ctx, TimeSettings(ntp=NtpSettings(enabled=False)))
    assert kinds(plan) == []


def test_dry_run_changes_nothing(host: Host, app_ctx: AppContext) -> None:
    debian_timesyncd(host)
    app_ctx.dry_run = True
    app_ctx.cmd.dry_run = True
    plan = plan_time(app_ctx, TimeSettings(timezone="UTC", ntp=NtpSettings(servers=("a.example",))))
    with app_ctx.transaction("time") as tx:
        apply_time(app_ctx, tx, plan, **NO_WAIT)
    assert host.mutating() == []
    assert not host.path("/etc/systemd/timesyncd.conf.d/local-ai.conf").exists()


def test_explicit_chrony_replaces_timesyncd(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    host.script("dpkg-query", "-W", rc=1)  # chrony not installed
    plan = plan_time(ctx, TimeSettings(ntp=NtpSettings(client="chrony")))
    assert kinds(plan) == ["install-client", "disable-client", "enable-client", "wait-sync"]
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    assert host.mutating() == [
        ("env", "DEBIAN_FRONTEND=noninteractive", "apt-get", *APT_LOCK_WAIT, "update"),
        (
            "env",
            "DEBIAN_FRONTEND=noninteractive",
            "apt-get",
            *APT_LOCK_WAIT,
            "install",
            "-y",
            "--no-install-recommends",
            "chrony",
        ),
        ("systemctl", "disable", "--now", "systemd-timesyncd.service"),
        ("systemctl", "enable", "--now", "chrony.service"),
    ]


# -- EL: chrony --------------------------------------------------------------------------------
def test_el_chrony_include_and_rollback(host: Host, ctx: AppContext) -> None:
    el_chrony(host)
    original = host.path("/etc/chrony.conf").read_bytes()
    settings = TimeSettings(ntp=NtpSettings(servers=("ntp1.example.org",)))
    plan = plan_time(ctx, settings)
    assert kinds(plan) == ["write-config", "restart-client", "wait-sync"]
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    conf = host.path("/etc/chrony.conf").read_text()
    assert conf.startswith(original.decode())
    assert conf.endswith("include /etc/chrony.d/local-ai.conf\n")
    assert "server ntp1.example.org iburst" in host.path("/etc/chrony.d/local-ai.conf").read_text()
    assert ("systemctl", "restart", "chronyd.service") in host.runner.calls

    # A failing restart rolls everything back, chrony.conf byte for byte.
    host.runner.calls.clear()
    host.path("/etc/chrony.conf").write_bytes(original)
    host.path("/etc/chrony.d/local-ai.conf").unlink()
    ManagedFiles(ctx.paths).record(host.path("/etc/chrony.d/local-ai.conf"), None)
    plan = plan_time(ctx, settings)
    with pytest.raises(RuntimeError, match="later step"):
        apply_then_fail(ctx, plan)
    assert host.path("/etc/chrony.conf").read_bytes() == original
    assert not host.path("/etc/chrony.d/local-ai.conf").exists()
    restarts = [c for c in host.runner.calls if c == ("systemctl", "restart", "chronyd.service")]
    assert len(restarts) == 2  # apply, then the rollback hook (runs last)
    assert host.runner.calls[-1] == ("systemctl", "restart", "chronyd.service")


def test_el_without_client_installs_chrony(host: Host, ctx: AppContext) -> None:
    host.distro("rocky-9").tools("systemctl", "timedatectl")
    host.timedatectl("timedatectl-show-unsynced.txt").script("rpm", "-q", "chrony", rc=1)
    plan = plan_time(ctx, TimeSettings(timezone="Europe/Paris"))
    assert kinds(plan) == ["set-timezone", "install-client", "enable-client", "wait-sync"]
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    assert host.mutating() == [
        ("timedatectl", "set-timezone", "Europe/Paris"),
        ("dnf", "install", "-y", "chrony"),
        ("systemctl", "enable", "--now", "chronyd.service"),
    ]
    with pytest.raises(PrecheckError, match="no NTP client"):
        plan_time(ctx, TimeSettings(), allow_install=False)


def test_conflict_with_operator_client(host: Host, ctx: AppContext) -> None:
    el_chrony(host, active=False)
    host.unit("ntpd.service", active=True, enabled=True)
    with pytest.raises(ConflictError, match="ntpd is active"):
        plan_time(ctx, TimeSettings(ntp=NtpSettings(client="chrony")))
    # auto keeps ntpd and warns that servers cannot be applied.
    plan = plan_time(ctx, TimeSettings(ntp=NtpSettings(servers=("a.example",))))
    assert any(s.warning and "not applied" in s.warning for s in plan)
    assert kinds(plan) == ["wait-sync"]
    ctx.force = True
    plan = plan_time(ctx, TimeSettings(ntp=NtpSettings(client="chrony")))
    assert "disable-client" in kinds(plan)


# -- Arch, Alpine, fallback ----------------------------------------------------------------------
def test_arch_enables_timesyncd(host: Host, ctx: AppContext) -> None:
    host.distro("arch").tools("systemctl", "timedatectl")
    host.timedatectl("timedatectl-show-unsynced.txt").unit("systemd-timesyncd.service")
    plan = plan_time(ctx, TimeSettings())
    assert kinds(plan) == ["enable-client", "wait-sync"]
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    assert host.mutating() == [("timedatectl", "set-ntp", "true")]


def test_alpine_detect_only(host: Host, ctx: AppContext) -> None:
    host.distro("alpine").tools("chronyc", "chronyd")
    host.script("chronyc", "-n", "tracking", out=fixture("chronyc-tracking-synced.txt"))
    host.write("/etc/timezone", "Europe/Paris\n")
    state = probe_host(ctx)
    assert (state.active_client, state.timezone, state.tier) == ("chrony", "Europe/Paris", "tier3")
    plan = plan_time(ctx, TimeSettings(timezone="UTC", ntp=NtpSettings(servers=("a.example",))))
    assert kinds(plan) == []
    assert plan[0].details["unsupported"]
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    assert host.mutating() == []


def test_link_fallback_without_timedatectl(host: Host, ctx: AppContext) -> None:
    host.distro("debian-13").tools("systemctl").zoneinfo("Europe/Berlin")
    host.link("/etc/localtime", "/usr/share/zoneinfo/Europe/Paris")
    host.write("/etc/timezone", "Europe/Paris\n")
    plan = plan_time(ctx, TimeSettings(timezone="Europe/Berlin", ntp=NtpSettings(enabled=False)))
    assert plan[0].details["method"] == "link"

    def during() -> None:
        assert os.readlink(host.path("/etc/localtime")) == "/usr/share/zoneinfo/Europe/Berlin"
        assert host.path("/etc/timezone").read_text() == "Europe/Berlin\n"

    with pytest.raises(RuntimeError, match="later step"):
        apply_then_fail(ctx, plan, during)
    assert os.readlink(host.path("/etc/localtime")) == "/usr/share/zoneinfo/Europe/Paris"
    assert host.path("/etc/timezone").read_text() == "Europe/Paris\n"
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, **NO_WAIT)
    assert os.readlink(host.path("/etc/localtime")) == "/usr/share/zoneinfo/Europe/Berlin"
    assert host.mutating() == []  # no command at all in the fallback


def test_wait_sync_warns_when_not_synchronized(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    host.timedatectl("timedatectl-show-unsynced.txt")
    ticks = iter(range(100))
    assert (
        wait_for_sync(
            ctx,
            "timesyncd",
            timeout=3,
            interval=1,
            sleep=lambda _s: None,
            clock=lambda: float(next(ticks)),
        )
        is False
    )
    host.timedatectl("timedatectl-show-synced.txt")
    assert wait_for_sync(ctx, "timesyncd", timeout=0, sleep=lambda _s: None) is True


# -- change_time (CLI / console) ----------------------------------------------------------------
def test_change_time_persists_in_config(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    config = ctx.paths.config_file
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("server:\n  api_port: 8443\n")
    # A config.yaml not written by local-ai is not overwritten (warning only).
    result = change_time(ctx, timezone="Asia/Tokyo", **NO_WAIT)
    assert result["ok"]
    assert result["timezone"] == "Asia/Tokyo"
    assert "time" not in config.read_text()
    ctx.force = True
    change_time(ctx, servers=["ntp1.example.org"], **NO_WAIT)
    data = yaml.safe_load(config.read_text())
    assert data["time"]["ntp"]["servers"] == ["ntp1.example.org"]
    assert data["server"]["api_port"] == 8443
