"""Privilege bridge of the console: request validation, root apply, unit and polkit rule."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError
from local_ai_infra.timesync import bridge
from local_ai_infra.webadmin import units
from tests.unit.timesync.conftest import Host, debian_timesyncd

REPO = Path(__file__).resolve().parents[3]
NOW = 1_800_000_000.0


def body(**kw: object) -> bytes:
    data: dict[str, object] = {"id": "0123456789abcdef", "actor": "admin", "created": NOW}
    data.update(kw)
    return json.dumps(data).encode()


def test_valid_requests() -> None:
    req = bridge.parse_request(body(timezone="Europe/Paris"), now=NOW)
    assert (req["timezone"], req["servers"], req["default"]) == ("Europe/Paris", None, False)
    req = bridge.parse_request(body(servers=["NTP1.example.org", "192.0.2.1"]), now=NOW)
    assert req["servers"] == ["ntp1.example.org", "192.0.2.1"]
    req = bridge.parse_request(body(default=True, actor="ad min\n<x>"), now=NOW)
    assert req["default"] is True
    assert req["actor"] == "ad?min??x?"


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (body(timezone="../../../etc/shadow"), "unknown time zone"),
        (body(timezone="/etc/localtime"), "unknown time zone"),
        (body(timezone="Mars/Olympus"), "unknown time zone"),
        (body(timezone=["Europe/Paris"]), "IANA name"),
        (body(servers=["a.example\nallow 0/0"]), "invalid NTP server"),
        (body(servers="a.example"), "list"),
        (body(servers=[f"n{i}.example" for i in range(17)]), "at most"),
        (body(servers=["a.example"], default=True), "mutually exclusive"),
        (body(servers=[]), "at least one"),
        (body(), "nothing to change"),
        (body(timezone="UTC", command="rm -rf /"), "unknown keys"),
        (body(timezone="UTC", id="../x"), "invalid id"),
        (body(timezone="UTC", created=NOW - 3600), "expired"),
        (body(timezone="UTC", created=NOW + 3600), "future"),
        (body(timezone="UTC", default="yes"), "true or false"),
        (b"[]", "object expected"),
        (b"{not json", "invalid JSON"),
        (b"{" + b" " * bridge.MAX_REQUEST_BYTES + b"}", "too large"),
    ],
)
def test_invalid_requests(payload: bytes, message: str) -> None:
    with pytest.raises(UsageError, match=message):
        bridge.parse_request(payload, now=NOW)


def test_read_untrusted_refuses_symlinks_and_big_files(tmp_path: Path) -> None:
    target = tmp_path / "secret"
    target.write_text("x")
    link = tmp_path / "request.json"
    os.symlink(target, link)
    with pytest.raises(UsageError, match="refused"):
        bridge.read_untrusted(link)
    link.unlink()
    link.write_bytes(b"x" * (bridge.MAX_REQUEST_BYTES + 1))
    with pytest.raises(UsageError, match="at most"):
        bridge.read_untrusted(link)
    (tmp_path / "dir.json").mkdir()
    with pytest.raises(UsageError):
        bridge.read_untrusted(tmp_path / "dir.json")
    with pytest.raises(UsageError, match="missing"):
        bridge.read_untrusted(tmp_path / "absent.json")


def test_submit_apply_follow(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    requests = bridge.TimeRequests(ctx, sleep=lambda _s: None, timeout=1)
    rid = requests.submit("admin", timezone="Asia/Tokyo")
    req_file = bridge.request_dir(ctx) / "request.json"
    assert oct(req_file.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(UsageError, match="pending"):
        requests.submit("admin", timezone="UTC")
    with pytest.raises(UsageError, match="unknown time zone"):
        bridge.TimeRequests(ctx).submit("admin", timezone="../x")
    requests.start()
    assert ("systemctl", "start", "--no-block", bridge.TIME_APPLY_UNIT) in host.runner.calls

    result = bridge.apply_request(ctx, sleep=lambda _s: None, sync_timeout=0)
    assert result["ok"] is True
    assert result["id"] == rid
    assert not req_file.exists()  # consumed
    assert ("timedatectl", "set-timezone", "Asia/Tokyo") in host.runner.calls
    lines: list[str] = []
    followed = requests.follow(rid, lines.append, lambda: False)
    assert followed["ok"] is True
    assert any("request" in line and "Asia/Tokyo" in line for line in lines)


def test_apply_request_failure_is_reported(host: Host, ctx: AppContext) -> None:
    debian_timesyncd(host)
    host.unit("systemd-timesyncd.service").unit("ntpd.service", active=True, enabled=True)
    rid = bridge.TimeRequests(ctx).submit("admin", servers=["ntp1.example.org"])
    result = bridge.apply_request(ctx, sleep=lambda _s: None, sync_timeout=0)
    assert result["ok"] is False
    assert "ntpd is active" in result["error"]
    saved = json.loads((bridge.result_dir(ctx) / f"request-{rid}.json").read_text())
    assert saved["ok"] is False
    assert "FAILED" in (bridge.result_dir(ctx) / f"request-{rid}.log").read_text()


def test_apply_request_without_request(ctx: AppContext) -> None:
    with pytest.raises(UsageError, match="missing"):
        bridge.apply_request(ctx)


def test_follow_timeout_and_cancel(ctx: AppContext) -> None:
    requests = bridge.TimeRequests(ctx, sleep=lambda _s: None, timeout=0)
    with pytest.raises(Exception, match="no result"):
        requests.follow("0123456789abcdef", lambda _l: None, lambda: False)
    with pytest.raises(UsageError, match="stopped following"):
        requests.follow("0123456789abcdef", lambda _l: None, lambda: True)


def test_unit_reference_file_and_polkit_rule() -> None:
    text = bridge.time_apply_unit()
    assert (REPO / "systemd" / bridge.TIME_APPLY_UNIT).read_text() == text
    for directive in (
        "Type=oneshot",
        "User=root",
        "NoNewPrivileges=yes",
        "ProtectSystem=true",
        "ProtectClock=yes",
        "StateDirectory=local-ai-time",
        "time apply-request",
    ):
        assert directive in text, directive
    # The existing polkit rule already lets the console start it (no rule change needed).
    rule = units.polkit_rule("local-ai")
    pattern = re.search(r"/\^(local-ai-.+?\$)/", rule)
    assert pattern is not None
    regex = "^" + pattern.group(1).replace("\\\\", "\\")
    assert re.match(regex, bridge.TIME_APPLY_UNIT)
    assert bridge.TIME_APPLY_UNIT not in (units.WEB_UNIT, units.CADDY_UNIT)
    assert 'verb === "start"' in rule


def test_web_setup_installs_the_unit() -> None:
    source = (REPO / "src/local_ai_infra/webadmin/setup.py").read_text()
    assert "(TIME_APPLY_UNIT, time_apply_unit(python=sys.executable))" in source


def test_request_age_uses_wall_clock() -> None:
    assert bridge.parse_request(body(timezone="UTC", created=time.time()), now=time.time())
