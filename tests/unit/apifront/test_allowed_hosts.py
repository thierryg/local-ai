"""Allowed Host names of the API front are re-read when an unknown name arrives."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from local_ai_infra.apifront.app import HOSTS_RELOAD_INTERVAL, FrontState


def _state(loader: Any) -> FrontState:
    # Only the host fields are exercised: bypass __init__/__post_init__ (limiters, routes).
    state = FrontState.__new__(FrontState)
    state.allowed_hosts = frozenset({"localhost", "127.0.0.1", "::1"})
    state.hosts_loader = loader
    state.hosts_checked = 0.0
    return state


def test_console_domain_written_after_start_is_learned() -> None:
    """Installer order: API front started before web.yaml held 172.16.0.6 -> 400 for LAN."""
    names = {"value": frozenset({"localhost"})}
    calls = SimpleNamespace(n=0)

    def loader() -> frozenset[str]:
        calls.n += 1
        return names["value"]

    state = _state(loader)
    assert state.host_allowed("localhost")
    assert calls.n == 0  # known names never trigger a read
    t = 1000.0
    assert not state.host_allowed("172.16.0.6", now=t)  # not configured yet
    names["value"] = frozenset({"localhost", "172.16.0.6"})
    assert not state.host_allowed("172.16.0.6", now=t + 1)  # rate limited
    assert calls.n == 1
    assert state.host_allowed("172.16.0.6", now=t + HOSTS_RELOAD_INTERVAL + 1)
    assert calls.n == 2


def test_unreadable_settings_keep_the_known_names() -> None:
    def broken() -> frozenset[str]:
        raise OSError("permission denied")

    state = _state(broken)
    assert not state.host_allowed("evil.example", now=100.0)
    assert state.host_allowed("127.0.0.1", now=200.0)


def test_without_loader_nothing_is_reread() -> None:
    state = _state(None)
    assert not state.host_allowed("172.16.0.6", now=100.0)
