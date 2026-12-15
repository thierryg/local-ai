"""Fixtures of the web console tests: a fully wired app on demo services, no network."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webadmin.app import WebState, create_app
from local_ai_infra.webadmin.demo import demo_services
from local_ai_infra.webadmin.jobs import JobManager
from local_ai_infra.webadmin.security import LoginThrottle, SessionManager
from local_ai_infra.webadmin.services import Services
from local_ai_infra.webadmin.stores import AdminStore, AuditLog, TokenStore, audit_file

ADMIN = "admin"
PASSWORD = "correct horse battery staple"  # noqa: S105 - test fixture
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


@dataclass
class Clock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def services() -> Services:
    svc = demo_services()
    svc.models.step_delay = 0.0  # type: ignore[attr-defined]
    return svc


@pytest.fixture
def web_state(app_ctx: AppContext, services: Services) -> Iterator[WebState]:
    with app_ctx.transaction("test-admin") as tx:
        AdminStore(app_ctx.paths).set_password(tx, ADMIN, PASSWORD)
    state = WebState(
        ctx=app_ctx,
        settings=WebSettings(),
        services=services,
        sessions=SessionManager(b"k" * 32),
        admins=AdminStore(app_ctx.paths),
        tokens=TokenStore(app_ctx.paths),
        audit=AuditLog(audit_file(app_ctx.paths)),
        jobs=JobManager(workers=2, state_file=app_ctx.paths.state / "web" / "jobs.json"),
        throttle=LoginThrottle(max_failures=3, base_seconds=30),
        allowed_hosts=("testserver",),
        sampler_interval=0,
        scheduler_enabled=False,
        health_timeout=0.05,
        health_interval=0.01,
    )
    yield state
    state.jobs.shutdown()


@pytest.fixture
def client(web_state: WebState) -> Iterator[TestClient]:
    with TestClient(create_app(web_state), base_url="https://testserver") as test_client:
        yield test_client


def csrf_of(html: str) -> str:
    match = CSRF_RE.search(html)
    assert match, "no CSRF token in page"
    return match.group(1)


def login(client: TestClient, user: str = ADMIN, password: str = PASSWORD) -> Any:
    page = client.get("/admin/login")
    return client.post(
        "/admin/login",
        data={
            "username": user,
            "password": password,
            "csrf_token": csrf_of(page.text),
            "next": "/admin/",
        },
        follow_redirects=False,
    )


@pytest.fixture
def admin_client(client: TestClient) -> TestClient:
    response = login(client)
    assert response.status_code == 303, response.text
    return client


def page_csrf(client: TestClient, path: str = "/admin/settings") -> str:
    return csrf_of(client.get(path).text)


def audit_lines(state: WebState) -> list[dict[str, Any]]:
    return list(reversed(state.audit.tail(1000)))
