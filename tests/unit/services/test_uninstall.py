"""``local-ai uninstall``: reverse order, managed files only, journaled and reversible."""

from __future__ import annotations

import json

import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import uninstall as uninstall_cli
from local_ai_infra.core.console import Console
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import AbortedError, ExitCode, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import ManagedFiles, Transaction, sha256_file
from local_ai_infra.models.store import LockedFile, LockEntry, ModelLock
from local_ai_infra.services.rollback import rollback_operation
from local_ai_infra.services.uninstall import COMPONENTS, Uninstaller, resolve_components
from tests.unit.services.conftest import Harness

LLAMA = "local-ai-llama.service"
API = "local-ai-api.service"


@pytest.fixture
def installed(harness: Harness) -> Harness:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",))
    assert report.changed
    harness.installed_script()
    harness.runner.calls.clear()
    return harness


def _uninstall(h: Harness, *components: str, ctx: AppContext | None = None, **kw: bool) -> object:
    calls: list[str] = []

    def fake_revert(ctx: AppContext, tx: Transaction) -> list[str]:
        calls.append("revert")
        return ["cpu-governor"]

    report = Uninstaller(ctx or h.make_ctx(), tuning_revert=fake_revert).run(list(components), **kw)
    report.tuning_calls = calls  # type: ignore[attr-defined]
    return report


def test_resolve_components() -> None:
    assert resolve_components([]) == list(COMPONENTS)
    assert resolve_components(["runtime", "web"]) == ["web", "runtime"]  # reverse install order
    with pytest.raises(UsageError, match="unknown component"):
        resolve_components(["database"])


def test_runtime_uninstall_removes_managed_files_and_is_reversible(installed: Harness) -> None:
    presets = installed.root / "etc/local-ai/llama.cpp/models.ini"
    config = installed.root / "etc/local-ai/config.yaml"
    report = _uninstall(installed, "runtime")
    assert not installed.unit.exists()
    assert not presets.exists()
    assert config.exists()  # kept without --purge-config
    assert (installed.root / "etc/local-ai/tokens/api.token").exists()
    calls = installed.runner.calls
    assert ("systemctl", "disable", "--now", LLAMA) in calls
    assert ("systemctl", "daemon-reload") in calls
    assert (installed.root / "etc/systemd/system" / API).exists()  # other component kept
    op_id = report.op_id  # type: ignore[attr-defined]
    journal = json.loads((installed.root / f"var/lib/local-ai/journal/{op_id}.json").read_text())
    assert journal["name"] == "uninstall"
    rollback_operation(installed.make_ctx(), op_id)
    assert installed.unit.exists()
    assert presets.exists()
    assert ("systemctl", "enable", "--now", LLAMA) in installed.runner.calls


def test_dry_run_changes_nothing(installed: Harness) -> None:
    ctx = installed.make_ctx(dry_run=True)
    installed.runner.dry_run = True
    try:
        report = _uninstall(installed, "all", ctx=ctx)
    finally:
        installed.runner.dry_run = False
    assert installed.unit.exists()
    assert (installed.root / "etc/systemd/system" / API).exists()
    steps = report.steps  # type: ignore[attr-defined]
    assert any(s.target == LLAMA and s.action == "disable+remove" for s in steps)
    journals = (installed.root / "var/lib/local-ai/journal").glob("*.json")
    assert all(json.loads(j.read_text())["name"] != "uninstall" for j in journals)
    # The tuning module receives the dry-run transaction and only prints what it would do.
    assert report.tuning_calls == ["revert"]  # type: ignore[attr-defined]


def test_modified_and_unmanaged_files_are_kept(installed: Harness) -> None:
    presets = installed.root / "etc/local-ai/llama.cpp/models.ini"
    presets.write_text(presets.read_text() + "; operator edit\n")
    operator_unit = installed.root / "etc/systemd/system/local-ai-vllm-mine.service"
    operator_unit.write_text("[Unit]\n")
    report = _uninstall(installed, "runtime")
    assert presets.exists()
    assert operator_unit.exists()
    kept = {s.target: s.detail for s in report.steps if s.kind == "keep"}  # type: ignore[attr-defined]
    assert "modified" in kept[str(presets)]
    assert kept[str(operator_unit)] == "not created by local-ai"
    assert not installed.unit.exists()  # unchanged managed unit still removed


def test_force_removes_modified_file(installed: Harness) -> None:
    presets = installed.root / "etc/local-ai/llama.cpp/models.ini"
    presets.write_text("; operator edit\n")
    _uninstall(installed, "runtime", ctx=installed.make_ctx(force=True))
    assert not presets.exists()


def test_all_components_in_reverse_order_with_tuning_revert(installed: Harness) -> None:
    report = _uninstall(installed, "all")
    order = [s.component for s in report.steps if s.kind != "keep"]  # type: ignore[attr-defined]
    seen = list(dict.fromkeys(order))
    assert seen.index("api") < seen.index("runtime") < seen.index("tuning")
    assert report.tuning_calls == ["revert"]  # type: ignore[attr-defined]
    assert not (installed.root / "etc/systemd/system" / API).exists()
    assert not (installed.root / "etc/local-ai/caddy/conf.d/api-front.caddy").exists()
    assert (installed.root / "etc/local-ai/config.yaml").exists()


def test_api_only_reloads_caddy_when_console_stays(installed: Harness) -> None:
    caddy = installed.root / "etc/systemd/system/local-ai-caddy.service"
    caddy.write_text("[Unit]\n")
    _uninstall(installed, "api")
    assert ("systemctl", "reload-or-restart", "local-ai-caddy.service") in installed.runner.calls
    assert installed.unit.exists()


def test_purge_config_needs_critical_confirmation(installed: Harness) -> None:
    with pytest.raises(AbortedError):
        _uninstall(installed, "all", ctx=installed.make_ctx(assume_yes=False), purge_config=True)
    assert (installed.root / "etc/local-ai/config.yaml").exists()
    _uninstall(installed, "all", purge_config=True)
    assert not (installed.root / "etc/local-ai/config.yaml").exists()
    assert not (installed.root / "etc/local-ai/tokens/api.token").exists()
    assert list((installed.root / "var/lib/local-ai/journal").glob("*.json"))  # never purged


def test_purge_models_deletes_store_after_commit(installed: Harness) -> None:
    ctx = installed.make_ctx()
    store = installed.root / "var/lib/local-ai/models/org/tiny/" / ("a" * 40)
    store.mkdir(parents=True)
    (store / "tiny.gguf").write_bytes(b"x")
    lock = ModelLock(ctx.paths.models_lock)
    lock.entries = [
        LockEntry(id="org/tiny", source="hf", repo="org/tiny", sha="a" * 40,
                  files=[LockedFile(path="tiny.gguf", size=1, sha256="c" * 64)],
                  installed_at="2026-12-15T00:00:00Z", store_path=str(store))
    ]  # fmt: skip
    ctx.paths.models_lock.write_bytes(lock.to_bytes())
    ManagedFiles(ctx.paths).record(ctx.paths.models_lock, sha256_file(ctx.paths.models_lock))
    _uninstall(installed, "runtime", purge_models=True)
    assert not store.exists()
    assert not ctx.paths.models_lock.exists()
    assert not list((ctx.paths.models / ".trash").glob("*/*"))


def test_nothing_to_uninstall(harness: Harness) -> None:
    report = _uninstall(harness, "runtime")
    assert report.op_id is None  # type: ignore[attr-defined]
    assert harness.runner.calls == []


def test_cli_json_and_exit_codes(installed: Harness) -> None:
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = AppContext(
            console=Console(no_color=True),
            paths=Paths(installed.root),
            runner=installed.runner,
            assume_yes=True,
            interactive=False,
        )

    root.add_typer(uninstall_cli.app, name="uninstall")
    res = CliRunner().invoke(root, ["uninstall", "--component", "runtime", "--dry-run", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout[res.stdout.index("{") :])
    assert payload["components"] == ["runtime"]
    assert installed.unit.exists()
    res = CliRunner().invoke(root, ["uninstall", "--component", "nope"])
    assert res.exit_code == int(ExitCode.USAGE)
