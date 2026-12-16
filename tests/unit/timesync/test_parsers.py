"""Parsers of timedatectl / chronyc / ntpq output (fixtures: tests/fixtures/time/).

timedatectl fixtures were captured on Ubuntu 24.04 (systemd 255); the chronyc and ntpq ones
reproduce the documented formats of chrony 4.x and ntpsec 1.2 with documentation addresses.
"""

from __future__ import annotations

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.timesync import parsers
from local_ai_infra.timesync.config import (
    chrony_layout,
    render_chrony,
    render_timesyncd,
    with_include,
)
from tests.unit.timesync.conftest import Host, fixture


def test_timedatectl_show() -> None:
    synced = parsers.parse_kv(fixture("timedatectl-show-synced.txt"))
    assert synced["Timezone"] == "Europe/Paris"
    assert parsers.yes_no(synced["NTPSynchronized"]) is True
    assert parsers.yes_no(synced["LocalRTC"]) is False
    unsynced = parsers.parse_kv(fixture("timedatectl-show-unsynced.txt"))
    assert parsers.yes_no(unsynced["NTPSynchronized"]) is False
    assert parsers.yes_no(unsynced["LocalRTC"]) is True
    assert parsers.yes_no("maybe") is None
    assert parsers.yes_no(None) is None


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("-312us", -312e-6),
        ("+4.720ms", 4.72e-3),
        ("34min 8s", 2048.0),
        ("5s", 5.0),
        ("2ns", 2e-9),
        ("1h", 3600.0),
        ("", None),
        ("n/a", None),
    ],
)
def test_parse_duration(text: str, seconds: float | None) -> None:
    value = parsers.parse_duration(text)
    if seconds is None:
        assert value is None
    else:
        assert value == pytest.approx(seconds)


def test_timesync_status() -> None:
    synced = parsers.parse_timesync_status(fixture("timesync-status-synced.txt"))
    assert synced.offset_ms == pytest.approx(4.72)
    assert synced.stratum == 2
    assert synced.source == "ntp.ubuntu.com (2620:2d:4000:1::41)"
    assert synced.poll_s == pytest.approx(2048.0)
    assert synced.synchronized is None  # from NTPSynchronized, combined by the caller
    unsynced = parsers.parse_timesync_status(fixture("timesync-status-unsynced.txt"))
    assert unsynced.source is None
    assert unsynced.offset_ms is None
    assert unsynced.stratum is None


def test_chronyc_tracking() -> None:
    synced = parsers.parse_chronyc_tracking(fixture("chronyc-tracking-synced.txt"))
    assert synced.synchronized is True
    assert synced.offset_ms == pytest.approx(0.012345)  # "fast" = local clock ahead
    assert synced.stratum == 3
    assert synced.source == "192.0.2.1"
    assert synced.last_sync is not None
    assert synced.leap == "Normal"
    unsynced = parsers.parse_chronyc_tracking(fixture("chronyc-tracking-unsynced.txt"))
    assert unsynced.synchronized is False
    assert unsynced.source is None
    assert unsynced.offset_ms is None
    assert unsynced.last_sync is None
    assert parsers.parse_chronyc_tracking("").synchronized is None
    slow = fixture("chronyc-tracking-synced.txt").replace("fast", "slow")
    assert parsers.parse_chronyc_tracking(slow).offset_ms == pytest.approx(-0.012345)


def test_chronyc_sources() -> None:
    sources = parsers.parse_chronyc_sources(fixture("chronyc-sources-synced.txt"))
    assert [s.address for s in sources] == [
        "192.0.2.1",
        "198.51.100.20",
        "203.0.113.5",
        "203.0.113.6",
    ]
    assert [s.selected for s in sources] == [True, False, False, False]
    assert sources[1].offset_ms == pytest.approx(-1.234)
    assert sources[2].offset_ms == pytest.approx(2.032)
    unsynced = parsers.parse_chronyc_sources(fixture("chronyc-sources-unsynced.txt"))
    assert len(unsynced) == 2
    assert not any(s.selected for s in unsynced)


def test_ntpq_peers() -> None:
    synced = parsers.parse_ntpq_peers(fixture("ntpq-peers-synced.txt"), now=1000.0)
    assert synced.synchronized is True
    assert synced.source == "192.0.2.10"
    assert synced.stratum == 1
    assert synced.offset_ms == pytest.approx(0.567)
    assert synced.last_sync == pytest.approx(967.0)
    assert len(synced.sources) == 3
    unsynced = parsers.parse_ntpq_peers(fixture("ntpq-peers-unsynced.txt"))
    assert unsynced.synchronized is False
    assert parsers.parse_ntpq_peers("").synchronized is None  # no client output


def test_chrony_conf_directives_and_layout(host: Host, app_ctx: AppContext) -> None:
    debian = parsers.parse_chrony_conf(fixture("chrony-debian.conf"))
    assert debian.confdirs == ["/etc/chrony/conf.d"]
    assert "/etc/chrony/sources.d" in debian.sourcedirs
    assert debian.servers == ["2.debian.pool.ntp.org"]
    suse = parsers.parse_chrony_conf(fixture("chrony-suse.conf"))
    assert suse.includes == ["/etc/chrony.d/*.conf"]
    assert suse.servers == []  # "!" starts a comment

    host.write("/etc/chrony/chrony.conf", fixture("chrony-debian.conf"))
    layout = chrony_layout(app_ctx, "debian")
    assert (layout.dropin, layout.include_needed) == ("/etc/chrony/conf.d/local-ai.conf", False)
    host.path("/etc/chrony/chrony.conf").unlink()
    host.write("/etc/chrony.conf", fixture("chrony-suse.conf"))
    layout = chrony_layout(app_ctx, "suse")
    assert (layout.dropin, layout.include_needed) == ("/etc/chrony.d/local-ai.conf", False)
    host.write("/etc/chrony.conf", fixture("chrony-el.conf"))
    layout = chrony_layout(app_ctx, "redhat")
    assert (layout.dropin, layout.include_needed) == ("/etc/chrony.d/local-ai.conf", True)
    host.path("/etc/chrony.conf").unlink()
    assert chrony_layout(app_ctx, "debian").conf_exists is False


def test_renderers_and_include() -> None:
    assert render_timesyncd(("ntp1.example.org", "192.0.2.5")).endswith(
        "[Time]\nNTP=\nNTP=ntp1.example.org 192.0.2.5\n"
    )
    assert "NTP=" not in render_timesyncd(())
    assert "server ntp1.example.org iburst\n" in render_chrony(("ntp1.example.org",))
    assert not [ln for ln in render_chrony(()).splitlines() if not ln.startswith("#")]
    with pytest.raises(ValueError, match="invalid NTP server"):
        render_chrony(("a.example\nallow all",))
    text = fixture("chrony-el.conf")
    once = with_include(text, "/etc/chrony.d/local-ai.conf")
    assert once.startswith(text)
    assert once.endswith("include /etc/chrony.d/local-ai.conf\n")
    assert with_include(once, "/etc/chrony.d/local-ai.conf") == once
