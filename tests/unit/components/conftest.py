"""Fixtures of component-update tests: fake components, fake HTTP sources (no network)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from local_ai_infra.components import updates
from local_ai_infra.components.base import Component
from local_ai_infra.components.model import Candidate, Current, Integrity, UpdatePlan
from local_ai_infra.components.sources import Sources
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import NetworkError
from local_ai_infra.core.transaction import Transaction

SHA_NEW = "1" * 64
SHA_OLD = "0" * 64
Handler = Callable[[httpx.Request], httpx.Response]


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass
class Routes:
    """``httpx.MockTransport`` handler keyed by ``(host, path)``; records requests."""

    table: dict[tuple[str, str], httpx.Response | Handler] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def json(self, host: str, path: str, payload: Any, status: int = 200, **headers: str) -> None:
        self.table[(host, path)] = httpx.Response(status, json=payload, headers=headers)

    def add(self, host: str, path: str, response: httpx.Response | Handler) -> None:
        self.table[(host, path)] = response

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.table.get((request.url.host, request.url.path))
        if route is None:
            return httpx.Response(404, json={"message": "Not Found"})
        return route(request) if callable(route) else route

    def sources(self, ctx: AppContext) -> Sources:
        return Sources(ctx.console, transport=httpx.MockTransport(self))


@pytest.fixture
def routes(monkeypatch: pytest.MonkeyPatch) -> Routes:
    monkeypatch.setattr("local_ai_infra.models.http.time.sleep", lambda _s: None)
    return Routes()


def release_json(
    repo: str,
    tag: str,
    *,
    body: str = "",
    assets: dict[str, str | None] | None = None,
    prerelease: bool = False,
    draft: bool = False,
) -> dict[str, Any]:
    return {
        "tag_name": tag,
        "name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "published_at": "2026-12-01T10:00:00Z",
        "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "body": body,
        "assets": [
            {
                "name": name,
                "size": 10,
                "digest": digest,
                "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
            }
            for name, digest in (assets or {}).items()
        ],
    }


@dataclass
class FakeComponent(Component):
    """Managed component pinned at ``components.pins.caddy`` (any valid key works)."""

    id: str = "tls:fake"
    name: str = "Fake"
    kind: str = "monitoring"
    pin_key: str | None = "caddy"
    version: str = "1.0.0"
    candidates: list[Candidate] = field(default_factory=list)
    error: Exception | None = None
    healthy_result: bool = True
    calls: list[str] = field(default_factory=list)
    checks: int = 0

    def __hash__(self) -> int:
        return hash(self.id)

    def current(self, ctx: AppContext) -> Current:
        pin = ctx.settings.components.pins.get("caddy")
        version = pin.version if pin else self.version
        return Current(self.id, version, True, "config" if pin else "packaged")

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        self.checks += 1
        if self.error is not None:
            raise self.error
        return list(self.candidates)

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        plan.restarts = ["fake.service"]
        plan.steps.append("install the fake")
        plan.rollback = "previous pin restored"

    def stage(self, ctx: AppContext, plan: UpdatePlan, log: Any) -> None:
        self.calls.append("stage")

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        pin = ctx.settings.components.pins.get("caddy")
        self.calls.append(f"apply:{pin.version if pin else None}")

    def healthy(self, ctx: AppContext, plan: UpdatePlan) -> bool:
        self.calls.append("healthy")
        return self.healthy_result

    def restore(self, ctx: AppContext, plan: UpdatePlan) -> None:
        self.calls.append("restore")


def fake_candidate(
    version: str = "2.0.0",
    *,
    security: bool = False,
    verified: bool = True,
    cves: list[str] | None = None,
) -> Candidate:
    pin: dict[str, Any] = {
        "version": version,
        "sha256": {"amd64": SHA_NEW} if verified else {},
        "source": f"https://github.com/acme/fake/releases/tag/v{version}",
        "verified": "2026-12-15",
    }
    if not verified:
        pin["unverified"] = True
    return Candidate(
        "tls:fake",
        version,
        published="2026-12-01T10:00:00Z",
        title=f"v{version}",
        provenance=[f"https://github.com/acme/fake/releases/tag/v{version}"],
        integrity=Integrity(
            "github-asset-digest",
            {"fake_linux_amd64.tar.gz": SHA_NEW} if verified else {},
            verified,
            [] if verified else ["fake_linux_amd64.tar.gz"],
        ),
        changelog_url=f"https://github.com/acme/fake/releases/tag/v{version}",
        changelog="* fix [CVE-2026-1234](https://nvd.nist.gov/x)" if security else "* features",
        security=security,
        cves=cves if cves is not None else (["CVE-2026-1234"] if security else []),
        pin=pin,
    )


@pytest.fixture
def fake_component() -> FakeComponent:
    return FakeComponent(candidates=[fake_candidate()])


@pytest.fixture
def fake_registry(fake_component: FakeComponent, monkeypatch: pytest.MonkeyPatch) -> FakeComponent:
    monkeypatch.setattr(updates, "REGISTRY", [lambda _ctx: [fake_component]])
    monkeypatch.setattr(updates, "make_sources", lambda ctx, transport=None: Sources(ctx.console))
    return fake_component


def offline() -> NetworkError:
    return NetworkError("cannot reach api.github.com: connection refused")


def read_json(path: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
