"""Installer API: plan, apply, verify, uninstall (native timers and locks restored)."""

from __future__ import annotations

from collections.abc import Callable

from local_ai_infra.core.context import AppContext
from local_ai_infra.runtimes import systemd
from local_ai_infra.settings.updates import UpdatesSettings
from local_ai_infra.updates import (
    apply_updates_config,
    plan_updates,
    store,
    uninstall_updates,
    verify_updates,
)
from local_ai_infra.updates.backends import APT_DROPIN, DNF4_CONF
from local_ai_infra.updates.config import (
    CONFIG_UNIT,
    UPDATE_TIMER,
    UPDATE_UNIT,
    render_service,
    render_timer,
)
from tests.conftest import FakeRunner

Make = Callable[[str], AppContext]


def kinds(plan: list) -> list[tuple[str, str]]:
    return [(c.kind, c.target) for c in plan]


def test_units_match_templates() -> None:
    for name in (UPDATE_UNIT, CONFIG_UNIT):
        text = render_service(name, python="/opt/local-ai/venv/bin/python")
        assert text == (systemd.templates_dir() / name).read_text(encoding="utf-8")
    assert render_timer(UpdatesSettings()) == (systemd.templates_dir() / UPDATE_TIMER).read_text()


def test_service_hardening_choices() -> None:
    text = render_service(UPDATE_UNIT, python="/usr/bin/python3")
    assert "KillMode=process" in text
    assert "ExecStart=/usr/bin/python3 -m local_ai_infra" in text
    for line in text.splitlines():
        assert not line.startswith(("NoNewPrivileges=", "ProtectSystem=", "SystemCallFilter="))
    assert "updates run --unit" in text
    assert "ProtectSystem=yes" in render_service(CONFIG_UNIT)


def test_timer_rendering() -> None:
    text = render_timer(UpdatesSettings(schedule="04:30", random_delay_minutes=15))
    assert "OnCalendar=*-*-* 04:30:00" in text
    assert "RandomizedDelaySec=15min" in text
    assert "Persistent=true" in text


def test_debian_plan_apply_verify_uninstall(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    plan = plan_updates(ctx, UpdatesSettings())
    assert ("file", APT_DROPIN) in kinds(plan)
    assert ("timer", UPDATE_TIMER) in kinds(plan)
    assert not [c for c in plan if c.kind == "package"]  # unattended-upgrade is available
    with ctx.transaction("test") as tx:
        done = apply_updates_config(ctx, tx, plan)
    assert ctx.paths.host(APT_DROPIN).exists()
    assert (ctx.paths.systemd_units / UPDATE_TIMER).exists()
    assert ("systemctl", "daemon-reload") in fake_runner.calls
    assert ("systemctl", "enable", "--now", UPDATE_TIMER) in fake_runner.calls
    assert done
    fake_runner.script[("systemctl", "is-enabled")] = (0, "", "")
    assert verify_updates(ctx, UpdatesSettings()) == []
    # Operator edit is detected.
    ctx.paths.host(APT_DROPIN).write_text("edited")
    assert any("differs" in p for p in verify_updates(ctx, UpdatesSettings()))
    ctx.paths.host(APT_DROPIN).unlink()
    with ctx.transaction("test") as tx:
        apply_updates_config(ctx, tx, plan_updates(ctx, UpdatesSettings()))
    with ctx.transaction("uninstall") as tx:
        removed = uninstall_updates(ctx, tx)
    assert not ctx.paths.host(APT_DROPIN).exists()
    assert not (ctx.paths.systemd_units / UPDATE_UNIT).exists()
    assert ("systemctl", "disable", "--now", UPDATE_TIMER) in fake_runner.calls
    assert removed


def test_missing_tool_is_planned(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.available.discard("unattended-upgrade")
    plan = plan_updates(ctx, UpdatesSettings())
    pkg = next(c for c in plan if c.kind == "package")
    assert pkg.target == "unattended-upgrades"
    assert any("unattended-upgrades" in a for a in pkg.argv[-1])
    assert any("not installed" in p for p in verify_updates(ctx, UpdatesSettings()))


def test_mode_off_disables_timer(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    fake_runner.script[("systemctl", "is-enabled")] = (0, "", "")
    plan = plan_updates(ctx, UpdatesSettings(mode="off"))
    timer = next(c for c in plan if c.kind == "timer")
    assert timer.details == {"enable": False}
    with ctx.transaction("t") as tx:
        apply_updates_config(ctx, tx, plan)
    assert ("systemctl", "disable", "--now", UPDATE_TIMER) in fake_runner.calls


def test_dnf_native_timers_disabled_and_restored(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("rocky9")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    fake_runner.script[("systemctl", "is-enabled", "--quiet", "dnf-automatic-install.timer")] = (
        0,
        "",
        "",
    )
    plan = plan_updates(ctx, UpdatesSettings())
    assert ("native-timer", "dnf-automatic-install.timer") in kinds(plan)
    assert ("file", DNF4_CONF) in kinds(plan)
    with ctx.transaction("t") as tx:
        apply_updates_config(ctx, tx, plan)
    assert ("systemctl", "disable", "--now", "dnf-automatic-install.timer") in fake_runner.calls
    assert store.load_state(ctx.paths)["native_timers_disabled"] == ["dnf-automatic-install.timer"]
    assert ctx.paths.host(DNF4_CONF).exists()
    fake_runner.script[("systemctl", "list-unit-files")] = (
        0,
        "dnf-automatic-install.timer disabled\n",
        "",
    )
    with ctx.transaction("u") as tx:
        uninstall_updates(ctx, tx)
    assert ("systemctl", "enable", "--now", "dnf-automatic-install.timer") in fake_runner.calls
    assert "native_timers_disabled" not in store.load_state(ctx.paths)
    assert not ctx.paths.host(DNF4_CONF).exists()


def test_failed_apply_rolls_back_native_timer(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("rocky9")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    fake_runner.script[("systemctl", "is-enabled", "--quiet", "dnf-automatic.timer")] = (0, "", "")
    plan = plan_updates(ctx, UpdatesSettings())
    fake_runner.script[("systemctl", "daemon-reload")] = (1, "", "boom")
    try:
        with ctx.transaction("t") as tx:
            apply_updates_config(ctx, tx, plan)
    except Exception:  # noqa: BLE001, S110 - the rollback is what is tested
        pass
    assert not ctx.paths.host(DNF4_CONF).exists()


def test_zypper_locks(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("leap16")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    locks = (
        "# | Name  | Type    | Repository | Comment\n"
        "--+-------+---------+------------+-----------------\n"
        "1 | old*  | package | (any)      | local-ai-updates\n"
    )
    fake_runner.script[("zypper", "--non-interactive", "locks")] = (0, locks, "")
    plan = plan_updates(ctx, UpdatesSettings(hold_gpu_stack=False, hold_kernel=True))
    assert ("lock", "kernel-default*") in kinds(plan)
    assert ("unlock", "old*") in kinds(plan)
    with ctx.transaction("t") as tx:
        apply_updates_config(ctx, tx, plan)
    assert (
        "zypper",
        "--non-interactive",
        "addlock",
        "--comment",
        "local-ai-updates",
        "kernel-default*",
    ) in fake_runner.calls
    assert ("zypper", "--non-interactive", "removelock", "old*") in fake_runner.calls
    with ctx.transaction("u") as tx:
        uninstall_updates(ctx, tx)
    assert fake_runner.calls.count(("zypper", "--non-interactive", "removelock", "old*")) == 2


def test_detect_only_plans_nothing(distro: Make) -> None:
    ctx = distro("alpine")
    assert plan_updates(ctx, UpdatesSettings()) == []
    assert verify_updates(ctx) == []


def test_dry_run_changes_nothing(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("debian13")
    ctx.dry_run = True
    ctx.cmd.dry_run = True
    plan = plan_updates(ctx, UpdatesSettings())
    with ctx.transaction("t") as tx:
        apply_updates_config(ctx, tx, plan)
    assert not ctx.paths.host(APT_DROPIN).exists()
