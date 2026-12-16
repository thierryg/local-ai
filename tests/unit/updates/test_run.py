"""Run orchestration: pre-checks, native step, post-checks, reboot, state, report e-mail."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from typing import Any

import pytest
import yaml

import local_ai_infra.components.updates as comp
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.runner import CommandResult
from local_ai_infra.notify.templates import RenderedMail
from local_ai_infra.settings.updates import UpdatesSettings
from local_ai_infra.updates import report as mail
from local_ai_infra.updates import status, store
from local_ai_infra.updates.checks import Check, Probes
from local_ai_infra.updates.run import RunOptions, diff, in_window, run_update
from tests.conftest import FakeRunner
from tests.unit.updates.conftest import fixture

Make = Callable[[str], AppContext]
DPKG = ("dpkg-query",)
BEFORE = "libc6:amd64\t2.41-12+deb13u5\tii \ncurl:amd64\t8.14.1-2\tii \n"
AFTER = "libc6:amd64\t2.41-12+deb13u6\tii \ncurl:amd64\t8.14.1-2\tii \n"
NOON = dt.datetime(2026, 12, 15, 12, 0, tzinfo=dt.UTC)
NIGHT = dt.datetime(2026, 12, 15, 3, 30, tzinfo=dt.UTC)


class FakeMailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, RenderedMail]] = []

    def send(self, to: str, message: RenderedMail) -> None:
        self.sent.append((to, message))


def sequence(
    monkeypatch: pytest.MonkeyPatch, runner: FakeRunner, prefix: tuple[str, ...], outputs: list[str]
) -> None:
    """Successive outputs for one command (the last one repeats)."""
    original = runner.run
    queue = list(outputs)

    def run(argv: Sequence[str], **kwargs: Any) -> CommandResult:
        result = original(argv, **kwargs)
        if tuple(argv[: len(prefix)]) == prefix:
            out = queue.pop(0) if len(queue) > 1 else queue[0]
            return CommandResult(result.argv, result.returncode, out, result.stderr)
        return result

    monkeypatch.setattr(runner, "run", run)


def health(*snapshots: dict[str, Check]) -> Callable[[AppContext], dict[str, Check]]:
    queue = list(snapshots)
    return lambda _ctx: queue.pop(0) if len(queue) > 1 else queue[0]


def probes(**kw: Any) -> Probes:
    base: dict[str, Any] = {
        "health": health(
            {"unit local-ai-api.service": Check("unit local-ai-api.service", True, "active")}
        ),
        "in_flight": lambda _ctx: 0,
        "free_space": lambda _path: 50_000,
        "stale_units": lambda _ctx, _units: [],
    }
    base.update(kw)
    return Probes(**base)


def recipients(ctx: AppContext, *addresses: str) -> None:
    path = ctx.paths.etc / "smtp.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump({"smtp": {"enabled": False}, "alerts": {"recipients": list(addresses)}})
    )


@pytest.fixture
def debian(distro: Make, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch) -> AppContext:
    ctx = distro("debian13")
    fake_runner.script[("apt", "list", "--upgradable")] = (
        0,
        fixture("apt-list-upgradable.txt"),
        "",
    )
    sequence(monkeypatch, fake_runner, DPKG, [BEFORE, AFTER])
    recipients(ctx, "ops@example.org")
    return ctx


def test_success_changes_report_state_mail_and_rescan(
    debian: AppContext, fake_runner: FakeRunner
) -> None:
    (debian.paths.systemd_units).mkdir(parents=True, exist_ok=True)
    (debian.paths.systemd_units / "local-ai-security-scan.service").write_text("")
    mailer = FakeMailer()
    report = run_update(
        debian, settings=UpdatesSettings(), probes=probes(), mailer=mailer, clock=lambda: NOON
    )
    assert report["result"] == "ok", report["errors"]
    assert ("apt-get", "update", "-q") in fake_runner.calls
    assert ("unattended-upgrade", "-v") in fake_runner.calls
    assert report["packages"]["upgraded"] == [
        {"name": "libc6:amd64", "from": "2.41-12+deb13u5", "to": "2.41-12+deb13u6"}
    ]
    assert report["pending"]["total"] == 7
    assert report["email"]["status"] == "sent"
    to, message = mailer.sent[0]
    assert to == "ops@example.org"
    assert "libc6" in message.text
    assert report["rescan"] == "started"
    assert (
        "systemctl",
        "start",
        "--no-block",
        "local-ai-security-scan.service",
    ) in fake_runner.calls
    saved = store.load_report(debian.paths, report["id"])
    assert saved is not None
    assert saved["result"] == "ok"
    state = store.load_state(debian.paths)
    assert state["last"]["id"] == report["id"]
    assert "alert" not in state
    assert store.read_json(store.pending_file(debian.paths))["total"] == 7


def test_precheck_failure_aborts_before_any_change(
    debian: AppContext, fake_runner: FakeRunner
) -> None:
    mailer = FakeMailer()
    report = run_update(
        debian, settings=UpdatesSettings(), probes=probes(free_space=lambda _p: 10), mailer=mailer
    )
    assert report["result"] == "aborted"
    assert any("free space" in e for e in report["errors"])
    assert not [c for c in fake_runner.calls if c[0] in ("apt-get", "unattended-upgrade")]
    assert mailer.sent
    assert "updates aborted (pre-check)" in mailer.sent[0][1].subject


def test_dpkg_audit_blocks(debian: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("dpkg", "--audit")] = (
        0,
        "The following packages are only half configured",
        "",
    )
    report = run_update(debian, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())
    assert report["result"] == "aborted"


def test_postcheck_regression_alerts_and_banner(debian: AppContext) -> None:
    ok = Check("runtime llama.cpp /health", True, "200")
    bad = Check("runtime llama.cpp /health", False, "connection refused")
    mailer = FakeMailer()
    report = run_update(
        debian,
        settings=UpdatesSettings(),
        probes=probes(health=health({ok.name: ok}, {bad.name: bad})),
        mailer=mailer,
    )
    assert report["result"] == "failed"
    assert report["postchecks"][0]["regression"]
    subject = mailer.sent[0][1].subject
    assert subject.startswith("[local-ai] ACTION REQUIRED")
    assert "never rolled back" in mailer.sent[0][1].text
    assert "libc6" in mailer.sent[0][1].text
    banner = status.banner(debian)
    assert banner is not None
    assert banner["href"].endswith(report["id"])
    # The next good run clears the alert.
    run_update(debian, settings=UpdatesSettings(), probes=probes(), mailer=mailer)
    assert status.banner(debian) is None


def test_preexisting_failure_is_not_a_regression(debian: AppContext) -> None:
    bad = Check("runtime vllm /health", False, "down")
    report = run_update(
        debian,
        settings=UpdatesSettings(),
        probes=probes(health=health({bad.name: bad})),
        mailer=FakeMailer(),
    )
    assert report["result"] == "ok"


def test_native_failure_fails_run(debian: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.script[("unattended-upgrade",)] = (1, "", "E: dpkg was interrupted")
    report = run_update(debian, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())
    assert report["result"] == "failed"
    native = next(n for n in report["native"] if n["argv"][0] == "unattended-upgrade")
    assert native["rc"] == 1


@pytest.mark.parametrize(
    ("policy", "clock", "in_flight", "action"),
    [
        ("never", NIGHT, 0, "none"),
        ("when-required", NOON, 0, "deferred"),
        ("when-required", NIGHT, 2, "deferred"),
        ("when-required", NIGHT, None, "deferred"),
        ("when-required", NIGHT, 0, "scheduled"),
    ],
)
def test_reboot_decision(  # noqa: PLR0917 - parametrized
    debian: AppContext,
    fake_runner: FakeRunner,
    policy: str,
    clock: dt.datetime,
    in_flight: int | None,
    action: str,
) -> None:
    flag = debian.paths.host("/run/reboot-required")
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text("*** System restart required ***\n")
    settings = UpdatesSettings(reboot=policy, reboot_window="03:00-05:00")
    report = run_update(
        debian,
        settings=settings,
        probes=probes(in_flight=lambda _c: in_flight),
        mailer=FakeMailer(),
        clock=lambda: clock,
    )
    assert report["reboot"]["required"] is True
    assert report["reboot"]["action"] == action
    shutdown = [c for c in fake_runner.calls if c[0] == "shutdown"]
    assert bool(shutdown) is (action == "scheduled")
    assert store.load_state(debian.paths)["reboot_required_since"]


def test_new_kernel_without_flag_requires_reboot(
    debian: AppContext, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    modules = debian.paths.host("/usr/lib/modules")
    modules.mkdir(parents=True)
    (modules / "6.12.0-1-amd64").mkdir()
    original = fake_runner.run

    def run(argv: Sequence[str], **kwargs: Any) -> CommandResult:
        if tuple(argv[:2]) == ("unattended-upgrade", "-v"):
            (modules / "6.12.0-2-amd64").mkdir()
        return original(argv, **kwargs)

    monkeypatch.setattr(fake_runner, "run", run)
    report = run_update(debian, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())
    assert report["reboot"]["required"] is True
    assert "6.12.0-2-amd64" in report["reboot"]["reason"]


@pytest.mark.parametrize(
    ("policy", "smtp_mail", "expect"),
    [
        ("on-change", True, "sent"),
        ("errors", True, "not-needed"),
        ("always", True, "sent"),
        ("on-change", False, "smtp-disabled"),
    ],
)
def test_mail_policy(debian: AppContext, policy: str, smtp_mail: bool, expect: str) -> None:
    mailer = FakeMailer() if smtp_mail else None
    report = run_update(
        debian, settings=UpdatesSettings(notify=policy), probes=probes(), mailer=mailer
    )
    assert report["email"]["status"] == expect


def test_no_recipient(debian: AppContext) -> None:
    recipients(debian)
    report = run_update(debian, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())
    assert report["email"]["status"] == "no-recipients"


def test_should_notify_matrix() -> None:
    changed = {"result": "ok", "packages": {"upgraded": [{"name": "a"}]}, "reboot": {}}
    nothing = {"result": "no-change", "packages": {}, "reboot": {}}
    assert mail.should_notify("on-change", changed)
    assert not mail.should_notify("on-change", nothing)
    assert mail.should_notify("always", nothing)
    assert mail.should_notify("errors", {"result": "failed"})
    assert not mail.should_notify("always", {"result": "dry-run"})
    assert not mail.should_notify("always", {"result": "skipped"})


def test_mode_off_timer_is_skipped(debian: AppContext, fake_runner: FakeRunner) -> None:
    report = run_update(
        debian,
        settings=UpdatesSettings(mode="off"),
        options=RunOptions(trigger="timer"),
        probes=probes(),
        mailer=FakeMailer(),
    )
    assert report["result"] == "skipped"
    assert not fake_runner.calls


def test_notify_mode_lists_only(debian: AppContext, fake_runner: FakeRunner) -> None:
    report = run_update(
        debian, settings=UpdatesSettings(mode="notify"), probes=probes(), mailer=FakeMailer()
    )
    assert report["result"] == "notify"
    assert not [c for c in fake_runner.calls if c[0] == "unattended-upgrade"]


def test_dry_run_installs_nothing(debian: AppContext, fake_runner: FakeRunner) -> None:
    mailer = FakeMailer()
    report = run_update(
        debian,
        settings=UpdatesSettings(),
        options=RunOptions(dry_run=True),
        probes=probes(),
        mailer=mailer,
    )
    assert report["result"] == "dry-run"
    assert not mailer.sent
    assert ("unattended-upgrade", "-v", "--dry-run") in fake_runner.calls
    assert ("unattended-upgrade", "-v") not in fake_runner.calls


def test_held_security_tracked(debian: AppContext, fake_runner: FakeRunner) -> None:
    held = (
        fixture("apt-list-upgradable.txt")
        + "nvidia-driver/stable-security 580.2 amd64 [upgradable from: 580.1]\n"
    )
    fake_runner.script[("apt", "list", "--upgradable")] = (0, held, "")
    report = run_update(debian, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())
    assert report["held_security"] == ["nvidia-driver"]
    state = store.load_state(debian.paths)
    assert state["held_security"] == ["nvidia-driver"]
    assert state["held_security_since"]


def test_explicit_packages_and_held(debian: AppContext, fake_runner: FakeRunner) -> None:
    held = (
        fixture("apt-list-upgradable.txt")
        + "nvidia-driver/stable 580.2 amd64 [upgradable from: 580.1]\n"
    )
    fake_runner.script[("apt", "list", "--upgradable")] = (0, held, "")
    opts = RunOptions(
        scope="packages", packages=["libc6", "nvidia-driver"], trigger="console", actor="alice"
    )
    report = run_update(
        debian, settings=UpdatesSettings(), options=opts, probes=probes(), mailer=FakeMailer()
    )
    assert report["result"] == "refused"
    assert not [c for c in fake_runner.calls if c[:2] == ("apt-get", "install")]
    opts.allow_held = True
    report = run_update(
        debian, settings=UpdatesSettings(), options=opts, probes=probes(), mailer=FakeMailer()
    )
    install = [c for c in fake_runner.calls if c[:2] == ("apt-get", "install")]
    assert install
    assert install[-1][-2:] == ("libc6", "nvidia-driver")
    assert report["actor"] == "alice"


def test_security_scope_excludes_held(debian: AppContext, fake_runner: FakeRunner) -> None:
    held = (
        fixture("apt-list-upgradable.txt")
        + "nvidia-driver/stable-security 580.2 amd64 [upgradable from: 580.1]\n"
    )
    fake_runner.script[("apt", "list", "--upgradable")] = (0, held, "")
    run_update(
        debian,
        settings=UpdatesSettings(),
        options=RunOptions(scope="security", trigger="console"),
        probes=probes(),
        mailer=FakeMailer(),
    )
    install = next(c for c in fake_runner.calls if c[:2] == ("apt-get", "install"))
    assert "libc6" in install
    assert "nvidia-driver" not in install


def test_restart_stale_services(debian: AppContext, fake_runner: FakeRunner) -> None:
    stale = lambda _c, _u: ["local-ai-api.service", "local-ai-llama.service"]  # noqa: E731
    report = run_update(
        debian, settings=UpdatesSettings(), probes=probes(stale_units=stale), mailer=FakeMailer()
    )
    assert ("systemctl", "try-restart", "local-ai-api.service") in fake_runner.calls
    assert ("systemctl", "try-restart", "local-ai-llama.service") not in fake_runner.calls
    assert report["restarts"]["pending"] == ["local-ai-llama.service"]


def test_unsupported_and_notify_only(distro: Make, fake_runner: FakeRunner) -> None:
    alpine = distro("alpine")
    assert (
        run_update(alpine, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())[
            "result"
        ]
        == "unsupported"
    )


def test_arch_notify_only_refuses_install(distro: Make, fake_runner: FakeRunner) -> None:
    ctx = distro("arch")
    fake_runner.script[("checkupdates",)] = (0, "vim 9.1-1 -> 9.1-2\n", "")
    report = run_update(
        ctx, settings=UpdatesSettings(mode="all"), probes=probes(), mailer=FakeMailer()
    )
    assert report["result"] == "notify"
    assert report["pending"]["total"] == 1
    report = run_update(
        ctx,
        settings=UpdatesSettings(),
        options=RunOptions(scope="all", trigger="console"),
        probes=probes(),
        mailer=FakeMailer(),
    )
    assert report["result"] == "refused"


def test_dnf_run(distro: Make, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = distro("rocky9")
    fake_runner.script[("dnf", "-q", "check-update")] = (100, fixture("dnf4-check-update.txt"), "")
    fake_runner.script[("dnf", "-q", "updateinfo")] = (0, fixture("dnf4-updateinfo.txt"), "")
    fake_runner.script[("dnf", "-q", "needs-restarting")] = (1, "", "")
    sequence(monkeypatch, fake_runner, ("rpm",), ["curl.x86_64\t0:1\n", "curl.x86_64\t0:2\n"])
    report = run_update(ctx, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())
    assert report["result"] == "ok"
    assert any(
        c[:2] == ("dnf-automatic", "/etc/local-ai/updates/dnf-automatic.conf")
        for c in fake_runner.calls
    )
    assert report["reboot"]["required"] is True
    assert "RLSA-2026:110819" in report["advisories"]


def test_zypper_rerun_on_103(
    distro: Make, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = distro("leap16")
    patch = ("zypper", "--non-interactive", "patch")
    codes = [103, 0]
    original = fake_runner.run

    def run(argv: Sequence[str], **kwargs: Any) -> CommandResult:
        if tuple(argv[:3]) == patch:
            fake_runner.script[patch] = (codes.pop(0), "", "")
        return original(argv, **kwargs)

    monkeypatch.setattr(fake_runner, "run", run)
    sequence(monkeypatch, fake_runner, ("rpm",), ["a.x86_64\t0:1\n", "a.x86_64\t0:2\n"])
    report = run_update(ctx, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer())
    assert len([c for c in fake_runner.calls if c[:3] == patch]) == 2
    assert report["result"] == "ok"


def test_lock_held_skips(debian: AppContext) -> None:
    with store.run_lock(debian.paths) as acquired:
        assert acquired
        report = run_update(
            debian, settings=UpdatesSettings(), probes=probes(), mailer=FakeMailer()
        )
    assert report["result"] == "skipped"


def test_components_summary_in_report(debian: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    summary = {
        "checked_at": "2026-12-15T01:00:00Z",
        "total": 1,
        "security": 1,
        "items": [
            {
                "kind": "runtimes",
                "name": "llama.cpp",
                "current": "b1",
                "latest": "b2",
                "security": True,
            }
        ],
    }
    monkeypatch.setattr(comp, "component_updates_summary", lambda _ctx: summary)
    mailer = FakeMailer()
    report = run_update(debian, settings=UpdatesSettings(), probes=probes(), mailer=mailer)
    assert report["components"] == summary
    assert "llama.cpp: b1 -> b2 [security]" in mailer.sent[0][1].text


def test_helpers() -> None:
    assert in_window("03:00-05:00", NIGHT)
    assert not in_window("03:00-05:00", NOON)
    assert in_window("23:00-02:00", NIGHT.replace(hour=1))
    d = diff({"a": "1", "b": "1"}, {"a": "2", "c": "1"})
    assert d["upgraded"][0]["name"] == "a"
    assert d["removed"][0]["name"] == "b"
    assert d["installed"][0]["name"] == "c"
