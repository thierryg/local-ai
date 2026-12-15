"""Apply with timed rollback, confirm from a new session, rollback, refusals, CLI."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from local_ai_infra.cli import firewall as firewall_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConflictError,
    PrecheckError,
    UnsupportedError,
    VerificationError,
)
from local_ai_infra.firewall import (
    apply_firewall,
    confirm_firewall,
    plan_firewall,
    rollback_firewall,
    verify_firewall,
)
from local_ai_infra.firewall.backends import NftablesBackend, UfwBackend
from local_ai_infra.firewall.backends.base import FAIL, OK, Check
from local_ai_infra.firewall.service import load_op, timer_unit
from tests.conftest import FakeRunner
from tests.unit.firewall.conftest import Host

NFT = "/usr/bin/nft"
SESSION = "203.0.113.7 50000 198.51.100.2 22"
OPERATOR_TABLE = "table inet filter {\n\tchain input {\n\t\ttype filter hook input priority filter; policy accept;\n\t}\n}\n"  # noqa: E501


@pytest.fixture
def nft_host(host: Host, monkeypatch: pytest.MonkeyPatch) -> Host:
    """Debian with an operator nftables table (nftables is the active manager)."""
    host.distro("debian").tools("nft", "systemd-run")
    host.script("nft", "list", "ruleset", out=OPERATOR_TABLE)  # detection
    host.script(NFT, "list", "ruleset", out=OPERATOR_TABLE)  # snapshot
    host.ssh_session(SESSION)
    monkeypatch.setattr(
        NftablesBackend, "verify", lambda self, policy: [Check("nft rules", OK, "present")]
    )
    return host


def rules_file(host: Host) -> Path:
    return host.root / "etc/local-ai/firewall/local-ai.nft"


def index(calls: list[tuple[str, ...]], *prefix: str) -> int:
    return next(i for i, c in enumerate(calls) if c[: len(prefix)] == prefix)


def test_apply_schedules_rollback_before_any_change(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    plan = plan_firewall(root_ctx)
    assert (plan.backend, plan.enable, plan.skipped) == ("nftables", False, None)
    result = apply_firewall(root_ctx, plan)
    assert result.applied
    assert result.op_id
    op = result.op_id
    calls = fake_runner.calls
    timer = calls[index(calls, "systemd-run")]
    assert f"--unit={timer_unit(op)}" in timer
    assert "--on-active=300s" in timer
    assert timer[-4:] == ("firewall", "rollback", op, "--auto")
    assert index(calls, "systemd-run") < index(calls, NFT, "-f")
    state = load_op(root_ctx, op)
    assert state["status"] == "pending"
    assert state["ssh_connection"] == SESSION
    snapshot = Path(state["snapshot"])
    assert (snapshot / "nft-ruleset.nft").read_text() == OPERATOR_TABLE
    text = rules_file(nft_host).read_text()
    assert "ip saddr 203.0.113.7 tcp dport 22 accept" in text  # current session kept
    assert "tcp dport 22 accept" in text
    assert "policy accept;" in text
    assert result.confirm_command == f"sudo local-ai firewall confirm {op}"


def test_confirm_needs_a_new_connection_then_persists(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    op = apply_firewall(root_ctx, plan_firewall(root_ctx)).op_id
    assert op is not None
    with pytest.raises(PrecheckError, match="NEW SSH connection"):
        confirm_firewall(root_ctx, op)
    nft_host.ssh_session("203.0.113.7 50001 198.51.100.2 22")
    result = confirm_firewall(root_ctx, op)
    assert result == {"op_id": op, "status": "confirmed", "persisted": True}
    calls = fake_runner.calls
    assert ("systemctl", "stop", f"{timer_unit(op)}.timer") in calls
    assert ("systemctl", "enable", "local-ai-firewall.service") in calls
    unit = nft_host.root / "etc/systemd/system/local-ai-firewall.service"
    assert f"ExecStart={NFT} -f /etc/local-ai/firewall/local-ai.nft" in unit.read_text()
    # the timer fires anyway (race): nothing happens once confirmed
    assert rollback_firewall(root_ctx, op, auto=True)["status"] == "confirmed"
    assert not any(c[:2] == (NFT, "delete") for c in fake_runner.calls)


def test_rollback_restores_snapshot(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    op = apply_firewall(root_ctx, plan_firewall(root_ctx)).op_id
    assert rules_file(nft_host).exists()
    result = rollback_firewall(root_ctx, op, auto=True)
    assert result["status"] == "rolled-back"
    assert (NFT, "delete", "table", "inet", "local_ai") in fake_runner.calls
    assert not rules_file(nft_host).exists()  # created by the operation: removed
    assert load_op(root_ctx, str(op))["rollback_reason"] == "timeout"


def test_rollback_restores_previous_table(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    previous = "table inet local_ai {\n\tchain input {\n\t}\n}\n"
    nft_host.script(NFT, "list", "table", "inet", "local_ai", out=previous)
    op = apply_firewall(root_ctx, plan_firewall(root_ctx)).op_id
    rollback_firewall(root_ctx, op)
    restore = Path(load_op(root_ctx, str(op))["snapshot"]) / "restore-local_ai.nft"
    assert restore.read_text().endswith(previous)
    assert (NFT, "-f", str(restore)) in fake_runner.calls


def test_pending_operation_blocks_a_new_apply(root_ctx: AppContext, nft_host: Host) -> None:
    apply_firewall(root_ctx, plan_firewall(root_ctx))
    with pytest.raises(ConflictError, match="waiting for confirmation"):
        apply_firewall(root_ctx, plan_firewall(root_ctx))


def test_setsid_watchdog_without_systemd(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    (nft_host.root / "run/systemd/system").rmdir()
    nft_host.tools("setsid")
    op = apply_firewall(root_ctx, plan_firewall(root_ctx)).op_id
    watchdog = next(c for c in fake_runner.calls if c[0] == "setsid")
    assert watchdog[1] == "--fork"
    assert watchdog[-3:] == ("watchdog", op, "300")


def test_no_scheduler_no_change(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    fake_runner.available.discard("systemd-run")
    with pytest.raises(UnsupportedError, match="automatic rollback"):
        apply_firewall(root_ctx, plan_firewall(root_ctx))
    assert not any(c[:2] == (NFT, "-f") for c in fake_runner.calls)


def test_failed_verification_rolls_back(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        NftablesBackend, "verify", lambda self, policy: [Check("nft rules", FAIL, "missing")]
    )
    with pytest.raises(VerificationError):
        apply_firewall(root_ctx, plan_firewall(root_ctx))
    assert (NFT, "delete", "table", "inet", "local_ai") in fake_runner.calls
    assert not rules_file(nft_host).exists()


def test_dry_run_changes_nothing(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    plan = plan_firewall(root_ctx)
    root_ctx.dry_run = fake_runner.dry_run = True
    result = apply_firewall(root_ctx, plan)
    assert not result.applied
    assert not rules_file(nft_host).exists()
    assert not (nft_host.root / "var/lib/local-ai/firewall").exists()
    assert not any(c[0] == "systemd-run" or c[:2] == (NFT, "-f") for c in fake_runner.calls)


def test_no_manager_needs_explicit_opt_in(
    root_ctx: AppContext, host: Host, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.distro("ubuntu").tools("ufw", "systemd-run")
    plan = plan_firewall(root_ctx)
    assert plan.enable
    assert plan.backend == "ufw"
    assert "--enable-manager" in (plan.skipped or "")
    assert not apply_firewall(root_ctx, plan).applied
    assert not any(c[0] == "ufw" and "enable" in c for c in fake_runner.calls)
    monkeypatch.setattr(UfwBackend, "verify", lambda self, policy: [])
    root_ctx.assume_yes = True  # critical confirmation answered by --yes
    result = apply_firewall(root_ctx, plan_firewall(root_ctx), enable_manager=True)
    assert result.applied
    ufw = [
        " ".join(c)
        for c in fake_runner.calls
        if c[0] == "ufw" and c[1] not in ("--dry-run", "status")
    ]
    assert ufw[0] == "ufw default deny incoming"
    assert ufw[-1] == "ufw --force enable"
    assert load_op(root_ctx, str(result.op_id))["enabled_manager"] is True


def test_critical_confirmation_required_non_interactive(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    root_ctx.assume_yes = False
    with pytest.raises(Exception, match="confirmation required"):
        apply_firewall(root_ctx, plan_firewall(root_ctx))
    assert not any(c[0] == "systemd-run" for c in fake_runner.calls)


def test_ufw_rollback_restores_rule_files(
    root_ctx: AppContext, host: Host, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.tools("ufw", "systemd-run").script("ufw", "status", out="Status: active\n")
    host.write("/etc/ufw/user.rules", "OLD v4\n").write("/etc/ufw/user6.rules", "OLD v6\n")
    monkeypatch.setattr(UfwBackend, "verify", lambda self, policy: [])
    op = apply_firewall(root_ctx, plan_firewall(root_ctx)).op_id
    host.write("/etc/ufw/user.rules", "NEW v4\n")  # what ufw wrote while applying
    rollback_firewall(root_ctx, op)
    assert (host.root / "etc/ufw/user.rules").read_text() == "OLD v4\n"
    assert ("ufw", "reload") in fake_runner.calls


def test_verify_flags_non_loopback_listener(root_ctx: AppContext, nft_host: Host) -> None:
    nft_host.script("ss", "-Htln", out="LISTEN 0 4096 0.0.0.0:9931 0.0.0.0:*\n"
                    "LISTEN 0 4096 127.0.0.1:8081 0.0.0.0:*\n")  # fmt: skip
    checks = verify_firewall(root_ctx)
    assert any(c.name == "port 9931" and c.status == "WARN" for c in checks)
    assert not any(c.name == "port 8081" for c in checks)


def test_container_published_on_all_addresses(root_ctx: AppContext, nft_host: Host) -> None:
    nft_host.tools("docker").active("docker")
    nft_host.script(
        "docker", "ps", out="web\t0.0.0.0:8080->80/tcp\nvllm\t127.0.0.1:8000->8000/tcp\n"
    )
    plan = plan_firewall(root_ctx)
    assert any("container web" in w and "DOCKER-USER" in w for w in plan.warnings)
    assert not any("vllm" in w for w in plan.warnings)


def test_nixos_prints_snippet_only(
    root_ctx: AppContext, host: Host, fake_runner: FakeRunner
) -> None:
    host.distro("nixos").tools("nft", "systemd-run")
    plan = plan_firewall(root_ctx)
    assert plan.backend == "nixos"
    assert plan.snippet
    assert "networking.firewall" in plan.snippet
    assert not apply_firewall(root_ctx, plan).applied
    assert not any(c[0] == "systemd-run" for c in fake_runner.calls)


# -- CLI --------------------------------------------------------------------------------------
def cli(ctx_obj: AppContext) -> typer.Typer:
    root = typer.Typer()

    @root.callback()
    def _root(ctx: typer.Context) -> None:
        ctx.obj = ctx_obj

    root.add_typer(firewall_cli.app, name="firewall")
    return root


def test_cli_plan_and_detect_json(root_ctx: AppContext, nft_host: Host) -> None:
    out = io.StringIO()
    root_ctx.console._out = out
    result = CliRunner().invoke(cli(root_ctx), ["firewall", "plan", "--json", "-s", "10.0.0.0/8"])
    assert result.exit_code == 0, result.output
    data = json.loads(out.getvalue())
    assert data["backend"] == "nftables"
    assert data["validation"] == "ok"
    out.truncate(0)
    out.seek(0)
    result = CliRunner().invoke(cli(root_ctx), ["firewall", "detect", "--json"])
    assert result.exit_code == 0
    assert json.loads(out.getvalue())["active"] == ["nftables"]


def test_cli_conflict_exit_code(root_ctx: AppContext, host: Host) -> None:
    host.tools("ufw", "nft").active("nftables").script("ufw", "status", out="Status: active\n")
    result = CliRunner().invoke(cli(root_ctx), ["firewall", "plan"])
    assert result.exit_code == 13


def test_uninstall_hook_rolls_back_pending_then_removes(
    root_ctx: AppContext, nft_host: Host, fake_runner: FakeRunner
) -> None:
    from local_ai_infra.firewall import remove_firewall_objects  # noqa: PLC0415

    op = apply_firewall(root_ctx, plan_firewall(root_ctx)).op_id
    nft_host.script(NFT, "list", "table", "inet", "local_ai", out="table inet local_ai {\n}\n")
    with root_ctx.transaction("uninstall") as tx:
        done = remove_firewall_objects(root_ctx, tx)
    assert load_op(root_ctx, str(op))["status"] == "rolled-back"
    assert "deleted table inet local_ai" in done
    assert fake_runner.calls[-1] == (NFT, "delete", "table", "inet", "local_ai")


def test_installer_web_answers_drive_the_ports(root_ctx: AppContext, nft_host: Host) -> None:
    from local_ai_infra.settings.web import WebSettings  # noqa: PLC0415

    answers = WebSettings(public_port=10443, internal_port=8091)
    plan = plan_firewall(root_ctx, web_settings=answers, sources=("10.0.0.0/8",))
    rules = {r.port: r.action for r in plan.policy.rules}
    assert rules[10443] == "restrict"
    assert rules[8091] == "block"
    assert 9443 not in rules


def test_verify_warns_when_no_manager_is_active(root_ctx: AppContext, host: Host) -> None:
    host.distro("ubuntu").tools("ufw")
    checks = verify_firewall(root_ctx)
    assert [(c.name, c.status) for c in checks] == [("firewall manager", "WARN")]
