"""Console page "Date & time" and /admin/api/time: auth, CSRF, validation, jobs, audit."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_infra.timesync import bridge
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.jobs import JobHandle
from local_ai_infra.webadmin.time_view import HostTimePort, parse_servers
from tests.unit.webadmin.conftest import audit_lines, csrf_of, page_csrf


class FakePort:
    """Real status of the (fake) host, recorded changes."""

    def __init__(self, state: WebState) -> None:
        self.host = HostTimePort(state.ctx)
        self.applied: list[tuple[str, dict[str, Any]]] = []

    def status(self, *, force: bool = False) -> dict[str, Any]:
        return self.host.status(force=force)

    def apply(self, job: JobHandle, actor: str, **change: Any) -> None:
        self.applied.append((actor, change))
        job.log("applied")


@pytest.fixture
def port(client: TestClient, web_state: WebState) -> FakePort:
    fake = FakePort(web_state)
    client.app.state.time_port = fake  # type: ignore[attr-defined]
    return fake


def test_requires_login(client: TestClient) -> None:
    response = client.get("/admin/time", follow_redirects=False)
    assert response.status_code == 303
    assert "/admin/login" in response.headers["location"]
    assert client.get("/admin/api/time").status_code == 401
    assert (
        client.post("/admin/api/time", json={"timezone": "UTC", "confirm": True}).status_code == 401
    )


def test_page_and_partials(admin_client: TestClient, port: FakePort) -> None:
    page = admin_client.get("/admin/time")
    assert page.status_code == 200, page.text[:2000]
    for text in (
        "Date &amp; time",
        'name="timezone"',
        "<optgroup",
        "Europe/Paris",
        'hx-get="/admin/time/partials/clock"',
        "NTP servers",
    ):
        assert text in page.text, text
    assert 'aria-current="page"' in page.text
    clock = admin_client.get("/admin/time/partials/clock", headers={"hx-request": "true"})
    assert clock.status_code == 200
    assert "UTC" in clock.text
    zones = admin_client.get("/admin/time/partials/zones?filter=paris&timezone=Europe/Paris")
    assert "Europe/Paris" in zones.text
    assert "selected" in zones.text
    assert "America/New_York" not in zones.text
    preview = admin_client.get("/admin/time/partials/preview?timezone=Asia/Kolkata")
    assert "UTC+05:30" in preview.text
    bad = admin_client.get("/admin/time/partials/preview?timezone=../../etc/passwd")
    assert bad.status_code == 200
    assert "Choose a time zone" in bad.text


def test_api_status(admin_client: TestClient, port: FakePort) -> None:
    data = admin_client.get("/admin/api/time").json()
    assert {"timezone", "ntp", "checks", "warnings", "utc_time"} <= set(data)


def test_api_change_needs_csrf_and_confirm(
    admin_client: TestClient, web_state: WebState, port: FakePort
) -> None:
    assert (
        admin_client.post("/admin/api/time", json={"timezone": "UTC", "confirm": True}).status_code
        == 403
    )
    csrf = page_csrf(admin_client, "/admin/time")
    headers = {"X-CSRF-Token": csrf}
    assert (
        admin_client.post("/admin/api/time", json={"timezone": "UTC"}, headers=headers).status_code
        == 400
    )
    bad = admin_client.post(
        "/admin/api/time", headers=headers, json={"timezone": "../../etc/shadow", "confirm": True}
    )
    assert bad.status_code == 400
    assert "unknown time zone" in bad.json()["error"]
    bad = admin_client.post(
        "/admin/api/time",
        headers=headers,
        json={"servers": ["a.example\nallow all"], "confirm": True},
    )
    assert bad.status_code == 400
    extra = admin_client.post(
        "/admin/api/time", headers=headers, json={"timezone": "UTC", "exec": "x", "confirm": True}
    )
    assert extra.status_code == 400
    ok = admin_client.post(
        "/admin/api/time",
        headers=headers,
        json={"timezone": "Asia/Tokyo", "servers": ["ntp1.example.org"], "confirm": True},
    )
    assert ok.status_code == 200, ok.text
    job = web_state.jobs.wait(ok.json()["job"])
    assert job is not None
    assert job.status == "succeeded"
    assert port.applied == [
        ("admin", {"timezone": "Asia/Tokyo", "servers": ["ntp1.example.org"], "default": False})
    ]
    actions = [(a["action"], a["result"]) for a in audit_lines(web_state)]
    assert ("time.change", "rejected") in actions
    assert ("job.time-apply", "submitted") in actions
    assert ("job.time-apply", "succeeded") in actions
    assert ("csrf", "denied") in actions


def test_form_flow_with_confirmation(
    admin_client: TestClient, web_state: WebState, port: FakePort
) -> None:
    csrf = csrf_of(admin_client.get("/admin/time").text)
    confirm = admin_client.post(
        "/admin/time/timezone", data={"csrf_token": csrf, "timezone": "Europe/Berlin"}
    )
    assert confirm.status_code == 200
    assert "Europe/Berlin" in confirm.text
    assert port.applied == []  # nothing before the confirmation
    done = admin_client.post(
        "/admin/time/timezone",
        data={"csrf_token": csrf, "timezone": "Europe/Berlin", "confirmed": "1"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert done.headers["location"].startswith("/admin/jobs/")
    web_state.jobs.wait(done.headers["location"].rsplit("/", 1)[1])
    assert port.applied[-1][1]["timezone"] == "Europe/Berlin"

    bad = admin_client.post(
        "/admin/time/timezone",
        follow_redirects=False,
        data={"csrf_token": csrf, "timezone": "Nowhere/City", "confirmed": "1"},
    )
    assert bad.status_code == 303
    assert bad.headers["location"] == "/admin/time"
    ntp = admin_client.post(
        "/admin/time/ntp",
        data={"csrf_token": csrf, "servers": "ntp1.example.org\n192.0.2.1", "confirmed": "1"},
        follow_redirects=False,
    )
    web_state.jobs.wait(ntp.headers["location"].rsplit("/", 1)[1])
    assert port.applied[-1][1]["servers"] == ["ntp1.example.org", "192.0.2.1"]
    default = admin_client.post(
        "/admin/time/ntp",
        follow_redirects=False,
        data={"csrf_token": csrf, "default": "1", "confirmed": "1"},
    )
    web_state.jobs.wait(default.headers["location"].rsplit("/", 1)[1])
    assert port.applied[-1][1] == {"timezone": None, "servers": None, "default": True}
    assert admin_client.post("/admin/time/ntp", data={"servers": "a.example"}).status_code == 403


def test_host_port_goes_through_the_bridge(web_state: WebState) -> None:
    host = HostTimePort(web_state.ctx)
    host.requests.timeout = 0

    class Job:
        def __init__(self) -> None:
            self.lines: list[str] = []

        def log(self, line: str) -> None:
            self.lines.append(line)

        def cancelled(self) -> bool:
            return False

        def set_result(self, **_kw: Any) -> None:
            pass

    with pytest.raises(Exception, match="no result"):
        host.apply(Job(), "admin", timezone="UTC", servers=None, default=False)  # type: ignore[arg-type]
    assert (bridge.request_dir(web_state.ctx) / "request.json").exists()
    calls = web_state.ctx.runner.calls  # type: ignore[union-attr]
    assert ("systemctl", "start", "--no-block", bridge.TIME_APPLY_UNIT) in calls


def test_header_badge(admin_client: TestClient, port: FakePort) -> None:
    page = admin_client.get("/admin/")
    assert 'class="timebadge' in page.text  # base.html includes _time_status.html
    login = TestClient(admin_client.app, base_url="https://testserver").get("/admin/login")
    assert "timebadge" not in login.text  # not shown before sign-in


def test_parse_servers() -> None:
    assert parse_servers("a.example, b.example\n c.example") == [
        "a.example",
        "b.example",
        "c.example",
    ]
