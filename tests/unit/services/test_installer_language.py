"""Installer default UI language: ``--language``, ``--chat-language``, question, summary.

``web.default_language`` / ``chat.default_language`` and :mod:`local_ai_infra.i18n` may land
after this code: the tests that write the settings are skipped until the fields exist; the
option validation falls back to FALLBACK_LANGUAGES (the twelve BCP 47 tags of the registry).
"""

from __future__ import annotations

import sys
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from local_ai_infra.cli import install as install_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.services import installer
from local_ai_infra.services.installer import (
    Installer,
    InstallOptions,
    available_languages,
    system_language,
)
from tests.unit.services.conftest import Harness

needs_fields = pytest.mark.skipif(
    not installer._has_language_fields(),
    reason="web.default_language / chat.default_language not in the settings yet",
)


def _config(h: Harness) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((h.root / "etc/local-ai/config.yaml").read_text())
    return data


def _output(h: Harness) -> str:
    text: str = h.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    return text


def _interactive(h: Harness, answers: list[str], **options: Any) -> Any:
    replies = iter(answers)
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        return next(replies, "")

    options.setdefault("health_timeout", 0.0)
    ctx = h.make_ctx(interactive=True)
    Installer(ctx, InstallOptions(**options), sleep=lambda _s: None, ask=ask).run()
    return asked


@pytest.fixture
def no_i18n(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "local_ai_infra.i18n", None)  # import -> ImportError


# -- registry and validation ------------------------------------------------------------------


def test_fallback_languages_without_the_registry(no_i18n: None) -> None:
    codes, names = available_languages()
    assert codes == ("en", "fr", "es", "pt", "it", "nl", "de", "zh-Hant", "ru", "ja", "ko", "id")
    assert names["fr"] == "Français"
    assert names["zh-Hant"] == "繁體中文"
    assert set(names) == set(codes)
    InstallOptions(language="fr", chat_language="en")
    with pytest.raises(UsageError, match="--language must be one of en, fr, es"):
        InstallOptions(language="xx")
    with pytest.raises(UsageError, match="--chat-language must be one of"):
        InstallOptions(chat_language="klingon")


def test_registry_used_when_present() -> None:
    codes, names = available_languages()
    assert "en" in codes
    assert all(code in names for code in codes) or names == {}


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"LANG": "fr_FR.UTF-8"}, "fr"),
        ({"LC_ALL": "en_US.UTF-8", "LANG": "fr_FR.UTF-8"}, "en"),
        ({"LC_MESSAGES": "fr_CA@euro"}, "fr"),
        ({"LANG": "de_DE.UTF-8"}, None),
        ({"LANG": "C.UTF-8"}, None),
        ({}, None),
    ],
)
def test_system_language(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: str | None
) -> None:
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(var, raising=False)
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    assert system_language(("en", "fr")) == expected


def test_invalid_language_exits_2(app_ctx: AppContext) -> None:
    result = CliRunner().invoke(install_cli.app, ["--language", "xx"], obj=app_ctx)
    assert result.exit_code == 2, result.output


# -- settings (once web.default_language / chat.default_language exist) ------------------------


@pytest.mark.skipif(installer._has_language_fields(), reason="fields present")
def test_option_ignored_with_a_warning_without_the_fields(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(language="fr")
    assert any("--language/--chat-language ignored" in w for w in report.warnings)
    assert "default_language" not in _config(harness).get("web", {})


@needs_fields
def test_option_sets_both_defaults(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(language="fr")
    config = _config(harness)
    assert config["web"]["default_language"] == "fr"
    assert config["chat"]["default_language"] == "fr"
    assert "Default language: Français (each user can change it in their account)" in _output(
        harness
    )


@needs_fields
def test_chat_language_overrides_the_chat(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(language="fr", chat_language="en")
    config = _config(harness)
    assert config["web"]["default_language"] == "fr"
    assert config["chat"].get("default_language", "en") == "en"  # default: omitted
    assert "(chat: English)" in _output(harness)


@needs_fields
def test_non_interactive_default_is_english(harness: Harness) -> None:
    harness.first_run_script()
    harness.run()
    assert "default_language" not in _config(harness).get("web", {})  # default omitted
    assert "Default language: English" in _output(harness)


@needs_fields
def test_rerun_keeps_the_configured_language(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(language="fr")
    harness.first_run_script()
    harness.run()
    assert _config(harness)["web"]["default_language"] == "fr"


@needs_fields
def test_question_lists_native_names_and_offers_the_locale(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "fr_FR.UTF-8")
    harness.first_run_script()
    asked = _interactive(harness, [])
    question = next(q for q in asked if q.startswith("Default language"))
    assert question == "Default language [Français]: "
    assert "1) Français (fr)" in _output(harness)
    assert _config(harness)["web"]["default_language"] == "fr"


@needs_fields
def test_option_skips_the_question(harness: Harness) -> None:
    harness.first_run_script()
    asked = _interactive(harness, [], language="en")
    assert not any(q.startswith("Default language") for q in asked)
