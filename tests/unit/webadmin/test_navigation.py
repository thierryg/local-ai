"""Grouped sidebar registry (webadmin/navigation.py)."""

from __future__ import annotations

import pytest

from local_ai_infra.webadmin import navigation


def test_builtin_groups_are_ordered_and_contain_pages() -> None:
    groups = list(navigation.SIDEBAR)
    keys = [g.key for g in groups]
    assert keys.index("overview") < keys.index("inference") < keys.index("settings")
    overview = next(g for g in groups if g.key == "overview")
    assert overview.items[0].key == "dashboard"
    assert overview.contains("dashboard")
    assert not overview.contains("models")


def test_register_replaces_by_key_and_validates_section() -> None:
    try:
        navigation.register_nav("test-x", "Test X", "/admin/x", section="operations", order=999)
        navigation.register_nav("test-x", "Test X2", "/admin/x2", section="operations", order=999)
        ops = next(g for g in navigation.SIDEBAR if g.key == "operations")
        matches = [i for i in ops.items if i.key == "test-x"]
        assert len(matches) == 1
        assert matches[0].href == "/admin/x2"
    finally:
        navigation.SIDEBAR.unregister("test-x")
    with pytest.raises(ValueError, match="section"):
        navigation.register_nav("bad", "Bad", "/admin/bad", section="nope")
