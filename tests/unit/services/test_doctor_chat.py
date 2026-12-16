"""``local-ai doctor`` sections ``chat`` and ``smtp`` (probes faked, read-only)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx

from local_ai_infra.core.context import AppContext
from local_ai_infra.services.doctor import FAIL, OK, SKIP, WARN, DoctorReport, run_doctor
from tests.unit.services.test_doctor import probes, write_config

CHAT_ON = "chat:\n  enabled: true\n  frontend: builtin\n  mfa: required\n"
STATUS: dict[str, Any] = {
    "enabled": True,
    "frontend": "builtin",
    "deployed_frontend": "builtin",
    "internal": "127.0.0.1:8091",
    "service": "active",
    "health": True,
    "caddy_site": True,
    "gateway_token": True,
    "users": {"total": 2, "disabled": 1, "must_change_password": 0},
}


def _user(name: str, *, mfa: bool = False) -> dict[str, Any]:
    return {
        "username": name,
        "email": f"{name}@example.org",
        "first_name": name.title(),
        "last_name": "Test",
        "password_hash": "$argon2id$x",
        "created": "2026-12-15T00:00:00Z",
        "updated": "2026-12-15T00:00:00Z",
        "created_by": "admin",
        "mfa_enabled": mfa,
    }


def _token(rid: str, client: str, scope: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": rid,
        "client": client,
        "scope": scope,
        "digest": "d" * 64,
        "hint": "lai_...",
        "created": "2026-12-15T00:00:00Z",
        "created_by": "admin",
        "extra": extra,
    }


def _host(root: Path, *, users: list[dict[str, Any]], tokens: list[dict[str, Any]]) -> None:
    write_config(root, CHAT_ON)
    chat = root / "etc/local-ai/chat"
    chat.mkdir(parents=True)
    (chat / "users.json").write_text(json.dumps({"version": 2, "users": users, "groups": []}))
    os.chmod(chat / "users.json", 0o640)
    tokens_dir = root / "etc/local-ai/tokens"
    tokens_dir.mkdir(parents=True)
    (tokens_dir / "api-tokens.json").write_text(json.dumps({"version": 1, "tokens": tokens}))
    (tokens_dir / "chat-gateway.token").write_text("lai_x\n")


def _chat(ctx: AppContext, status: dict[str, Any], **kw: Any) -> DoctorReport:
    return run_doctor(ctx, sections=["chat"], probes=probes(chat_status=lambda c: status, **kw))


def _by_name(report: DoctorReport) -> dict[str, Any]:
    return {c.name: c for c in report.checks}


GATEWAY = _token("g1", "chat-gateway", "chat-gateway")


def test_chat_skipped_when_disabled(app_ctx: AppContext, fake_root: Path) -> None:
    write_config(fake_root)
    report = _chat(app_ctx, STATUS)
    assert [c.status for c in report.checks] == [SKIP]


def test_healthy_chat(app_ctx: AppContext, fake_root: Path) -> None:
    _host(
        fake_root,
        users=[_user("alice", mfa=True), _user("bob")],
        tokens=[GATEWAY, _token("p1", "user:alice/cli", "inference", owner="alice")],
    )
    checks = _by_name(_chat(app_ctx, STATUS))
    assert checks["service local-ai-chat.service"].status == OK
    assert checks["chat service /_auth/healthz"].status == OK
    assert checks["Caddy chat site"].status == OK
    assert checks["gateway token"].status == OK
    assert checks["users file"].status == OK
    assert checks["chat users"].detail == "2 user(s), 1 disabled"
    assert checks["personal API tokens"].detail == "1 active"
    mfa = checks["2FA (chat.mfa: required)"]
    assert mfa.status == OK
    assert "1/2 enrolled" in mfa.detail


def test_problems_are_reported(app_ctx: AppContext, fake_root: Path) -> None:
    _host(
        fake_root,
        users=[_user("alice")],
        tokens=[_token("p1", "user:gone/cli", "inference", owner="gone")],  # no gateway record
    )
    os.chmod(fake_root / "etc/local-ai/chat/users.json", 0o644)
    status = STATUS | {"service": "failed", "health": False, "caddy_site": False,
                       "deployed_frontend": "openwebui"}  # fmt: skip
    report = _chat(app_ctx, status)
    checks = _by_name(report)
    assert checks["service local-ai-chat.service"].status == FAIL
    assert (
        "journalctl -u local-ai-chat.service" in checks["service local-ai-chat.service"].remediation
    )
    assert checks["chat service /_auth/healthz"].status == FAIL
    assert checks["Caddy chat site"].status == FAIL
    assert checks["front end"].status == WARN
    assert checks["gateway token"].status == FAIL
    assert checks["users file"].status == FAIL
    orphan = checks["personal API tokens"]
    assert orphan.status == WARN
    assert "gone" in orphan.detail
    assert report.verdict == "FAILED"


def test_enabled_without_users_warns(app_ctx: AppContext, fake_root: Path) -> None:
    _host(fake_root, users=[], tokens=[GATEWAY])
    report = _chat(app_ctx, STATUS | {"users": {"total": 0}})
    users = _by_name(report)["chat users"]
    assert users.status == WARN
    assert "chat-users" in users.remediation
    assert report.verdict == "DEGRADED"


def test_third_party_container_probe(app_ctx: AppContext, fake_root: Path) -> None:
    _host(fake_root, users=[_user("alice")], tokens=[GATEWAY])
    write_config(fake_root, "chat:\n  enabled: true\n  frontend: openwebui\n")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(502)

    status = STATUS | {"frontend": "openwebui", "deployed_frontend": "openwebui"}
    report = _chat(app_ctx, status, transport=httpx.MockTransport(handler))
    assert _by_name(report)["openwebui container"].status == FAIL
    assert seen == ["http://127.0.0.1:8092/"]


# -- smtp ----------------------------------------------------------------------------------------


def _smtp(root: Path, text: str) -> None:
    (root / "etc/local-ai").mkdir(parents=True, exist_ok=True)
    (root / "etc/local-ai/smtp.yaml").write_text(text)


SMTP = (
    "smtp:\n  enabled: true\n  host: mail.example.org\n  port: 587\n  security: starttls\n"
    "  username: relay\n  from_address: ai@example.org\n"
)


def test_smtp_not_configured(app_ctx: AppContext, fake_root: Path) -> None:
    write_config(fake_root)
    report = run_doctor(app_ctx, sections=["smtp"], probes=probes())
    assert [c.status for c in report.checks] == [SKIP]


def test_smtp_reachable_without_sending(app_ctx: AppContext, fake_root: Path) -> None:
    write_config(fake_root)
    _smtp(fake_root, SMTP)
    secret = fake_root / "etc/local-ai/secrets/smtp.password"
    secret.parent.mkdir(parents=True)
    secret.write_text("pw\n")
    os.chmod(secret, 0o600)
    calls: list[tuple[str, int, str]] = []

    def ehlo(host: str, port: int, security: str) -> str:
        calls.append((host, port, security))
        return "mail.example.org ESMTP"

    report = run_doctor(app_ctx, sections=["smtp"], probes=probes(smtp=ehlo))
    checks = _by_name(report)
    assert checks["configuration"].detail == "mail.example.org:587 (starttls)"
    assert checks["reachable (EHLO)"].status == OK
    assert calls == [("mail.example.org", 587, "starttls")]
    assert "password file" not in checks


def test_smtp_unreachable_and_bad_password_mode(app_ctx: AppContext, fake_root: Path) -> None:
    write_config(fake_root)
    _smtp(fake_root, SMTP)
    secret = fake_root / "etc/local-ai/secrets/smtp.password"
    secret.parent.mkdir(parents=True)
    secret.write_text("pw\n")
    os.chmod(secret, 0o644)

    def refused(host: str, port: int, security: str) -> str:
        raise ConnectionRefusedError("refused")

    checks = _by_name(run_doctor(app_ctx, sections=["smtp"], probes=probes(smtp=refused)))
    assert checks["password file"].status == FAIL
    assert checks["reachable (EHLO)"].status == WARN
    assert "refused" in checks["reachable (EHLO)"].detail
