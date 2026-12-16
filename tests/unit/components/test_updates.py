"""Check cache, offline behavior, planning, safe apply with automatic rollback, history."""

from __future__ import annotations

import json
from typing import Any

import pytest

from local_ai_infra import configstore
from local_ai_infra.components import updates
from local_ai_infra.components.cache import CheckCache
from local_ai_infra.components.model import Candidate, Current, Integrity, UpdatePlan
from local_ai_infra.components.stack import CaddyComponent
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import AbortedError, UsageError, VerificationError
from local_ai_infra.services.scantimer import SCAN_UNIT
from tests.conftest import FakeRunner
from tests.unit.components.conftest import (
    SHA_NEW,
    FakeComponent,
    Routes,
    fake_candidate,
    offline,
    release_json,
)


class Job:
    id = "job-1"

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.result: dict[str, Any] = {}

    def log(self, line: str) -> None:
        self.lines.append(line)

    def progress(self, percent: float | None, message: str | None = None) -> None:
        if message:
            self.lines.append(message)

    def check(self) -> None:
        return None

    def set_result(self, **values: Any) -> None:
        self.result.update(values)


def _apply(ctx: AppContext, plan: Any, **kw: Any) -> dict[str, Any]:
    kw.setdefault("health_timeout", 0.05)
    kw.setdefault("health_interval", 0.01)
    kw.setdefault("sleep", lambda _s: None)
    kw.setdefault("post_update", None)
    return updates.apply_update(ctx, plan, Job(), actor="alice", reason="monthly", **kw)


# -- check, cache, offline --------------------------------------------------------------------
def test_check_caches_and_serves_from_cache(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    items = updates.check(app_ctx)
    assert fake_registry.checks == 1
    status = items["tls:fake"]
    assert status.latest is not None
    assert status.latest.version == "2.0.0"
    assert status.checked_at is not None
    cache_path = CheckCache.for_paths(app_ctx.paths).path
    assert cache_path == app_ctx.paths.state / "components" / "check-cache.json"
    assert json.loads(cache_path.read_text())["items"]
    updates.check(app_ctx)  # fresh: no new request to the source
    assert fake_registry.checks == 1
    updates.check(app_ctx, force=True)
    assert fake_registry.checks == 2


def test_unreachable_source_keeps_last_result_and_never_raises(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    updates.check(app_ctx)
    checked = CheckCache.for_paths(app_ctx.paths).load()["tls:fake"].checked_at
    fake_registry.error = offline()
    items = updates.check(app_ctx, force=True)
    status = items["tls:fake"]
    assert status.error is not None
    assert "connection refused" in status.error
    assert status.checked_at == checked  # "unknown, last checked <checked>"
    assert status.latest is not None  # previous candidates still shown
    summary = updates.component_updates_summary(app_ctx)
    assert summary["errors"] == 1
    assert summary["total"] == 1


def test_summary_counts_security_and_licenses(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    assert updates.component_updates_summary(app_ctx)["checked_at"] is None
    assert updates.stale(app_ctx)
    fake_registry.candidates = [fake_candidate("2.0.1", security=True)]
    updates.check(app_ctx)
    summary = updates.component_updates_summary(app_ctx)
    assert summary["total"] == 1
    assert summary["security"] == 1
    assert summary["by_kind"]["monitoring"] == 1
    (item,) = summary["items"]
    assert item["cves"] == ["CVE-2026-1234"]
    assert item["latest"] == "2.0.1"
    assert not updates.stale(app_ctx)


# -- planning ---------------------------------------------------------------------------------
def test_missing_digest_blocks_unless_allowed(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    fake_registry.candidates = [fake_candidate(verified=False)]
    updates.check(app_ctx)
    plan = updates.plan_update(app_ctx, "tls:fake")
    assert not plan.allowed
    assert "--allow-unverified-download" in plan.blockers[0]
    allowed = updates.plan_update(app_ctx, "tls:fake", allow_unverified=True)
    assert allowed.allowed
    assert any(w.startswith("UNVERIFIED") for w in allowed.warnings)
    assert allowed.candidate.pin["unverified"] is True


def test_plan_without_candidate_and_bad_ids(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    with pytest.raises(UsageError, match="no update candidate"):
        updates.plan_update(app_ctx, "tls:fake")
    with pytest.raises(UsageError, match="invalid component id"):
        updates.plan_update(app_ctx, "../../etc")
    with pytest.raises(UsageError, match="unknown component"):
        updates.plan_update(app_ctx, "tls:other")


def test_iac_managed_pin_warns(app_ctx: AppContext, fake_registry: FakeComponent) -> None:
    (app_ctx.paths.etc / "iac.yaml").parent.mkdir(parents=True, exist_ok=True)
    (app_ctx.paths.etc / "iac.yaml").write_text(
        "managed_by: ansible\nmanage:\n  - config.yaml:components.pins.*\n"
    )
    updates.check(app_ctx)
    plan = updates.plan_update(app_ctx, "tls:fake")
    assert plan.iac_managed
    assert any("localai_component_pins" in w for w in plan.warnings)


# -- apply -------------------------------------------------------------------------------------
def test_apply_writes_pin_history_and_record(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    updates.check(app_ctx)
    plan = updates.plan_update(app_ctx, "tls:fake")
    result = _apply(app_ctx, plan)
    assert result["ok"]
    assert result["to"] == "2.0.0"
    assert fake_registry.calls == ["stage", "apply:2.0.0", "healthy"]
    config = app_ctx.paths.config_file.read_text()
    assert "components:" in config
    assert SHA_NEW in config
    entry = configstore.history_for(app_ctx).latest_applied()
    assert entry is not None
    assert entry["kind"] == "component-update"
    assert entry["actor"] == "alice"
    assert entry["reason"] == "monthly"
    assert entry["restart"] == ["tls:fake"]
    assert "+      version: 2.0.0" in entry["diff"]
    assert "https://github.com/acme/fake/releases/tag/v2.0.0" in entry["diff"]  # provenance
    (record,) = updates.records(app_ctx)
    assert record["status"] == "applied"
    assert record["from"] == "1.0.0"
    assert record["value_before"] is None
    # applied candidate no longer offered
    assert updates.statuses(app_ctx)[0].candidates == []


def test_failed_health_check_rolls_back(app_ctx: AppContext, fake_registry: FakeComponent) -> None:
    fake_registry.healthy_result = False
    updates.check(app_ctx)
    plan = updates.plan_update(app_ctx, "tls:fake")
    with pytest.raises(VerificationError, match="did not become healthy"):
        _apply(app_ctx, plan)
    assert "restore" in fake_registry.calls
    config = app_ctx.paths.config_file
    assert not config.exists() or SHA_NEW not in config.read_text()
    history = configstore.history_for(app_ctx).list()
    assert any(h["status"] == "rolled-back" for h in history)
    (record,) = updates.records(app_ctx)
    assert record["status"] == "rolled-back"


def test_rollback_restores_previous_pin(app_ctx: AppContext, fake_registry: FakeComponent) -> None:
    updates.check(app_ctx)
    _apply(app_ctx, updates.plan_update(app_ctx, "tls:fake"))
    fake_registry.candidates = [fake_candidate("3.0.0")]
    updates.check(app_ctx, force=True)
    _apply(app_ctx, updates.plan_update(app_ctx, "tls:fake"))
    assert "3.0.0" in app_ctx.paths.config_file.read_text()
    plan = updates.plan_rollback(app_ctx, "tls:fake")
    assert plan.is_rollback
    assert plan.candidate.version == "2.0.0"
    _apply(app_ctx, plan)
    text = app_ctx.paths.config_file.read_text()
    assert "version: 2.0.0" in text
    assert "3.0.0" not in text
    assert configstore.history_for(app_ctx).latest_applied()["kind"] == "component-rollback"  # type: ignore[index]


def test_license_change_needs_explicit_acceptance(
    app_ctx: AppContext, fake_registry: FakeComponent
) -> None:
    cand = fake_candidate()
    cand.license_old, cand.license_new = "apache-2.0", "llama4"
    fake_registry.candidates = [cand]

    def plan_details(ctx: AppContext, plan: Any) -> None:
        plan.restarts = ["fake.service"]
        plan.needs_license_acceptance = plan.candidate.license_changed

    fake_registry.plan_details = plan_details  # type: ignore[method-assign]
    updates.check(app_ctx)
    plan = updates.plan_update(app_ctx, "tls:fake")
    assert plan.needs_license_acceptance
    assert any("license changed" in w for w in plan.warnings)
    with pytest.raises(AbortedError, match="explicit acceptance"):
        _apply(app_ctx, plan)
    assert fake_registry.calls == []
    _apply(app_ctx, plan, accept_license=True)
    assert updates.records(app_ctx)[-1]["license_accepted"] is True


def test_post_update_rescan(
    app_ctx: AppContext, fake_registry: FakeComponent, fake_runner: FakeRunner
) -> None:
    seen: list[str] = []

    def post(ctx: AppContext, plan: Any, log: Any) -> None:
        seen.append(plan.component)

    updates.check(app_ctx)
    _apply(app_ctx, updates.plan_update(app_ctx, "tls:fake"), post_update=post)
    assert seen == ["tls:fake"]
    # the default hook starts the scan unit (it refreshes the SBOM) without waiting
    unit = app_ctx.paths.systemd_units / SCAN_UNIT
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text("[Service]\n")
    lines: list[str] = []
    updates.default_post_update(app_ctx, _dummy_plan(), lines.append)
    assert ("systemctl", "start", "--no-block", SCAN_UNIT) in fake_runner.calls
    assert "re-scan started" in lines[0]


def _dummy_plan() -> Any:

    return UpdatePlan(
        "tls:fake",
        "Fake",
        "monitoring",
        "managed",
        Current("tls:fake", "1"),
        Candidate("tls:fake", "2"),
        None,
    )


# -- a real component against a fake GitHub API -------------------------------------------------
def test_caddy_candidates_from_github_digests(app_ctx: AppContext, routes: Routes) -> None:
    repo = "caddyserver/caddy"
    ok = release_json(
        repo,
        "v99.1.0",
        body="Fixes CVE-2026-99999.",
        assets={
            "caddy_99.1.0_linux_amd64.tar.gz": "sha256:" + "a" * 64,
            "caddy_99.1.0_linux_arm64.tar.gz": "sha256:" + "b" * 64,
            "caddy_99.1.0_checksums.txt.sig": None,
        },
    )
    no_digest = release_json(repo, "v99.0.0", assets={"caddy_99.0.0_linux_amd64.tar.gz": None})
    pre = release_json(repo, "v99.2.0-beta.1", prerelease=True)
    routes.json("api.github.com", f"/repos/{repo}/releases", [pre, ok, no_digest])
    candidates = CaddyComponent().check(app_ctx, routes.sources(app_ctx))
    assert [c.version for c in candidates] == ["99.1.0", "99.0.0"]
    first, second = candidates
    assert first.integrity.verified
    assert first.pin["sha256"] == {"amd64": "a" * 64, "arm64": "b" * 64}
    assert first.security
    assert first.cves == ["CVE-2026-99999"]
    assert "cosign" in first.integrity.notes[0]
    assert not second.integrity.verified
    assert second.pin == {}  # no digest at all: nothing to pin
    assert "caddy_99.0.0_linux_amd64.tar.gz" in second.integrity.missing


def test_candidate_round_trip() -> None:
    cand = fake_candidate(security=True)
    cand.integrity = Integrity("oci-digest", {"amd64": "sha256:" + "1" * 64}, True)
    again = Candidate.from_dict(json.loads(json.dumps(cand.to_dict())))
    assert again == cand
    assert again.fingerprint == cand.fingerprint
    other = Candidate.from_dict({**cand.to_dict(), "pin": {"version": "x"}})
    assert other.fingerprint != cand.fingerprint
