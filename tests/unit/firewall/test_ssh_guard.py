"""SSH brute-force protection: the fail2ban sshd jail written by local-ai."""

from __future__ import annotations

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.firewall.ssh_guard import (
    JAIL_FILE,
    LOOPBACK,
    apply_ssh_guard,
    banaction_for,
    plan_ssh_guard,
    render_jail,
    verify_ssh_guard,
)
from local_ai_infra.settings.firewall import SshGuardSettings
from tests.conftest import FakeRunner


@pytest.fixture
def ctx(app_ctx: AppContext, fake_runner: FakeRunner) -> AppContext:
    fake_runner.available |= {"systemctl", "fail2ban-client"}
    return app_ctx


@pytest.mark.parametrize(
    ("backend", "action"),
    [
        ("ufw", "ufw"),
        ("firewalld", "firewallcmd-rich-rules"),
        ("nftables", "nftables-multiport"),
        ("iptables", "iptables-multiport"),
        (None, "nftables-multiport"),
    ],
)
def test_banaction_follows_the_firewall_manager(backend: str | None, action: str) -> None:
    assert banaction_for(backend) == action


def test_render_jail_incremental_bans_and_journal() -> None:
    jail = render_jail(
        SshGuardSettings(max_retry=4, ban_time="30m", ban_time_max="2w"),
        ports=(22, 2222),
        ignore=(*LOOPBACK, "172.16.0.2"),
        banaction="ufw",
    )
    assert "[sshd]\nenabled = true\n" in jail
    assert "port = 22,2222\n" in jail
    assert "backend = systemd\n" in jail
    assert "_COMM=sshd-session" in jail  # OpenSSH >= 9.8 logs as sshd-session
    assert "bantime = 30m\nbantime.increment = true\n" in jail
    assert "bantime.maxtime = 2w\n" in jail
    assert "maxretry = 4\n" in jail
    assert "ignoreip = 127.0.0.1/8 ::1 172.16.0.2\n" in jail
    assert "banaction = ufw\n" in jail


def test_plan_never_bans_the_operator(ctx: AppContext) -> None:
    plan = plan_ssh_guard(ctx, backend="ufw", ssh_ports=(22,), sessions=("172.16.0.2",))
    assert plan.enabled
    assert plan.ignore == ("127.0.0.1/8", "::1", "172.16.0.2")
    assert "172.16.0.2" in plan.jail
    assert any("never banned" in n for n in plan.notes)


def test_plan_skips_when_disabled_or_without_systemd(
    ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fw = ctx.settings.firewall
    off = fw.model_copy(update={"ssh_guard": SshGuardSettings(enabled=False)})
    ctx.settings = ctx.settings.model_copy(update={"firewall": off})
    assert plan_ssh_guard(ctx, backend="ufw").skipped == "firewall.ssh_guard.enabled is false"
    ctx.settings = ctx.settings.model_copy(update={"firewall": fw})
    fake_runner.available.discard("systemctl")
    assert "no systemd" in (plan_ssh_guard(ctx, backend="ufw").skipped or "")


def test_apply_writes_validates_enables_and_restarts(
    ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fake_runner.script[("systemctl", "is-enabled")] = (1, "disabled", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "inactive", "")
    plan = plan_ssh_guard(ctx, backend="ufw", ssh_ports=(22,))
    with ctx.transaction("t") as tx:
        assert apply_ssh_guard(ctx, tx, plan)
    jail = ctx.paths.host(JAIL_FILE)
    assert jail.read_text() == plan.jail
    calls = [" ".join(c) for c in fake_runner.calls]
    assert calls.index("fail2ban-client -t") < calls.index("systemctl restart fail2ban.service")
    assert "systemctl enable fail2ban.service" in calls


def test_second_apply_changes_nothing(ctx: AppContext, fake_runner: FakeRunner) -> None:
    plan = plan_ssh_guard(ctx, backend="ufw", ssh_ports=(22,))
    with ctx.transaction("first") as tx:
        apply_ssh_guard(ctx, tx, plan)
    fake_runner.calls.clear()
    with ctx.transaction("second") as tx:
        assert not apply_ssh_guard(ctx, tx, plan)
        assert not tx.actions
    assert ("systemctl", "restart", "fail2ban.service") not in fake_runner.calls


def test_rejected_configuration_rolls_back(ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("fail2ban-client", "-t")] = (255, "", "ERROR  No section: 'sshd'")
    plan = plan_ssh_guard(ctx, backend="ufw", ssh_ports=(22,))
    with pytest.raises(LocalAIError, match="fail2ban rejected"), ctx.transaction("t") as tx:
        apply_ssh_guard(ctx, tx, plan)
    assert not ctx.paths.host(JAIL_FILE).exists()  # removed by the rollback
    assert ("systemctl", "try-restart", "fail2ban.service") in fake_runner.calls


def test_verify_reports_a_jail_that_did_not_load(ctx: AppContext, fake_runner: FakeRunner) -> None:
    plan = plan_ssh_guard(ctx, backend="ufw")
    assert verify_ssh_guard(ctx, plan) == []
    fake_runner.script[("fail2ban-client", "status", "sshd")] = (255, "", "Sorry but the jail")
    assert verify_ssh_guard(ctx, plan) == ["fail2ban sshd jail not running (Sorry but the jail)"]


def test_skipped_with_a_warning_when_fail2ban_is_missing(
    ctx: AppContext, fake_runner: FakeRunner
) -> None:
    """--skip-packages (or no fail2ban package): no jail written, the install goes on."""
    fake_runner.available.discard("fail2ban-client")
    plan = plan_ssh_guard(ctx, backend="ufw")
    with ctx.transaction("t") as tx:
        assert not apply_ssh_guard(ctx, tx, plan)
    assert not ctx.paths.host(JAIL_FILE).exists()
    assert ("fail2ban-client", "-t") not in fake_runner.calls
