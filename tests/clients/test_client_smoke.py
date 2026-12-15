"""Layer B: real-client smoke tests (docs/research/clients.md §6.2).

For each scriptable client: skip if its binary is not on PATH; otherwise configure it into a
**temporary HOME** with the same code as ``local-ai clients configure``, run its documented
non-interactive mode against LOCAL_AI_TEST_URL and require ``LOCAL-AI-OK`` in the answer.

A PASS is a smoke test (one plain answer), NOT a full client validation: forced tool calls,
multi-turn tool loops and long-context prompts (§6.2 minimum scenarios) remain manual or
future work. Record the client version printed in the test report; results are only valid
for that version.

    LOCAL_AI_TEST_URL=https://127.0.0.1:8443 LOCAL_AI_TEST_MODEL=<model> \\
    LOCAL_AI_TEST_TOKEN_FILE=~/.config/local-ai/token pytest -m client tests/clients
"""

from __future__ import annotations

import io
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from local_ai_infra.clients.base import SMOKE_PROMPT, ClientAdapter, Endpoint, TokenRef
from local_ai_infra.clients.probe import Status
from local_ai_infra.clients.registry import all_adapters
from local_ai_infra.clients.service import ClientService
from local_ai_infra.core.console import Console, Verbosity
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.paths import Paths

pytestmark = pytest.mark.client

SCRIPTABLE = [a for a in all_adapters() if a.smoke_argv(SMOKE_PROMPT, "m") is not None]
TIMEOUT = float(os.environ.get("LOCAL_AI_TEST_CLIENT_TIMEOUT", "300"))


@pytest.mark.parametrize("adapter", SCRIPTABLE, ids=[a.name for a in SCRIPTABLE])
def test_client_smoke(
    adapter: ClientAdapter,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    record_property: Callable[[str, object], None],
) -> None:
    if adapter.binary is None or shutil.which(adapter.binary) is None:
        pytest.skip(f"{adapter.display_name} not installed ({adapter.binary} not on PATH)")
    url = os.environ.get("LOCAL_AI_TEST_URL")
    model = os.environ.get("LOCAL_AI_TEST_MODEL")
    if not url or not model:
        pytest.skip("LOCAL_AI_TEST_URL and LOCAL_AI_TEST_MODEL must be set")
    token_file = Path(
        os.environ.get("LOCAL_AI_TEST_TOKEN_FILE", "~/.config/local-ai/token")
    ).expanduser()
    if not token_file.is_file():
        pytest.skip(f"token file {token_file} not found (LOCAL_AI_TEST_TOKEN_FILE)")

    home = tmp_path / "home"
    home.mkdir()
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)  # clients may write session files in the cwd
    root = tmp_path / "root"
    root.mkdir()
    ctx = AppContext(
        console=Console(verbosity=Verbosity.DEBUG, stream=io.StringIO(), out=io.StringIO()),
        paths=Paths(root),
        interactive=False,
        assume_yes=True,
    )
    service = ClientService(ctx, home=home, environ={})
    endpoint = Endpoint.from_url(url)
    token_ref = TokenRef(token_file)

    files = service.render(adapter, model, endpoint=endpoint, token_ref=token_ref)
    service.apply(adapter, service.plan(files, workdir))
    detection = adapter.detect(ctx.cmd)
    record_property("client_version", detection.version or "unknown")

    result = service.smoke_test(
        adapter,
        model,
        prompt=SMOKE_PROMPT,
        endpoint=endpoint,
        token_ref=token_ref,
        timeout=TIMEOUT,
    )
    if adapter.manual_steps and result.status is Status.FAIL:
        pytest.xfail(f"{adapter.name} needs manual steps: {'; '.join(adapter.manual_steps)}")
    assert result.status is Status.PASS, f"{adapter.name} {detection.version}: {result.detail}"
