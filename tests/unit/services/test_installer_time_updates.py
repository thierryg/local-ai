"""Installer: time zone and NTP (``time:``) and automatic OS updates (``updates:``).

``timesync.service`` and ``updates.config`` are replaced by ``FakeModules`` (conftest): these
tests cover the options, the questions, the plan, the order of stage 3, verify and summary.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from local_ai_infra.core.errors import ExitCode, UsageError
from local_ai_infra.services.installer import (
    TIME_MODULE,
    UPDATES_MODULE,
    Installer,
    InstallOptions,
)
from tests.unit.services.conftest import Harness


def _config(h: Harness) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((h.root / "etc/local-ai/config.yaml").read_text())
    return data


def _output(h: Harness) -> str:
    text: str = h.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    return text


def _interactive(h: Harness, replies: dict[str, Any], **options: Any) -> Any:
    """Answer each question by the start of its prompt (other questions: Enter). A list
    gives successive answers to the same question (the last one is repeated)."""
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        for key, value in replies.items():
            if prompt.startswith(key):
                if isinstance(value, list):
                    return str(value.pop(0) if len(value) > 1 else value[0])
                return str(value)
        return ""

    ctx = h.make_ctx(interactive=True)
    options.setdefault("health_timeout", 0.0)
    report = Installer(ctx, InstallOptions(**options), sleep=lambda _s: None, ask=ask).run()
    return report, asked


def _step(kind: str, description: str, *, changes: bool = True) -> Any:
    return SimpleNamespace(kind=kind, description=description, changes=changes)


# -- options -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"timezone": "Mars/Olympus_Mons"}, "--timezone"),
        ({"timezone": "../../etc/passwd"}, "--timezone"),
        ({"ntp_servers": ("bad host",)}, "--ntp-server"),
        ({"ntp_servers": ("ntp.example.org",), "no_ntp": True}, "--no-ntp cannot"),
        ({"updates": "weekly"}, "--updates must be one of"),
        ({"update_time": "25:00"}, "--update-time must be HH:MM"),
        ({"update_time": "3:00"}, "--update-time must be HH:MM"),
        ({"reboot_policy": "always"}, "--reboot-policy must be one of"),
    ],
)
def test_invalid_options_are_usage_errors(options: dict[str, Any], message: str) -> None:
    with pytest.raises(UsageError, match=message):
        InstallOptions(**options)


def test_valid_options() -> None:
    o = InstallOptions(
        timezone="Europe/Paris",
        ntp_servers=("ntp1.example.org", "10.0.0.1"),
        updates="all",
        update_time="04:30",
        reboot_policy="when-required",
    )
    assert o.timezone == "Europe/Paris"
    assert o.updates == "all"


# -- time ----------------------------------------------------------------------------------------


def test_time_options_written_planned_and_applied_before_the_services(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.time_steps = [_step("set-timezone", "time zone: UTC -> Europe/Paris")]
    report = harness.run(
        models=("org/tiny-model",), timezone="Europe/Paris", ntp_servers=("ntp1.example.org",)
    )
    assert report.exit_code is ExitCode.OK, report.warnings
    time_section = _config(harness)["time"]
    assert time_section["timezone"] == "Europe/Paris"
    assert time_section["ntp"]["servers"] == ["ntp1.example.org"]
    calls = harness.fakes.calls
    assert "plan_time:Europe/Paris:ntp1.example.org" in calls
    # stage 3: right after config.yaml, before the runtimes, the console and the chat
    assert calls.index("apply_time") < calls.index("install_model:org/tiny-model")
    assert calls.index("apply_time") < calls.index("install_web_console")
    assert ("time", "set-timezone", "apply", "time zone: UTC -> Europe/Paris") in [
        (p.category, p.item, p.action, p.detail) for p in report.plan
    ]
    assert "verify_time" in calls
    assert "Time zone: UTC (UTC+00:00); NTP: chrony, synchronized" in _output(harness)


def test_nothing_to_change_is_not_applied(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.time_steps = [_step("set-timezone", "time zone UTC", changes=False)]
    harness.run(timezone="UTC")
    assert "apply_time" not in harness.fakes.calls
    assert not (harness.root / "etc/local-ai/time.marker").exists()


def test_no_ntp_disables_ntp_management(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(no_ntp=True)
    assert _config(harness)["time"]["ntp"]["enabled"] is False


def test_unsynchronized_clock_is_a_warning_only(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.time_checks = [
        SimpleNamespace(name="sync", status="warn", message="not synchronized yet",
                        hint="timedatectl timesync-status"),
    ]  # fmt: skip
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK
    assert any("time sync: not synchronized yet" in w for w in report.warnings)


def test_rerun_keeps_the_time_zone(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(timezone="Europe/Paris")
    harness.installed_script()
    harness.run()
    assert _config(harness)["time"]["timezone"] == "Europe/Paris"
    assert harness.fakes.calls.count("plan_time:Europe/Paris:") == 2


def test_time_module_absent_ignores_the_options(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.missing.add(TIME_MODULE)
    report = harness.run(timezone="Europe/Paris")
    assert report.exit_code is ExitCode.OK
    assert any("--timezone/--ntp-server/--no-ntp ignored" in w for w in report.warnings)
    assert not any(c.startswith("plan_time") for c in harness.fakes.calls)


def test_interactive_time_questions(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.host_zone = "Europe/Berlin"
    _report, asked = _interactive(
        harness,
        {
            "Time zone": ["Mars/Olympus", "Europe/Paris"],
            "NTP servers": "ntp1.example.org, ntp2.example.org",
        },
    )
    zone_prompts = [q for q in asked if q.startswith("Time zone")]
    # the host's zone is offered as the default; an invalid answer is asked again
    assert zone_prompts[0].endswith("[Europe/Berlin]: ")
    assert len(zone_prompts) == 2
    assert "[distribution defaults]" in next(q for q in asked if q.startswith("NTP servers"))
    time_section = _config(harness)["time"]
    assert time_section["timezone"] == "Europe/Paris"
    assert time_section["ntp"]["servers"] == ["ntp1.example.org", "ntp2.example.org"]


def test_interactive_enter_keeps_the_host_zone(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.host_zone = "Europe/Berlin"
    _interactive(harness, {})
    time_section = _config(harness).get("time") or {}
    assert time_section.get("timezone") is None  # kept as is: nothing written
    assert not (time_section.get("ntp") or {}).get("servers")


def test_interactive_new_zone_and_servers(harness: Harness) -> None:
    harness.first_run_script()
    _interactive(harness, {"Time zone": "Asia/Tokyo", "NTP servers": "ntp1.example.org 10.0.0.1"})
    time_section = _config(harness)["time"]
    assert time_section["timezone"] == "Asia/Tokyo"
    assert time_section["ntp"]["servers"] == ["ntp1.example.org", "10.0.0.1"]


# -- updates -------------------------------------------------------------------------------------


def test_update_options_written_planned_applied(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.update_changes = [
        SimpleNamespace(kind="timer", target="local-ai-update.timer",
                        description="enable local-ai-update.timer"),
    ]  # fmt: skip
    report = harness.run(
        models=("org/tiny-model",), updates="all", update_time="04:30",
        reboot_policy="when-required",
    )  # fmt: skip
    assert report.exit_code is ExitCode.OK, report.warnings
    updates = _config(harness)["updates"]
    assert (updates["mode"], updates["schedule"], updates["reboot"]) == (
        "all", "04:30", "when-required",
    )  # fmt: skip
    calls = harness.fakes.calls
    assert "plan_updates:all:04:30:when-required" in calls
    assert calls.index("apply_updates_config") > calls.index("install_web_console")
    assert "save_overlay:all" not in calls  # no console overlay yet
    assert ("updates", "local-ai-update.timer", "timer") in [
        (p.category, p.item, p.action) for p in report.plan
    ]
    assert report.components["updates"] == "all"
    assert "Automatic updates: all, daily at 04:30 (reboot: when-required)" in _output(harness)


def test_default_policy_is_security(harness: Harness) -> None:
    harness.first_run_script()
    harness.run()
    assert "plan_updates:security:03:00:never" in harness.fakes.calls


def test_console_overlay_is_updated_with_explicit_choices(harness: Harness) -> None:
    harness.first_run_script()
    overlay = harness.root / "etc/local-ai/updates.yaml"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text("updates:\n  mode: notify\n  schedule: '02:00'\n", encoding="utf-8")
    harness.run(updates="off")
    calls = harness.fakes.calls
    # the console's schedule is kept, the explicit mode wins over the overlay
    assert "plan_updates:off:02:00:never" in calls
    assert "save_overlay:off" in calls
    assert "Automatic updates: off" in _output(harness)


def test_overlay_kept_without_explicit_choice(harness: Harness) -> None:
    harness.first_run_script()
    overlay = harness.root / "etc/local-ai/updates.yaml"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text("updates:\n  mode: notify\n", encoding="utf-8")
    harness.run()
    assert "plan_updates:notify:03:00:never" in harness.fakes.calls
    assert not any(c.startswith("save_overlay") for c in harness.fakes.calls)


def test_update_problems_are_warnings(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.update_problems = ["local-ai-update.timer is not enabled"]
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK
    assert "updates: local-ai-update.timer is not enabled" in report.warnings


def test_updates_module_absent_ignores_the_options(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.missing.add(UPDATES_MODULE)
    report = harness.run(updates="all")
    assert any("--updates/--update-time/--reboot-policy ignored" in w for w in report.warnings)
    assert not any(c.startswith("plan_updates") for c in harness.fakes.calls)


def test_interactive_updates_question(harness: Harness) -> None:
    harness.first_run_script()
    _report, asked = _interactive(harness, {"Automatic updates": "notify"})
    assert "Automatic updates [security]: " in asked
    assert _config(harness)["updates"]["mode"] == "notify"
    assert "plan_updates:notify:03:00:never" in harness.fakes.calls


def test_interactive_questions_come_after_language_and_smtp(harness: Harness) -> None:
    harness.first_run_script()
    _report, asked = _interactive(harness, {})
    prompts = ("Default language", "Time zone", "NTP servers", "Automatic updates")
    order = [next(i for i, q in enumerate(asked) if q.startswith(p)) for p in prompts]
    assert order == sorted(order)
