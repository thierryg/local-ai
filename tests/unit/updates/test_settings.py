"""``updates:`` settings: validation, overlay file, environment."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from local_ai_infra.settings import Settings
from local_ai_infra.settings.updates import UpdatesSettings, dump_overlay, load_updates_settings


def test_defaults() -> None:
    s = UpdatesSettings()
    assert (s.mode, s.schedule, s.hold_gpu_stack, s.hold_kernel, s.reboot, s.notify) == (
        "security",
        "03:00",
        True,
        False,
        "never",
        "on-change",
    )
    assert s.installs
    assert not UpdatesSettings(mode="notify").installs
    assert Settings().updates == s


@pytest.mark.parametrize(
    "data",
    [
        {"mode": "auto"},
        {"schedule": "25:00"},
        {"hold": ["bad name;rm"]},
        {"reboot_window": "3-5"},
        {"max_runtime_minutes": 5},
        {"notify": "never"},
        {"unknown": 1},
    ],
)
def test_invalid(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        UpdatesSettings.model_validate(data)


def test_coercions() -> None:
    assert UpdatesSettings.model_validate({"mode": False}).mode == "off"
    assert UpdatesSettings.model_validate({"schedule": "daily"}).schedule == "03:00"
    assert UpdatesSettings.model_validate({"hold": "pg*, redis*"}).hold == ("pg*", "redis*")


def test_overlay_and_env(tmp_path: Path) -> None:
    (tmp_path / "updates.yaml").write_text(dump_overlay(UpdatesSettings(mode="all", hold=("pg*",))))
    loaded = load_updates_settings(tmp_path, {"notify": "always"}, environ={})
    assert loaded.mode == "all"
    assert loaded.hold == ("pg*",)
    assert loaded.notify == "on-change"  # the console/CLI overlay wins over config.yaml
    (tmp_path / "updates.yaml").write_text("updates:\n  mode: notify\n")
    partial = load_updates_settings(tmp_path, {"notify": "always"}, environ={})
    assert partial.mode == "notify"
    assert partial.notify == "always"
    env = load_updates_settings(tmp_path, {}, environ={"LOCAL_AI__UPDATES__MODE": "notify"})
    assert env.mode == "notify"
