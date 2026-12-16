"""Installer, uninstall and backup of the model/component update units
(``components/timer.py``), and the console's polkit rule for the privilege bridges."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from local_ai_infra.components import timer
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.services.uninstall import COMPONENTS, SPECS, Uninstaller
from local_ai_infra.webadmin import units
from tests.unit.services.conftest import Harness
from tests.unit.services.test_backup import ctx, make, members

__all__ = ["ctx"]  # pytest fixture re-exported

COMPONENT_UNITS = (
    "local-ai-component-check.timer",
    "local-ai-component-check.service",
    "local-ai-component-update.service",
)


def test_units_installed_after_the_scan_timer_before_updates(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK, report.warnings
    calls = harness.fakes.calls
    assert "install_units" in calls
    assert calls.index("install_units") < calls.index("apply_updates_config")
    assert report.components["component-check"] == "enabled"


def test_absent_module_is_not_an_error(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.missing.add("local_ai_infra.components.timer")
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK
    assert "install_units" not in harness.fakes.calls


def test_reviewed_model_revision_is_honored(harness: Harness) -> None:
    harness.first_run_script()
    config = harness.root / "etc/local-ai/config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    rev = "a" * 40
    config.write_text(
        yaml.safe_dump({"components": {"model_revisions": {"tiny-model": rev}}}),
        encoding="utf-8",
    )
    # an existing configuration written by hand: --force adopts it (keeps its values)
    report = harness.run(ctx=harness.make_ctx(force=True), models=("tiny-model",))
    assert report.exit_code is ExitCode.OK, report.warnings
    assert f"install_model_revision:{rev}" in harness.fakes.calls


def test_no_revision_kwarg_without_a_pin(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    assert not any(c.startswith("install_model_revision") for c in harness.fakes.calls)


def test_uninstall_removes_units_and_keeps_history(harness: Harness) -> None:
    assert COMPONENTS.index("updates") < COMPONENTS.index("components") < COMPONENTS.index("web")
    spec = SPECS["components"]
    assert set(spec.units) == set(COMPONENT_UNITS)
    assert any("updates.json" in k for k in spec.kept)
    ctx = harness.make_ctx()
    with Transaction(ctx.paths, ctx.console, ctx.cmd, name="test", dry_run=False) as tx:
        timer.install_units(ctx, tx)  # managed files, as written by the installer
    unit_dir = harness.root / "etc/systemd/system"
    assert all((unit_dir / n).exists() for n in COMPONENT_UNITS)
    history = harness.root / "var/lib/local-ai/components/updates.json"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text("[]\n")
    Uninstaller(ctx, tuning_revert=lambda ctx, tx: []).run(["components"])
    assert not any((unit_dir / n).exists() for n in COMPONENT_UNITS)
    assert history.exists()


def test_backup_includes_history_not_console_requests(ctx: AppContext) -> None:
    root: Path = ctx.paths.root
    for rel in (
        "var/lib/local-ai/components/updates.json",
        "var/lib/local-ai/web/component-requests/request.json",
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
    names = members(make(ctx))
    assert "var/lib/local-ai/components/updates.json" in names
    assert "var/lib/local-ai/web/component-requests/request.json" not in names


def _polkit_regex() -> re.Pattern[str]:
    rule = units.polkit_rule("local-ai")
    pattern = re.search(r"/\^(local-ai-.+?\$)/", rule)
    assert pattern is not None
    return re.compile("^" + pattern.group(1).replace("\\\\", "\\"))


@pytest.mark.parametrize(
    "unit",
    [
        "local-ai-component-update.service",
        "local-ai-update.service",
        "local-ai-update-config.service",
        "local-ai-time-apply.service",
    ],
)
def test_console_may_start_the_bridge_units(unit: str) -> None:
    assert _polkit_regex().match(unit)
    assert unit not in (units.WEB_UNIT, units.CADDY_UNIT)
    assert (Path(__file__).parents[3] / "systemd" / unit).is_file()


def test_polkit_rule_does_not_cover_timers_or_the_console() -> None:
    regex = _polkit_regex()
    assert not regex.match("local-ai-update.timer")
    rule = units.polkit_rule("local-ai")
    assert f'unit !== "{units.WEB_UNIT}"' in rule
    assert f'unit !== "{units.CADDY_UNIT}"' in rule
