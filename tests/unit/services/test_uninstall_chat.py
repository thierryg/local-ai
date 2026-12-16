"""``local-ai uninstall --component chat``: webchat.deploy.uninstall_chat in the journaled
transaction, --keep-data passed through, accounts kept unless --purge-config, order."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
import yaml
from typer.testing import CliRunner

from local_ai_infra.cli import uninstall as uninstall_cli
from local_ai_infra.core.console import Console
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.services import uninstall
from local_ai_infra.services.rollback import rollback_operation
from local_ai_infra.services.uninstall import Uninstaller
from tests.unit.services.conftest import Harness

CHAT_UNIT = "local-ai-chat.service"


@pytest.fixture
def chat(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """An installed chat (unit, site, accounts) and a recording fake webchat.deploy."""
    harness.first_run_script()
    harness.run(chat="builtin")
    harness.installed_script()
    ctx = harness.make_ctx()
    unit = ctx.paths.systemd_units / CHAT_UNIT
    site = ctx.paths.etc / "caddy/conf.d/chat.caddy"
    users = ctx.paths.etc / "chat/users.json"
    with ctx.transaction("seed-chat") as tx:
        tx.write_file(unit, b"[Service]\n", mode=0o644)
        tx.write_file(site, b":443 {}\n", mode=0o644)
        tx.write_file(users, b'{"version": 1, "users": {}}\n', mode=0o640)
    calls: list[dict[str, Any]] = []

    def uninstall_chat(ctx: AppContext, tx: Transaction, *, keep_data: bool) -> None:
        calls.append({"keep_data": keep_data})
        tx.remove_file(unit)
        tx.remove_file(site)

    monkeypatch.setitem(
        sys.modules, uninstall.CHAT_MODULE, SimpleNamespace(uninstall_chat=uninstall_chat)
    )
    harness.runner.calls.clear()
    return {"h": harness, "calls": calls, "unit": unit, "site": site, "users": users}


def _run(h: Harness, *components: str, **kw: Any) -> Any:
    return Uninstaller(h.make_ctx(), tuning_revert=lambda ctx, tx: []).run(list(components), **kw)


def test_chat_component_removed_and_reversible(chat: dict[str, Any]) -> None:
    h: Harness = chat["h"]
    report = _run(h, "chat")
    assert chat["calls"] == [{"keep_data": False}]
    assert not chat["unit"].exists()
    assert not chat["site"].exists()
    assert chat["users"].exists()  # accounts kept without --purge-config
    step = next(s for s in report.steps if s.kind == "chat")
    assert "deleted" in step.detail
    assert (h.root / "etc/systemd/system/local-ai-llama.service").exists()  # other components
    rollback_operation(h.make_ctx(), report.op_id)
    assert chat["unit"].exists()
    assert chat["site"].exists()


def test_keep_data_is_passed(chat: dict[str, Any]) -> None:
    report = _run(chat["h"], "chat", keep_data=True)
    assert chat["calls"] == [{"keep_data": True}]
    assert any(s.kind == "chat" and "--keep-data" in s.detail for s in report.steps)


def test_purge_config_removes_the_accounts(chat: dict[str, Any]) -> None:
    _run(chat["h"], "chat", purge_config=True)
    assert not chat["users"].exists()


def test_full_uninstall_removes_chat_before_the_console(chat: dict[str, Any]) -> None:
    h: Harness = chat["h"]
    (h.root / "etc/systemd/system/local-ai-web.service").write_text("[Unit]\n")
    report = _run(h, "all")
    order = list(dict.fromkeys(s.component for s in report.steps if s.kind != "keep"))
    assert order.index("chat") < order.index("api")
    assert chat["calls"] == [{"keep_data": False}]


def test_chat_absent_means_nothing_to_do(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(no_chat=True)
    harness.installed_script()
    report = _run(harness, "chat")
    assert report.op_id is None
    assert not any(s.kind == "chat" for s in report.steps)


def test_missing_module_keeps_the_chat(
    chat: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr(uninstall.importlib, "import_module", missing)
    report = _run(chat["h"], "chat")
    assert chat["unit"].exists()
    assert any(s.kind == "keep" and "module unavailable" in s.detail for s in report.steps)


def test_cli_keep_data(chat: dict[str, Any]) -> None:
    h: Harness = chat["h"]
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = AppContext(
            console=Console(no_color=True),
            paths=Paths(h.root),
            runner=h.runner,
            assume_yes=True,
            interactive=False,
        )

    root.add_typer(uninstall_cli.app, name="uninstall")
    res = CliRunner().invoke(root, ["uninstall", "--component", "chat", "--keep-data", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout[res.stdout.index("{") :])
    assert payload["components"] == ["chat"]
    assert chat["calls"] == [{"keep_data": True}]
    assert not Path(chat["unit"]).exists()


# -- chat.enabled: false in config.yaml ------------------------------------------------------


def _config(h: Harness) -> Path:
    return h.root / "etc/local-ai/config.yaml"


def test_config_disables_the_chat_in_the_same_transaction(chat: dict[str, Any]) -> None:
    h: Harness = chat["h"]
    config = _config(h)
    before = config.read_text()
    mode = config.stat().st_mode & 0o777
    report = _run(h, "chat")
    data = yaml.safe_load(config.read_text())
    assert data["chat"]["enabled"] is False
    expected = yaml.safe_load(before)
    expected["chat"]["enabled"] = False
    assert data == expected  # every other key kept
    assert config.stat().st_mode & 0o777 == mode
    assert any(s.kind == "config" for s in report.steps)
    rollback_operation(h.make_ctx(), report.op_id)
    assert config.read_text() == before


def test_full_uninstall_disables_the_chat(chat: dict[str, Any]) -> None:
    h: Harness = chat["h"]
    _run(h, *uninstall.COMPONENTS)
    assert yaml.safe_load(_config(h).read_text())["chat"]["enabled"] is False


def test_edited_config_left_alone_unless_force(chat: dict[str, Any]) -> None:
    h: Harness = chat["h"]
    config = _config(h)
    config.write_text(config.read_text() + "# edited by the operator\n")
    report = _run(h, "chat")
    keep = next(s for s in report.steps if s.target == str(config))
    assert keep.kind == "keep"
    assert "by hand" in keep.detail
    assert yaml.safe_load(config.read_text())["chat"]["enabled"] is True


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "# site\nchat:\n  enabled: true  # web chat\n  frontend: builtin\nweb_extra: 1\n",
            "# site\nchat:\n  enabled: false  # web chat\n  frontend: builtin\nweb_extra: 1\n",
        ),
        (
            "chat:  # chat\n  history:\n    enabled: true\n  enabled: yes\n",
            "chat:  # chat\n  history:\n    enabled: true\n  enabled: false\n",
        ),
    ],
)
def test_disable_chat_edits_in_place(text: str, expected: str) -> None:
    assert uninstall.disable_chat(text) == expected


def test_disable_chat_flow_style_fallback() -> None:
    out = uninstall.disable_chat("chat: {enabled: true, public_port: 8444}\n")
    assert yaml.safe_load(out) == {"chat": {"enabled": False, "public_port": 8444}}
