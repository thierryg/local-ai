"""``time:`` settings validation (zone allow-list, server syntax)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from pydantic import ValidationError

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings import load_settings
from local_ai_infra.settings.time import (
    MAX_SERVERS,
    NtpSettings,
    TimeSettings,
    validate_server,
)
from local_ai_infra.timesync.zones import (
    format_offset,
    grouped_zones,
    is_valid_zone,
    list_zones,
    zone_details,
)


def test_defaults() -> None:
    settings = load_settings(environ={})
    assert settings.time.timezone is None
    assert settings.time.ntp.enabled is True
    assert settings.time.ntp.servers == ()
    assert settings.time.ntp.client == "auto"
    assert settings.time.ntp.max_offset_ms == 100
    assert settings.time.display == "server"


def test_from_file_and_env(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "time:\n  timezone: Europe/Paris\n  ntp:\n    servers: [NTP1.Example.org., 192.0.2.1]\n"
    )
    settings = load_settings(config, environ={"LOCAL_AI__TIME__DISPLAY": "browser"})
    assert settings.time.timezone == "Europe/Paris"
    assert settings.time.ntp.servers == ("ntp1.example.org", "192.0.2.1")
    assert settings.time.display == "browser"


@pytest.mark.parametrize(
    "zone",
    [
        "Mars/Olympus",
        "../../etc/passwd",
        "/etc/localtime",
        "Europe/Paris\n",
        "Europe/../UTC",
        "",
        "x" * 200,
    ],
)
def test_bad_zone(zone: str) -> None:
    if zone == "":
        assert TimeSettings(timezone=zone).timezone is None  # empty = keep
        return
    with pytest.raises(ValidationError, match="unknown time zone"):
        TimeSettings(timezone=zone)


def test_bad_zone_in_config(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("time:\n  timezone: Nowhere/City\n")
    with pytest.raises(ConfigError, match=r"time\.timezone"):
        load_settings(config, environ={})


@pytest.mark.parametrize(
    "server",
    [
        "a b",
        "ntp.example.org\nallow all",
        "-bad.example",
        "exa_mple.org",
        "1.2.3",
        "fe80::1%eth0",
        "x" * 254,
        "",
        "server;reboot",
    ],
)
def test_bad_server(server: str) -> None:
    with pytest.raises(ValueError, match="invalid NTP server"):
        validate_server(server)


def test_servers_normalized_and_bounded() -> None:
    assert NtpSettings(servers="a.example.org, b.example.org a.example.org").servers == (
        "a.example.org",
        "b.example.org",
    )
    assert NtpSettings(servers=["2001:DB8::1"]).servers == ("2001:db8::1",)
    with pytest.raises(ValidationError, match="at most"):
        NtpSettings(servers=[f"n{i}.example.org" for i in range(MAX_SERVERS + 1)])
    with pytest.raises(ValidationError):
        NtpSettings(client="ntpd")
    with pytest.raises(ValidationError):
        NtpSettings(max_offset_ms=0)
    with pytest.raises(ValidationError):
        TimeSettings(display="local")


def test_zone_helpers() -> None:
    assert is_valid_zone("Europe/Paris")
    assert is_valid_zone("UTC")
    assert not is_valid_zone("../UTC")
    assert "Europe/Paris" in list_zones("paris")
    assert "America/New_York" in list_zones("new york")
    assert "US/Eastern" not in list_zones()
    assert "US/Eastern" in list_zones(include_all=True)
    groups = dict(grouped_zones())
    assert groups["UTC"] == ["UTC"]
    assert "Europe/Paris" in groups["Europe"]
    assert grouped_zones("no-such-zone") == []
    summer = dt.datetime(2026, 7, 1, 12, tzinfo=dt.UTC)
    winter = dt.datetime(2026, 12, 15, 12, tzinfo=dt.UTC)
    assert zone_details("Europe/Paris", summer)["utc_offset"] == "+02:00"
    assert zone_details("Europe/Paris", summer)["dst"] is True
    paris = zone_details("Europe/Paris", winter)
    assert (paris["abbreviation"], paris["dst"], paris["local_time"]) == (
        "CET",
        False,
        "2026-12-15 13:00:00",
    )
    assert zone_details("Asia/Kolkata", winter)["utc_offset"] == "+05:30"
    assert zone_details("America/St_Johns", winter)["utc_offset"] == "-03:30"
    assert zone_details("Nowhere/City", winter)["name"] == "UTC"
    assert format_offset(None) == "+00:00"
