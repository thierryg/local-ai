"""``local-ai uninstall``: component ``updates`` (updates.config.uninstall_updates) and the
console's time bridge unit (component ``web``)."""

from __future__ import annotations

from typing import Any

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.services.uninstall import COMPONENTS, SPECS, Uninstaller, resolve_components
from tests.unit.services.conftest import Harness


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from local_ai_infra.updates import config as updates_config  # noqa: PLC0415

    calls: list[str] = []

    def fake(ctx: AppContext, tx: Transaction) -> list[str]:
        calls.append("uninstall_updates")
        return ["removed local-ai-update.timer", "re-enabled dnf-automatic.timer"]

    monkeypatch.setattr(updates_config, "uninstall_updates", fake)
    return calls


def _run(h: Harness, *components: str) -> Any:
    return Uninstaller(h.make_ctx(), tuning_revert=lambda ctx, tx: []).run(list(components))


def test_updates_component_order() -> None:
    assert COMPONENTS.index("security") < COMPONENTS.index("updates") < COMPONENTS.index("web")
    assert "updates" in resolve_components(["all"])


def test_updates_removed_and_native_timers_restored(harness: Harness, recorded: list[str]) -> None:
    timer = harness.root / "etc/systemd/system/local-ai-update.timer"
    timer.parent.mkdir(parents=True, exist_ok=True)
    timer.write_text("[Timer]\n", encoding="utf-8")
    report = _run(harness, "updates")
    assert recorded == ["uninstall_updates"]
    step = next(s for s in report.steps if s.kind == "updates")
    assert step.action == "remove"
    assert "restored" in step.detail
    assert report.removed == 1
    kept = [s.target for s in report.steps if s.kind == "keep"]
    assert any("var/lib/local-ai/updates" in k for k in kept)  # history kept


def test_nothing_installed_no_updates_step(harness: Harness, recorded: list[str]) -> None:
    report = _run(harness, "updates")
    assert recorded == []
    assert not any(s.kind == "updates" for s in report.steps)


def test_time_bridge_unit_belongs_to_the_console() -> None:
    web = SPECS["web"]
    assert "local-ai-time-apply.service" in web.units
    assert any(k.startswith("/var/lib/local-ai-time") for k in web.kept)
    assert "/etc/local-ai/updates.yaml" in SPECS["updates"].config


def test_web_uninstall_removes_the_public_local_ca(harness: Harness) -> None:
    from local_ai_infra.services.localca import local_ca_path  # noqa: PLC0415

    ca = local_ca_path(harness.make_ctx().paths)
    ca.parent.mkdir(parents=True, exist_ok=True)
    ca.write_text("-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n")
    dry = harness.make_ctx(dry_run=True)
    harness.runner.dry_run = True
    report = Uninstaller(dry, tuning_revert=lambda ctx, tx: []).run(["web"])
    assert any(s.kind == "localca" for s in report.steps)
    assert ca.exists()  # dry run: kept
    harness.runner.dry_run = False
    report = _run(harness, "web")
    assert not ca.exists()
    assert not ca.parent.exists()  # empty public directory removed too
    assert any(s.kind == "localca" and s.action == "remove" for s in report.steps)
