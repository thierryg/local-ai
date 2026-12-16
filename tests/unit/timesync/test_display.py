"""display_timezone (stat-cached, no command) and the header badge."""

from __future__ import annotations

import datetime as dt

from jinja2 import Environment

from local_ai_infra.core.context import AppContext
from local_ai_infra.timesync import display, display_timezone, time_badge
from tests.unit.timesync.conftest import Host, debian_timesyncd


def test_display_timezone_sources(host: Host, ctx: AppContext) -> None:
    assert display_timezone(ctx).key == "UTC"  # nothing known
    host.link("/etc/localtime", "/usr/share/zoneinfo/Asia/Tokyo")
    assert display_timezone(ctx).key == "Asia/Tokyo"  # host
    host.write("/etc/local-ai/config.yaml", "time:\n  timezone: Europe/Paris\n")
    assert display_timezone(ctx).key == "Europe/Paris"  # configured wins
    host.write("/etc/local-ai/config.yaml", "time:\n  timezone: America/New_York\n")
    assert display_timezone(ctx).key == "America/New_York"  # cache follows the file
    host.write("/etc/local-ai/config.yaml", "time:\n  timezone: Not/AZone\n")
    assert display_timezone(ctx).key == "Asia/Tokyo"  # invalid value ignored
    assert host.runner.calls == []  # never runs a command


def test_badge(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    now = dt.datetime(2026, 12, 15, 18, 5, tzinfo=dt.UTC)
    host.link("/etc/localtime", "/usr/share/zoneinfo/Europe/Paris")
    badge = time_badge(ctx, now=now)
    assert badge == {
        "time": "19:05",
        "date": "2026-12-15",
        "iso": "2026-12-15T18:05:00Z",
        "zone": "Europe/Paris",
        "abbreviation": "CET",
        "utc_offset": "+01:00",
        "sync": "ok",
    }
    calls = len(host.runner.calls)
    time_badge(ctx, now=now)
    assert len(host.runner.calls) == calls  # sync state cached
    chat = time_badge(ctx, now=now, chat=True)
    assert "sync" not in chat
    env = Environment(autoescape=True)
    display.install_template_globals(env, ctx, chat=True)
    assert env.globals["time_badge"]()["zone"] == "Europe/Paris"  # type: ignore[operator]
