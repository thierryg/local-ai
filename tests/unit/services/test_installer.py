from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from local_ai_infra.core.errors import (
    AbortedError,
    CommandError,
    ConflictError,
    ExitCode,
    InterruptedOperation,
    PrecheckError,
    UnsupportedError,
    UsageError,
    VerificationError,
)
from local_ai_infra.hardware.readiness import Verdict
from local_ai_infra.runtimes.llamacpp import LlamaCpp
from local_ai_infra.services import installer as installer_mod
from tests.unit.services.conftest import Harness

UNIT = "local-ai-llama.service"
MUTATING = ("useradd", "groupadd", "userdel", "apt-get")


def _mutating_calls(calls: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
    readonly = {"is-active", "is-enabled", "cat"}
    out = []
    for call in calls:
        if call[0] in MUTATING or (call[0] == "systemctl" and call[1] not in readonly):
            out.append(call)
        if "env" in call[:1]:
            out.append(call)
    return out


def _journal(h: Harness, op_id: str) -> dict[str, object]:
    path = h.root / "var/lib/local-ai/journal" / f"{op_id}.json"
    data: dict[str, object] = json.loads(path.read_text())
    return data


# -- happy path, plan and idempotency -------------------------------------------------------


def test_first_install(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK, report.warnings
    calls = harness.runner.calls
    assert any(c[0] == "useradd" and c[-1] == "local-ai" for c in calls)
    assert ("systemctl", "daemon-reload") in calls
    assert ("systemctl", "enable", "--now", UNIT) in calls
    assert harness.unit.exists()
    token = harness.root / "etc/local-ai/tokens/api.token"
    assert oct(token.stat().st_mode & 0o777) == "0o640"
    assert oct(token.parent.stat().st_mode & 0o777) == "0o750"
    # Traversable (not listable) by the Caddy account, which must reach etc/local-ai/caddy/.
    assert oct((harness.root / "etc/local-ai").stat().st_mode & 0o777) == "0o751"
    assert token.read_text().startswith("lai_")
    config = yaml.safe_load((harness.root / "etc/local-ai/config.yaml").read_text())
    assert config["models"]["selected"] == [{"id": "org/tiny-model"}]
    presets = (harness.root / "etc/local-ai/llama.cpp/models.ini").read_text()
    assert "[tiny-model]" in presets
    assert report.changed
    assert report.op_id is not None
    assert _journal(harness, report.op_id)["status"] == "committed"
    assert report.endpoints == ["http://127.0.0.1:9931", "http://127.0.0.1:8081"]
    assert [s.name for s in report.stages] == [
        "start", "preflight", "questions", "plan", "apply", "verify", "summary",
    ]  # fmt: skip
    assert "hugepages" in report.requires_reboot
    # the token value is never printed
    assert token.read_text().strip() not in harness.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]


def test_plan_rendering(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",))
    categories = {step.category for step in report.plan}
    assert {"package", "user", "directory", "file", "token", "runtime", "unit", "port",
            "model", "monitoring", "web", "tuning", "profile"} <= categories  # fmt: skip
    profile = next(s for s in report.plan if s.category == "profile")
    assert "--flash-attn on" in profile.detail
    assert any(s.item == "127.0.0.1:9931" for s in report.plan)
    output = harness.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    assert "Installation plan" in output
    assert "--flash-attn on" in harness.unit.read_text()


def test_second_run_is_unchanged(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    harness.installed_script()
    harness.runner.calls.clear()
    report = harness.run()  # models now come from config.yaml
    assert not report.changed
    assert report.op_id is not None
    assert not (harness.root / "var/lib/local-ai/journal" / f"{report.op_id}.json").exists()
    assert _mutating_calls(harness.runner.calls) == []
    output = harness.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    assert "unchanged" in output


def test_dry_run_changes_nothing(harness: Harness) -> None:
    harness.first_run_script()
    before = sorted(p.relative_to(harness.root) for p in harness.root.rglob("*"))
    harness.runner.dry_run = True  # as CommandRunner(dry_run=ctx.dry_run) in production
    report = harness.run(ctx=harness.make_ctx(dry_run=True))
    after = sorted(p.relative_to(harness.root) for p in harness.root.rglob("*"))
    assert before == after
    assert _mutating_calls(harness.runner.calls) == []
    assert not report.changed


# -- failures and rollback ---------------------------------------------------------------------


def test_conflict_on_unmanaged_config(harness: Harness) -> None:
    harness.first_run_script()
    config = harness.root / "etc/local-ai/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("# operator file\nruntimes:\n  llama_cpp:\n    models_max: 2\n")
    with pytest.raises(ConflictError, match="not created by local-ai"):
        harness.run(models=("org/tiny-model",))
    assert config.read_text().startswith("# operator file")
    assert ("userdel", "local-ai") in harness.runner.calls  # rolled back
    assert not harness.unit.exists()


def test_unmanaged_config_left_alone_when_equivalent(harness: Harness) -> None:
    harness.first_run_script()
    config = harness.root / "etc/local-ai/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("# operator file\nruntimes:\n  llama_cpp:\n    models_max: 2\n")
    # --no-chat: enabling the default chat would change the effective settings (conflict).
    harness.run(no_chat=True)
    assert config.read_text().startswith("# operator file")
    assert "--models-max 2" in harness.unit.read_text()


def test_force_replaces_unmanaged_config(harness: Harness) -> None:
    harness.first_run_script()
    config = harness.root / "etc/local-ai/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("runtimes:\n  llama_cpp:\n    models_max: 2\n")
    harness.run(ctx=harness.make_ctx(force=True), models=("org/tiny-model",))
    assert "org/tiny-model" in config.read_text()
    assert list((harness.root / "var/backups/local-ai").rglob("config.yaml"))


def test_rollback_on_apply_failure(harness: Harness) -> None:
    harness.first_run_script()
    harness.runner.script[("systemctl", "enable")] = (1, "", "unit failed")
    with pytest.raises(CommandError):
        harness.run(models=("org/tiny-model",))
    calls = harness.runner.calls
    assert ("userdel", "local-ai") in calls
    assert calls[-1] == ("systemctl", "daemon-reload")  # final hook after files restored
    for path in ("etc/systemd/system/local-ai-llama.service", "etc/local-ai/config.yaml",
                 "etc/local-ai/tokens/api.token", "etc/local-ai/llama.cpp/models.ini"):  # fmt: skip
        assert not (harness.root / path).exists(), path
    assert not (harness.root / "opt/local-ai/llama.cpp/current").is_symlink()
    [journal] = list((harness.root / "var/lib/local-ai/journal").glob("*.json"))
    assert json.loads(journal.read_text())["status"] == "rolled-back"


def test_rollback_on_verification_failure(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/health"] = 503
    with pytest.raises(VerificationError) as info:
        harness.run()
    assert info.value.exit_code is ExitCode.VERIFY
    assert ("systemctl", "disable", "--now", UNIT) in harness.runner.calls
    assert not harness.unit.exists()


def test_verification_detects_lan_binding(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.first_run_script()
    monkeypatch.setattr(installer_mod, "listening_addresses", lambda c, p: ["0.0.0.0"])  # noqa: S104
    with pytest.raises(VerificationError, match="non-loopback"):
        harness.run()


def test_verification_rejects_bad_token(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/v1/models"] = 401
    with pytest.raises(VerificationError, match="401"):
        harness.run()


def test_no_rollback_keeps_changes(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/health"] = 503
    with pytest.raises(VerificationError):
        harness.run(ctx=harness.make_ctx(rollback=False))
    assert harness.unit.exists()
    [journal] = list((harness.root / "var/lib/local-ai/journal").glob("*.json"))
    assert json.loads(journal.read_text())["status"] == "failed-no-rollback"


def test_sigint_rolls_back(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    harness.first_run_script()

    def interrupted(self: LlamaCpp, ctx: object, tx: object, models: object, **kw: object) -> None:
        raise InterruptedOperation("received signal SIGINT")

    monkeypatch.setattr(LlamaCpp, "configure", interrupted)
    with pytest.raises(InterruptedOperation) as info:
        harness.run()
    assert info.value.exit_code == 130
    assert ("userdel", "local-ai") in harness.runner.calls
    assert not (harness.root / "etc/local-ai/config.yaml").exists()


# -- preflight -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("os_release", "allowed"),
    [
        ('ID=debian\nVERSION_ID="11"\nPRETTY_NAME="Debian 11"\n', False),
        ("ID=gentoo\nPRETTY_NAME=Gentoo\n", False),
    ],
)
def test_unsupported_tier_refused(harness: Harness, os_release: str, allowed: bool) -> None:
    (harness.root / "etc/os-release").write_text(os_release)
    with pytest.raises(UnsupportedError):
        harness.run()
    assert not (harness.root / "etc/local-ai").exists()
    assert harness.runner.calls == [] or all(c[0] != "useradd" for c in harness.runner.calls)


def test_tier3_allowed_with_flag(harness: Harness) -> None:
    (harness.root / "etc/os-release").write_text("ID=arch\nPRETTY_NAME=Arch\n")
    harness.first_run_script()
    harness.runner.script[("pacman", "-Q")] = (0, "", "")
    report = harness.run()  # Arch is Tier 2
    assert report.changed
    (harness.root / "etc/os-release").write_text("ID=manjaro\nPRETTY_NAME=Manjaro\n")
    with pytest.raises(UnsupportedError):
        harness.run()
    report = harness.run(allow_unsupported=True)
    assert any("Tier 3" in w for w in report.warnings)


@pytest.mark.parametrize(
    ("verdict", "code"),
    [
        ("READY", ExitCode.OK),
        ("READY_WITH_WARNINGS", ExitCode.DEGRADED),
        ("NOT_READY", ExitCode.PRECHECK),
    ],
)
def test_check_only_exit_codes(harness: Harness, verdict: str, code: ExitCode) -> None:
    harness.fakes.verdict = verdict
    report = harness.run(check_only=True)
    assert report.exit_code is code
    assert [s.name for s in report.stages] == ["start", "preflight"]
    assert not (harness.root / "etc/local-ai").exists()
    assert _mutating_calls(harness.runner.calls) == []


@pytest.mark.parametrize(
    ("verdict", "code"),
    [
        (Verdict.READY, ExitCode.OK),
        (Verdict.READY_WITH_WARNINGS, ExitCode.DEGRADED),
        (Verdict.NOT_READY, ExitCode.PRECHECK),
    ],
)
def test_check_only_accepts_the_real_verdict_enum(
    harness: Harness, verdict: Verdict, code: ExitCode
) -> None:
    """hardware.readiness returns a StrEnum with lower-case values, not upper-case strings:
    a READY_WITH_WARNINGS host must not be reported (and refused) as NOT_READY."""
    harness.fakes.verdict = verdict
    report = harness.run(check_only=True)
    assert report.exit_code is code
    assert report.verdict == verdict.name


def test_not_ready_stops_unless_forced(harness: Harness) -> None:
    harness.fakes.verdict = "NOT_READY"
    harness.first_run_script()
    with pytest.raises(PrecheckError) as info:
        harness.run()
    assert info.value.exit_code is ExitCode.PRECHECK
    assert not harness.unit.exists()
    report = harness.run(ctx=harness.make_ctx(force=True))
    assert report.changed
    assert any("NOT_READY" in w for w in report.warnings)


def test_skip_check(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(skip_check=True)
    assert "run_system_check" not in harness.fakes.calls


def test_systemd_absent(harness: Harness) -> None:
    harness.runner.available.clear()
    with pytest.raises(UnsupportedError, match="systemd"):
        harness.run()
    assert not (harness.root / "etc/local-ai").exists()


def test_hardware_module_missing_requires_skip_check(harness: Harness) -> None:
    harness.fakes.missing.add("local_ai_infra.hardware")
    with pytest.raises(PrecheckError, match="unavailable") as info:
        harness.run()
    assert "--skip-check" in (info.value.hint or "")


# -- confirmations ----------------------------------------------------------------------------


def test_non_interactive_without_yes_aborts(harness: Harness) -> None:
    harness.first_run_script()
    with pytest.raises(AbortedError):
        harness.run(ctx=harness.make_ctx(assume_yes=False))
    assert not harness.unit.exists()


def test_expose_lan_is_critical_and_keeps_runtime_on_loopback(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(expose_lan=True)
    config = yaml.safe_load((harness.root / "etc/local-ai/config.yaml").read_text())
    assert config["server"]["allow_lan"] is True
    assert "--host 127.0.0.1" in harness.unit.read_text()
    assert any(s.category == "exposure" for s in report.plan)
    output = harness.runner.console.rich.file.getvalue()  # type: ignore[attr-defined]
    assert "critical confirmation given by --yes" in output


# -- optional components (monitoring, web console, tuning) -------------------------------------


def test_optional_components_installed_in_transaction(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(admin_password_file=Path("/root/pw"), web_port=9443)
    calls = harness.fakes.calls
    assert "install_monitoring_stack:prometheus,alloy" in calls
    assert "install_web_console" in calls
    assert calls.index("apply_optimizations") < calls.index(
        "install_monitoring_stack:prometheus,alloy"
    )
    assert calls.index("collect_web_setup") < calls.index("apply_optimizations")
    assert "select_optimizations:balanced" in calls


def test_optional_check_failure_is_degraded_not_rollback(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.monitoring_ok = False
    harness.fakes.web_ok = False
    report = harness.run()
    assert report.exit_code is ExitCode.DEGRADED
    assert harness.unit.exists()
    assert (harness.root / "etc/local-ai/monitoring.marker").exists()


def test_optional_component_rollback_with_runtime_failure(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/health"] = 503
    with pytest.raises(VerificationError):
        harness.run()
    assert not (harness.root / "etc/local-ai/monitoring.marker").exists()


def test_all_ok_exit_zero(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.verdict = "READY"
    report = harness.run(models=("org/tiny-model",), tune_exclude=("hugepages",))
    assert report.exit_code is ExitCode.OK, report.warnings
    assert report.requires_reboot == []


def test_disable_optional_components(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(no_monitoring=True, no_web=True, no_tuning=True)
    assert not {s.category for s in report.plan} & {"monitoring", "web", "tuning", "profile"}
    assert "plan_monitoring_stack" not in harness.fakes.calls
    assert "--flash-attn" not in harness.unit.read_text()


def test_monitoring_stack_none_setting(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCAL_AI__MONITORING__STACK", "none")
    harness.first_run_script()
    harness.run()
    assert "plan_monitoring_stack" not in harness.fakes.calls


def test_monitoring_component_filter(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(monitoring_components=("alloy",))
    assert "install_monitoring_stack:alloy" in harness.fakes.calls
    with pytest.raises(UsageError, match="promtail"):
        harness.run(monitoring_components=("promtail",))


def test_missing_optional_modules_degrade(harness: Harness) -> None:
    harness.first_run_script()
    harness.fakes.missing |= {
        "local_ai_infra.monitoring.stack",
        "local_ai_infra.webadmin.setup",
        "local_ai_infra.tuning",
    }
    report = harness.run()
    assert report.exit_code is ExitCode.DEGRADED
    assert report.changed


def test_interactive_model_selection(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(select_models=True)
    assert "select_models_interactively" in harness.fakes.calls


def test_invalid_model_id(harness: Harness) -> None:
    with pytest.raises(UsageError, match="invalid model id"):
        harness.run(models=("../etc/passwd",))


# -- API front (I-1) ---------------------------------------------------------------------------

API_UNIT = "local-ai-api.service"


def test_api_front_unit_site_and_caddy_reload(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.OK, report.warnings
    unit = harness.root / "etc/systemd/system" / API_UNIT
    assert "User=local-ai" in unit.read_text()
    assert oct(unit.stat().st_mode & 0o777) == "0o644"
    calls = harness.runner.calls
    assert ("systemctl", "enable", "--now", API_UNIT) in calls
    site = harness.root / "etc/local-ai/caddy/conf.d/api-front.caddy"
    text = site.read_text()
    assert ":8443 {" in text
    assert "reverse_proxy 127.0.0.1:8081" in text
    assert ("systemctl", "reload-or-restart", "local-ai-caddy.service") in calls
    assert "http://127.0.0.1:8081" in report.endpoints
    assert any(s.category == "unit" and s.item == API_UNIT for s in report.plan)


def test_api_front_second_run_does_not_reload_caddy(harness: Harness) -> None:
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    harness.installed_script()
    harness.runner.calls.clear()
    report = harness.run(models=("org/tiny-model",))
    assert not report.changed
    assert ("systemctl", "reload-or-restart", "local-ai-caddy.service") not in harness.runner.calls


def test_api_front_rolled_back_with_install(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/health"] = 500
    with pytest.raises(VerificationError):
        harness.run(models=("org/tiny-model",), health_timeout=0.0)
    assert not (harness.root / "etc/systemd/system" / API_UNIT).exists()
    assert not (harness.root / "etc/local-ai/caddy/conf.d/api-front.caddy").exists()
    assert ("systemctl", "disable", "--now", API_UNIT) in harness.runner.calls


def test_no_api_front_option(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",), no_api_front=True)
    assert not (harness.root / "etc/systemd/system" / API_UNIT).exists()
    assert all(API_UNIT not in c for c in harness.runner.calls)
    assert report.exit_code is ExitCode.OK


def test_api_front_loopback_only_without_web(harness: Harness) -> None:
    harness.first_run_script()
    report = harness.run(models=("org/tiny-model",), no_web=True)
    assert (harness.root / "etc/systemd/system" / API_UNIT).exists()
    assert not (harness.root / "etc/local-ai/caddy/conf.d/api-front.caddy").exists()
    assert any("loopback only" in w for w in report.warnings)
    assert report.exit_code is ExitCode.OK  # informational, not degraded
    assert any("loopback only" in s.detail for s in report.plan if s.item == API_UNIT)


def test_api_front_not_ready_is_degraded_not_rollback(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/readyz"] = 503
    report = harness.run(models=("org/tiny-model",))
    assert report.exit_code is ExitCode.DEGRADED
    assert (harness.root / "etc/systemd/system" / API_UNIT).exists()
    assert any("/readyz" in w for w in report.warnings)


def test_existing_tokens_dir_upgraded_to_0750(harness: Harness) -> None:
    tokens = harness.root / "etc/local-ai/tokens"
    tokens.mkdir(parents=True)
    tokens.chmod(0o700)
    secret = tokens / "grafana-admin"
    secret.write_text("x\n")
    secret.chmod(0o600)
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    assert oct(tokens.stat().st_mode & 0o777) == "0o750"
    assert oct(secret.stat().st_mode & 0o777) == "0o600"  # other secrets stay root-only


def test_existing_etc_dir_made_traversable(harness: Harness) -> None:
    """A host installed with /etc/local-ai 0750: Caddy (local-ai-caddy) got 'permission
    denied' on its Caddyfile. The next install fixes the mode; the tokens stay closed."""
    etc = harness.root / "etc/local-ai"
    etc.mkdir(parents=True)
    etc.chmod(0o750)
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    assert oct(etc.stat().st_mode & 0o777) == "0o751"
    assert oct((etc / "tokens").stat().st_mode & 0o777) == "0o750"


@pytest.mark.parametrize("existing", [None, 0o750])
def test_log_dir_writable_by_the_services(harness: Harness, existing: int | None) -> None:
    """The operation log creates /var/log/local-ai root:root 0750 before the transaction:
    the console and the chat could not write web-audit.log / chat-audit.log."""
    logs = harness.root / "var/log/local-ai"
    if existing is not None:
        logs.mkdir(parents=True)
        logs.chmod(existing)
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    assert oct(logs.stat().st_mode & 0o7777) == "0o1770"


def test_tokens_dir_mode_restored_on_failed_install(harness: Harness) -> None:
    tokens = harness.root / "etc/local-ai/tokens"
    tokens.mkdir(parents=True)
    tokens.chmod(0o700)
    harness.first_run_script()
    harness.http_status["/health"] = 500
    with pytest.raises(VerificationError):
        harness.run(models=("org/tiny-model",))
    assert oct(tokens.stat().st_mode & 0o777) == "0o700"


def test_new_wheel_restarts_the_tool_services(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pip install of a new wheel + local-ai install: the chat service kept the old code."""
    build = {"version": "1.0", "build": "aaa"}
    monkeypatch.setattr(installer_mod, "tool_build", lambda: dict(build))
    monkeypatch.setattr(installer_mod.systemd, "systemd_available", lambda _ctx: True)
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    restarts = [c for c in harness.runner.calls if c[:2] == ("systemctl", "restart")]
    assert not [c for c in restarts if c[2] in installer_mod.TOOL_UNITS]  # first install
    marker = harness.root / "var/lib/local-ai/tool-build.json"
    assert json.loads(marker.read_text())["build"] == "aaa"

    harness.installed_script()
    harness.runner.script[("systemctl", "is-active")] = (0, "active\n", "")
    harness.runner.calls.clear()
    harness.run(models=("org/tiny-model",))  # same build: nothing restarted for it
    assert ("systemctl", "restart", "local-ai-chat.service") not in harness.runner.calls

    build["build"] = "bbb"
    harness.runner.calls.clear()
    harness.run(models=("org/tiny-model",))
    units = harness.root / "etc/systemd/system"
    installed = [u for u in installer_mod.TOOL_UNITS if (units / u).exists()]
    assert installed  # at least the API front in this harness
    for unit in installer_mod.TOOL_UNITS:
        restarted = ("systemctl", "restart", unit) in harness.runner.calls
        assert restarted is (unit in installed), unit
    assert json.loads(marker.read_text())["build"] == "bbb"


def test_console_state_dirs(harness: Harness) -> None:
    """The console (service account) journals its own transactions, keeps its job state and
    reads the model catalog and the tuning state: /admin/models, playground and benchmarks
    answered 500, the tuning page "Permission denied"."""
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    state = harness.root / "var/lib/local-ai"
    assert oct((state / "journal").stat().st_mode & 0o7777) == "0o1770"
    assert oct((state / "catalog").stat().st_mode & 0o7777) == "0o750"
    assert (state / "web").is_dir()
    # GPU live & host tuning page: "Permission denied: .../tuning/applied.json".
    assert oct((state / "tuning").stat().st_mode & 0o7777) == "0o750"


def test_ssh_guard_installs_fail2ban_before_the_jail(harness: Harness) -> None:
    """The real install failed with 'fail2ban-client: not found': the planned package list
    was rebuilt after the SSH guard had added fail2ban to it."""
    harness.first_run_script()
    harness.runner.available |= {"systemctl", "fail2ban-client"}
    report = harness.run(models=("org/tiny-model",), no_ssh_guard=False)
    assert any(s.category == "ssh-guard" for s in report.plan)
    packages = " ".join(s.item for s in report.plan if s.category == "package")
    assert "fail2ban" in packages
    assert (harness.root / "etc/fail2ban/jail.d/local-ai.conf").is_file()
