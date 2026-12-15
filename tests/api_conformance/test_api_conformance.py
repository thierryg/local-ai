"""Layer A: backend API conformance against a REAL server (docs/research/clients.md §6.1).

API conformance only - NOT a client validation. Each check below proves that the server
speaks one protocol subset; clients are validated by tests/clients (layer B).

Configuration (all tests skip when LOCAL_AI_TEST_URL is unset)::

    LOCAL_AI_TEST_URL=https://127.0.0.1:8443        # server root (with or without /v1)
    LOCAL_AI_TEST_TOKEN_FILE=~/.config/local-ai/token
    LOCAL_AI_TEST_MODEL=<served-model>              # optional: first of /v1/models
    LOCAL_AI_TEST_CA_FILE=/path/ca.pem              # optional TLS trust anchor
    pytest -m integration tests/api_conformance

A protocol the server does not serve (HTTP 404/405) is reported as SKIP, not FAIL: whether
it is required depends on the clients you use (Codex needs /v1/responses, Claude Code needs
/v1/messages). A served protocol that misbehaves is a FAIL.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from local_ai_infra.clients.base import Endpoint
from local_ai_infra.clients.probe import API_CHECKS, BackendProbe, CheckResult, Status

pytestmark = pytest.mark.integration

URL = os.environ.get("LOCAL_AI_TEST_URL")
CHECKS = [
    "models",
    "auth_required",
    "chat",
    "chat_stream",
    "chat_tools",
    "messages",
    "messages_x_api_key",
    "messages_stream",
    "messages_tools",
    "count_tokens",
    "responses",
    "responses_stream",
]


@pytest.fixture(scope="module")
def live_probe() -> Iterator[BackendProbe]:
    if not URL:
        pytest.skip("LOCAL_AI_TEST_URL not set: no live server to test")
    token_file = Path(
        os.environ.get("LOCAL_AI_TEST_TOKEN_FILE", "~/.config/local-ai/token")
    ).expanduser()
    if not token_file.is_file():
        pytest.skip(f"token file {token_file} not found (LOCAL_AI_TEST_TOKEN_FILE)")
    ca_file = os.environ.get("LOCAL_AI_TEST_CA_FILE")
    probe = BackendProbe(
        Endpoint.from_url(URL).base_url,
        token_file.read_text(encoding="utf-8").strip(),
        model=os.environ.get("LOCAL_AI_TEST_MODEL") or None,
        verify=ca_file or True,
    )
    first = probe.run_check("models", None, probe.check_models)
    if first.status is Status.FAIL:
        probe.close()
        pytest.fail(f"/v1/models failed, nothing else can be tested: {first.detail}")
    yield probe
    probe.close()


def _run(probe: BackendProbe, name: str) -> CheckResult:
    for check_name, api, func in probe.plan():
        if check_name != name:
            continue
        if api is not None and name != API_CHECKS[api][0]:
            main = API_CHECKS[api][0]
            main_func = next(f for n, _, f in probe.plan() if n == main)
            prerequisite = probe.run_check(main, api, main_func)
            if prerequisite.status in (Status.FAIL, Status.SKIP):
                pytest.skip(f"{api.value} not usable ({main}: {prerequisite.detail})")
        return probe.run_check(name, api, func)
    raise AssertionError(f"unknown check {name}")


@pytest.mark.parametrize("name", CHECKS)
def test_backend_conformance(live_probe: BackendProbe, name: str) -> None:
    result = _run(live_probe, name)
    if result.status is Status.SKIP or "endpoint not served" in result.detail:
        pytest.skip(f"{name}: {result.detail}")
    if result.status is Status.WARN:
        pytest.skip(f"{name} (warning, optional/inconclusive): {result.detail}")
    assert result.status is Status.PASS, f"{name}: {result.detail}"
