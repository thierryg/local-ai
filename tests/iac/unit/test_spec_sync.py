"""Ansible argument-spec choices kept in sync with the tool's registries."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
ROLES = ROOT / "ansible/collections/ansible_collections/localai/infra/roles"
CONFIG_SPECS = ROLES / "config/meta/argument_specs.yml"
LANGUAGE_VARS = ("localai_web_default_language", "localai_chat_default_language")


def _choices(name: str) -> tuple[str, ...]:
    options = yaml.safe_load(CONFIG_SPECS.read_text(encoding="utf-8"))["argument_specs"]["main"][
        "options"
    ]
    return tuple(str(c) for c in options[name]["choices"] if c != "")


@pytest.mark.parametrize("name", LANGUAGE_VARS)
def test_language_choices_match_the_installer_fallback(name: str) -> None:
    installer = pytest.importorskip("local_ai_infra.services.installer")
    assert _choices(name) == installer.FALLBACK_LANGUAGES


@pytest.mark.parametrize("name", LANGUAGE_VARS)
def test_language_choices_match_the_registry(name: str) -> None:
    try:
        i18n = importlib.import_module("local_ai_infra.i18n")
    except ImportError:
        pytest.skip("local_ai_infra.i18n not available yet")
    assert set(_choices(name)) == set(i18n.AVAILABLE_LANGUAGES)
